"""The deployment state machine.

Each step reads what already happened outside, then acts, then records. A worker can
die at any point: the next one repeats the step and finds the work done or undone.
Nothing here writes to the cluster. Every change goes through Git.
"""

import logging
import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import notifications
from app.applications.models import Service
from app.audit.service import record
from app.core.config import get_settings
from app.core.db import get_engine
from app.creations.github import GitHub, GitHubError
from app.deployments import gitops, observe, settings
from app.deployments.models import (
    ACTIVE,
    FINISHED,
    Approval,
    Deployment,
    DeploymentEvent,
    ServiceEnvironment,
)
from app.environments.cluster import Unreachable
from app.environments.models import Environment
from app.pipelines import evidence
from app.pipelines.models import Artifact
from app.reliability import incidents
from app.security import service as security
from app.templates.models import Template, TemplateVersion

log = logging.getLogger(__name__)
SOON, LATER = 3, 10
HELD_LIMIT = 300  # no verdict for this long means going back
BLIND_LIMIT = 3600  # while monitoring is away, a release stays where it is for this long
SYNC_LIMIT = 600
ROLLBACK_LIMIT = 600
WORKER_PROOF = 40  # seconds a worker must run without a restart


def context(session: Session, deployment: Deployment) -> tuple:
    return session.execute(
        select(ServiceEnvironment, Service, Environment, Artifact)
        .join(Service, Service.id == ServiceEnvironment.service_id)
        .join(Environment, Environment.id == ServiceEnvironment.environment_id)
        .join(Artifact, Artifact.id == deployment.artifact_id)
        .where(ServiceEnvironment.id == deployment.service_environment_id)
    ).one()


def is_worker(session: Session, service: Service) -> bool:
    template = session.scalar(
        select(Template.slug)
        .join(TemplateVersion, TemplateVersion.template_id == Template.id)
        .where(TemplateVersion.id == service.template_version_id)
    )
    return template == "worker"


def event(session: Session, deployment: Deployment, message: str) -> None:
    session.add(DeploymentEvent(deployment_id=deployment.id, state=deployment.state,
                                message=message[:500]))  # fmt: skip


def move(session: Session, deployment: Deployment, state: str, message: str, actor="system",
         **fields) -> None:  # fmt: skip
    """Change the state in the caller's transaction. The caller holds the row lock."""
    before, now = deployment.state, datetime.now(UTC)
    deployment.state, deployment.state_since = state, now
    deployment.waited_seconds, deployment.observed_at, deployment.observation = 0, None, None
    for name, value in fields.items():
        setattr(deployment, name, value)
    if state in FINISHED:
        deployment.finished_at = now
    event(session, deployment, message)
    record(session, actor, f"deployment.{state}", "deployment", deployment.id,
           before={"state": before}, after={"state": state, "message": message[:500]})  # fmt: skip


def lock(session: Session, deployment_id: uuid.UUID) -> Deployment | None:
    return session.get(Deployment, deployment_id, with_for_update=True)


