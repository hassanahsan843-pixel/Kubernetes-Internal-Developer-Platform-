"""Estimates how risky a release is, after it was requested and beside its own way.

Nothing in app/deployments knows about this. An estimate cannot start, stop, approve or delay a
release. If this is switched off or broken, every release goes exactly the same way.
"""

import logging
import re
import uuid
from datetime import timedelta

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.applications.models import Service
from app.core.db import get_engine
from app.creations.github import GitHub, GitHubError
from app.deployments.models import Deployment, ServiceEnvironment
from app.pipelines.models import Artifact, PipelineRun
from app.reliability.models import Incident
from app.risk import model
from app.risk.models import Prediction
from app.usage.models import Usage

log = logging.getLogger(__name__)
OVER = ("succeeded", "failed", "rolled_back", "rollback_failed")
BAD = ("failed", "rolled_back", "rollback_failed")
DEPENDENCIES = re.compile(
    r"(^|/)(pyproject\.toml|uv\.lock|requirements[^/]*\.txt|package(-lock)?\.json|go\.(mod|sum)"
    r"|pom\.xml|Dockerfile)$"
)


def _changes(api: GitHub, service: str, before: str, after: str) -> dict:
    if before == after:
        return {"changed_files": 0, "changed_lines": 0, "dependency_changes": 0}
    found = api._call("GET", f"/repos/{api.owner}/{service}/compare/{before}...{after}")
    files = found.get("files", [])
    return {
        "changed_files": len(files), "changed_lines": sum(f.get("changes", 0) for f in files),
        "dependency_changes": sum(bool(DEPENDENCIES.search(f["filename"])) for f in files),
    }  # fmt: skip


def features(session: Session, deployment: Deployment, api: GitHub) -> dict:
    """The ten inputs, from what was known when the release was requested. None is unknown."""
    at, place_id = deployment.created_at, deployment.service_environment_id
    place = session.get(ServiceEnvironment, place_id)
    service = session.get(Service, place.service_id)
    artifact = session.get(Artifact, deployment.artifact_id)
    run = session.get(PipelineRun, artifact.run_id)
    ended = select(Deployment).where(
        Deployment.service_environment_id == place_id, Deployment.created_at < at,
        Deployment.finished_at < at, Deployment.state.in_(OVER))  # fmt: skip
    recent = ended.order_by(Deployment.id.desc()).limit(50).subquery()
    count, bad, back = session.execute(select(
        func.count(), func.count(case((recent.c.state.in_(BAD), 1))),
        func.count(case((recent.c.state == "rolled_back", 1))))
        .select_from(recent)).one()  # fmt: skip
    last = session.execute(
        ended.add_columns(Artifact.commit_sha).join(Artifact, Artifact.id == Deployment.artifact_id)
        .where(Deployment.state == "succeeded").order_by(Deployment.id.desc()).limit(1)
    ).first()  # fmt: skip
    changes = dict.fromkeys(("changed_files", "changed_lines", "dependency_changes"))
    if last:
        try:
            changes = _changes(api, service.slug, last[1], artifact.commit_sha)
        except GitHubError as error:
            log.warning("the changes of a release are not known: %s", error)
    failed_runs = session.scalar(
        select(func.count()).where(
            PipelineRun.service_id == service.id, PipelineRun.conclusion == "failure",
            PipelineRun.started_at < at, PipelineRun.started_at > (
                last[0].created_at if last else at - timedelta(days=30))))  # fmt: skip
    used, reserved = session.execute(
        select(func.sum(Usage.memory_used), func.sum(Usage.memory_requested)).where(
            Usage.service_environment_id == place_id, Usage.hour < at,
            Usage.hour > at - timedelta(days=1))).one()  # fmt: skip
    return {
        "changed_files": changes["changed_files"],
        "modified_services": 1,  # every service has its own repository
        "failure_rate": bad / count if count else None,
        "test_failures": failed_runs,
        "changed_lines": changes["changed_lines"],
        "dependency_changes": changes["dependency_changes"],
        "rollback_rate": back / count if count else None,
        "build_seconds": (run.finished_at - run.started_at).total_seconds()
        if run.finished_at else None,
        # The limit is twice what is reserved.
        "memory_share": min(used / (2 * reserved), 1) if reserved else None,
        "incidents": session.scalar(
            select(func.count()).where(
                Incident.service_environment_id == place_id, Incident.started_at < at,
                Incident.started_at > at - timedelta(days=90))),
    }  # fmt: skip


def estimate(github=GitHub) -> int:
    """Look at new releases that nobody looked at yet. Returns how many got an answer."""
    with Session(get_engine()) as session, session.begin():
        waiting = list(session.scalars(
            select(Deployment.id)
            .outerjoin(Prediction, Prediction.deployment_id == Deployment.id)
            .where(Prediction.id.is_(None), Deployment.rollback_of_id.is_(None),
                   Deployment.created_at > func.now() - timedelta(hours=1))
            .order_by(Deployment.id.desc()).limit(20)))  # fmt: skip
    done = 0
    if not waiting:
        return done
    with github() as api:
        for identifier in waiting:
            try:
                with Session(get_engine()) as session, session.begin():
                    _one(session, identifier, api)
                done += 1
            except Exception:  # one strange release must not hold up all others
                log.exception("no estimate for release %s", identifier)
    return done


def _one(session: Session, identifier: uuid.UUID, api: GitHub) -> None:
    held, version = model.held()
    known = features(session, session.get(Deployment, identifier), api)
    values = [known[name] for name in held["features"]]
    guess = None
    if None not in values:
        guess = dict(zip(held["classes"], model.predict(values), strict=True))
    session.add(Prediction(id=uuid.uuid7(), deployment_id=identifier, model_version=version,
                           features=known, probabilities=guess))  # fmt: skip


def outcome(deployment: Deployment, incident: bool) -> str | None:
    """What a release turned out to be. The same words as the model uses, from facts alone."""
    if deployment.state not in OVER:
        return None
    if deployment.state in BAD or incident:
        return "high"
    warned = any(gate.get("result") != "pass" for gate in deployment.gates)
    return "medium" if warned or deployment.override_reason else "low"


def compare() -> None:
    """Note what really happened, one day later, when trouble would have shown."""
    with Session(get_engine()) as session, session.begin():
        rows = session.execute(
            select(Prediction, Deployment, Incident.id)
            .join(Deployment, Deployment.id == Prediction.deployment_id)
            .outerjoin(Incident, Incident.deployment_id == Deployment.id)
            .where(Prediction.actual_outcome.is_(None),
                   Deployment.finished_at < func.now() - timedelta(days=1)).limit(500)
        )  # fmt: skip
        for prediction, deployment, incident in rows:
            prediction.actual_outcome = outcome(deployment, incident is not None)