class _Step:
    """What one step needs, read before any outside call and holding no lock."""

    def __init__(self, deployment_id: uuid.UUID):
        with Session(get_engine(), expire_on_commit=False) as session:
            self.deployment = session.get(Deployment, deployment_id)
            if self.deployment is None:
                raise LookupError(deployment_id)
            self.place, self.service, self.environment, self.artifact = context(
                session, self.deployment
            )
            good = session.get(Deployment, self.place.known_good_id or uuid.UUID(int=0))
            self.good = good
            self.worker = is_worker(session, self.service)
        self.state = self.deployment.state
        self.release = self.deployment.release

    def move(self, state: str, message: str, **fields) -> None:
        with Session(get_engine()) as session, session.begin():
            current = lock(session, self.deployment.id)
            if current.state != self.state:
                return  # a person changed it in the meantime, and that decision stands
            if state == "succeeded":
                place = session.get(ServiceEnvironment, self.place.id, with_for_update=True)
                place.known_good_id = current.id
            if state == "rollback_failed":
                place = session.get(ServiceEnvironment, self.place.id, with_for_update=True)
                place.halted_reason = message[:500]
            if state == "awaiting_approval":
                session.add(Approval(deployment_id=current.id, requested_by=current.requested_by))
            move(session, current, state, message, **fields)
            place = session.get(ServiceEnvironment, self.place.id)
            notifications.release(session, current, self.service, self.environment, message)
            incidents.after_release(session, current, place, self.service, self.environment)

    def wait(self, observation: str, *, contact: bool = True, gates=None) -> float:
        """Note what was seen. Returns how long this state has been watched in total."""
        with Session(get_engine()) as session, session.begin():
            current = lock(session, self.deployment.id)
            if current.state != self.state:
                return 0
            now = datetime.now(UTC)
            if contact:
                if current.observed_at:
                    passed = (now - current.observed_at).total_seconds()
                    current.waited_seconds += min(passed, 60)
                current.observed_at = now
            else:
                current.observed_at = None  # the gap must not count
            if current.observation != observation:
                current.observation = observation[:500]
                event(session, current, observation)
            if gates is not None:
                current.gates = gates
            return current.waited_seconds


def advance(deployment_id: uuid.UUID, github=GitHub, look=observe.look,
            verify=observe.verify, visit=observe.request) -> int | None:  # fmt: skip
    """Do the next step. Returns when to look again, or None when there is nothing to do."""
    step = _Step(deployment_id)
    if step.state not in ACTIVE or step.state == "awaiting_approval":
        return None
    try:
        if step.state == "validating":
            return _validate(step)
        if step.state == "committing":
            return _commit(step, github)
        if step.state in ("syncing", "progressing"):
            return _watch(step, look, visit)
        if step.state == "verifying":
            return _verify(step, verify)
        return _roll_back(step, github, look, verify)
    except Unreachable:
        step.wait("The cluster cannot be reached, so the state is unknown", contact=False)
    except evidence.Unavailable as error:
        step.wait(str(error), contact=False)
    except GitHubError as error:
        log.warning("deployment step: %s", error)
        step.wait(f"Waiting for GitHub: {error}", contact=False)
    return LATER


def refusal(session: Session, deployment: Deployment, place: ServiceEnvironment, service: Service,
            environment: Environment, artifact: Artifact) -> str | None:  # fmt: skip
    """Why this may not be deployed, from what the platform knows."""
    if place.halted_reason:
        return "Automation is stopped here because a rollback failed. A person must clear it."
    if artifact.status != "verified" or artifact.service_id != service.id:
        return "Only an image with verified evidence can be deployed."
    if deployment.rollback_of_id:
        return None  # it ran here before
    wanted = settings.ServiceSettings.model_validate(deployment.release["settings"])
    worker = is_worker(session, service)
    found = settings.problem(wanted, environment.slug, worker=worker, tier=service.tier)
    if found:
        return found
    running = session.scalar(
        select(Deployment.strategy)
        .where(Deployment.service_environment_id == place.id, Deployment.commit_sha.is_not(None))
        .order_by(Deployment.id.desc()).limit(1)
    )  # fmt: skip
    if running and (running in settings.GATED) != (wanted.strategy in settings.GATED):
        return (f"This service was deployed here with {running}. Changing between canary or "
                "blue-green and rolling or recreate would interrupt it.")  # fmt: skip
    if environment.requires_approval and not session.scalar(
        select(Deployment.id)
        .join(ServiceEnvironment, ServiceEnvironment.id == Deployment.service_environment_id)
        .join(Environment, Environment.id == ServiceEnvironment.environment_id)
        .where(Deployment.artifact_id == artifact.id, Deployment.state == "succeeded",
               Environment.slug == "staging").limit(1)
    ):  # fmt: skip
        return "Production needs the same image to have succeeded in staging first."
    if environment.requires_approval:
        found = security.refusal(session, artifact, place.id)
        if found:
            return found
    failed = session.scalar(
        select(Deployment)
        .where(Deployment.service_environment_id == place.id, Deployment.id != deployment.id,
               Deployment.artifact_id == artifact.id,
               Deployment.config_version_id == deployment.config_version_id)
        .where(Deployment.state.in_(("succeeded", "failed", "rolled_back", "rollback_failed")))
        .order_by(Deployment.id.desc()).limit(1)
    )  # fmt: skip
    if failed and failed.proven_bad and not deployment.override_reason:
        return ("This image failed here with the same settings. Change the image or the settings, "
                "or give a reason to try again.")  # fmt: skip
    return None


def _image_exists(step: _Step) -> None:
    image, _, digest = step.release["values"]["image"].partition("@")
    token = get_settings().registry_token.get_secret_value()
    evidence.find_digest(image.removeprefix("ghcr.io/"), digest, token)


def _validate(step: _Step) -> int | None:
    with Session(get_engine()) as session:
        reason = refusal(session, step.deployment, step.place, step.service, step.environment,
                         step.artifact)  # fmt: skip
    if not reason:
        try:
            _image_exists(step)
        except evidence.Rejected:
            reason = "The image no longer exists in the registry."
    if reason:
        step.move("rejected", reason, reason=reason)
        return None
    # Going back to a proven release must not wait for a second person.
    if step.environment.requires_approval and not step.deployment.rollback_of_id:
        step.move("awaiting_approval", "Another person must approve this")
        return None
    step.move("committing", "All checks passed")
    return 0


def _commit(step: _Step, github) -> int | None:
    if not step.deployment.rollback_of_id:
        try:  # approval may have taken days
            _image_exists(step)
        except evidence.Rejected:
            reason = "The image no longer exists in the registry."
            step.move("rejected", reason, reason=reason)
            return None
    with github() as api:
        commit = gitops.write(
            api, deployment=step.deployment.id, service=step.service.slug,
            environment=step.environment.slug, release=step.release, rollback=False,
        )  # fmt: skip
    step.move("syncing", f"Committed to Git as {commit[:7]}", commit_sha=commit)
    return SOON


def _name(step: _Step) -> tuple[str, str]:
    return step.service.slug, step.place.namespace


def _hold(step: _Step, gates: list[dict]) -> int:
    """Monitoring is away. That says nothing about the release, so no deadline runs meanwhile."""
    if (datetime.now(UTC) - step.deployment.state_since).total_seconds() > BLIND_LIMIT:
        reason = f"Monitoring was away for {BLIND_LIMIT // 60} minutes, so nobody could judge it"
        _give_up(step, reason, proven=False, gates=gates)
        return 0
    message = "Monitoring does not answer. The release stays where it is until it does"
    step.wait(message, contact=False, gates=gates)
    return LATER


def _watch(step: _Step, look, visit) -> int:
    seen = look(*_name(step), step.release["values"]["release"], step.deployment.created_at)
    if seen.phase == "failed":
        # A failure is proof only if the version was judged. Missing data is not.
        # The pods may be gone by now, so what was seen a moment ago counts too.
        no_image = observe.NO_IMAGE in seen.gates or observe.NO_IMAGE in step.deployment.gates
        gates = [g for g in seen.gates if g != observe.NO_IMAGE] + [observe.NO_IMAGE] * no_image
        results = {gate["result"] for gate in gates}
        proven = "fail" in results or "unknown" not in results
        why = seen.message
        if no_image and not proven:
            why = "The registry did not hand out the image, so it never ran and was not judged"
        _give_up(step, why, proven=proven, gates=gates)
        return 0
    if seen.phase == "healthy":
        step.move("verifying", seen.message, gates=seen.gates)
        return 0
    if step.state == "syncing" and seen.phase in ("progressing", "held"):
        step.move("progressing", seen.message, gates=seen.gates)
        return SOON
    if observe.blind(seen.gates):
        return _hold(step, seen.gates)
    unknown = [g for g in seen.gates if g["result"] == "unknown" and g != observe.NO_IMAGE]
    if unknown and not step.worker and step.release["settings"]["strategy"] == "canary":
        # The requests of the release's own check have ended, for example during an outage. A
        # share of these reaches the new version, so there is something to measure again.
        visit(step.release["values"])
    waited = step.wait(seen.message, gates=seen.gates)
    # Before Argo CD has seen the change, nothing runs that would need undoing.
    limit = SYNC_LIMIT if seen.phase == "syncing" else HELD_LIMIT
    if seen.phase == "progressing":
        steps = len(step.release["settings"]["canary_steps"])
        limit = step.release["settings"]["ready_seconds"] * 2 + steps * 75 + HELD_LIMIT
    if seen.phase != "unseen" and waited > limit:
        _give_up(step, f"No verdict in time. {seen.message}", proven=False, gates=seen.gates)
        return 0
    return SOON


def _verdict(gates: list[dict]) -> tuple[str, str]:
    named = {k: [g["name"] for g in gates if g["result"] == k] for k in ("fail", "unknown")}
    if named["fail"]:
        return "fail", f"The final check failed: {', '.join(named['fail'])}"
    if named["unknown"]:
        return "unknown", f"Waiting for data about: {', '.join(named['unknown'])}"
    return "pass", "All checks passed"


def _verify(step: _Step, verify) -> int | None:
    service, namespace = _name(step)
    values = step.release["values"]
    final = verify(namespace, service, values["release"], values)
    result, message = _verdict(final)
    gates = [g for g in step.deployment.gates if g["stage"] != "Final check"] + final
    if result == "fail":
        _give_up(step, message, proven=True, gates=gates)
        return 0
    if result == "pass" and step.worker:
        waited = step.wait("Watching the worker for restarts", gates=gates)
        if waited < WORKER_PROOF:
            return SOON
    if result == "pass":
        step.move("succeeded", message, gates=gates)
        return None
    if observe.blind(final):
        return _hold(step, gates)
    if step.wait(message, gates=gates) > HELD_LIMIT:
        _give_up(step, f"No verdict in time. {message}", proven=False, gates=gates)
        return 0
    return SOON


def _give_up(step: _Step, reason: str, *, proven: bool, gates: list[dict]) -> None:
    fields = {"reason": reason[:500], "proven_bad": proven, "gates": gates}
    if step.good is None:
        step.move("failed", f"{reason[:400]}. There is no earlier version to return to", **fields)
    else:
        step.move("rolling_back", reason, **fields)


def _roll_back(step: _Step, github, look, verify) -> int | None:
    good = step.good.release
    if not step.deployment.rollback_commit_sha:
        with github() as api:
            commit = gitops.write(
                api, deployment=step.deployment.id, service=step.service.slug,
                environment=step.environment.slug, release=good, rollback=True,
                reason=step.deployment.reason or "",
            )  # fmt: skip
        with Session(get_engine()) as session, session.begin():
            current = lock(session, step.deployment.id)
            current.rollback_commit_sha = commit
            event(session, current, f"Committed the last good version to Git as {commit[:7]}")
        return SOON
    seen = look(*_name(step), good["values"]["release"], step.deployment.state_since)
    if seen.phase == "healthy":
        service, namespace = _name(step)
        # These pods may be days old, and a restart in their past says nothing about today.
        # Pods that keep crashing are not ready, so that still shows.
        gates = [g for g in verify(namespace, service, good["values"]["release"], good["values"])
                 if g["name"] != "restarts"]  # fmt: skip
        result, message = _verdict(gates)
        # Pods are ready and requests succeed. Missing metrics do not undo that.
        if result != "fail":
            step.move("rolled_back", "The last good version is running and answers correctly")
            return None
        seen = observe.Seen("held", message)
    if seen.phase == "failed" or step.wait(seen.message) > ROLLBACK_LIMIT:
        step.move("rollback_failed", f"The rollback did not recover the service: {seen.message}")
        return None
    return SOON


def unfinished(session: Session) -> list[uuid.UUID]:
    states = [state for state in ACTIVE if state != "awaiting_approval"]
    return list(session.scalars(select(Deployment.id).where(Deployment.state.in_(states))))
