import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, aliased

from app.applications.models import Application, Service
from app.audit.service import record
from app.auth.access import Principal, Require
from app.core.config import get_settings
from app.core.db import DbSession
from app.core.errors import Problem, not_found
from app.core.idempotency import IdempotencyKey, run_once
from app.core.pages import Limit
from app.core.permissions import Permission
from app.creations.router import require_available
from app.deployments import settings as chart
from app.deployments.models import (
    ACTIVE,
    Approval,
    ConfigVersion,
    Deployment,
    DeploymentEvent,
    DriftEvent,
    ServiceEnvironment,
)
from app.deployments.service import event, is_worker, lock, move, refusal
from app.environments.models import Environment
from app.pipelines.models import Artifact, PipelineRun
from app.reliability import slo
from app.reliability.models import Slo
from app.reliability.service import budgets
from app.secrets.service import current as current_secrets
from app.users.models import User
from app.workers.jobs import enqueue_deployment

router = APIRouter(tags=["deployments"])
P = Permission
Reader = Annotated[Principal, Depends(Require(P.CATALOG_READ))]
Deployer = Annotated[Principal, Depends(Require(P.DEPLOY_NONPROD))]
Approver = Annotated[Principal, Depends(Require(P.DEPLOY_PROD_APPROVE))]
Restorer = Annotated[Principal, Depends(Require(P.ROLLBACK))]
Reason = Annotated[str, Field(max_length=500)]
Needed = Annotated[str, Field(min_length=3, max_length=500)]


class NewDeployment(BaseModel):
    service_id: uuid.UUID
    environment: str
    artifact_id: uuid.UUID
    note: Reason = ""
    override_reason: Needed | None = None
    test: bool = False


class Promotion(BaseModel):
    note: Reason = ""
    override_reason: Needed | None = None
    test: bool = False


class RollbackRequest(BaseModel):
    reason: Needed


class Decision(BaseModel):
    decision: Literal["approved", "rejected"]
    comment: Reason = ""


class NewConfig(BaseModel):
    values: dict
    note: str = Field("", max_length=200)


class Gate(BaseModel):
    stage: str
    name: str
    result: str
    value: float | str | None = None
    limit: float | None = None


class Summary(BaseModel):
    id: str
    service_id: str
    service: str
    application_id: str
    environment: str
    state: str
    strategy: str
    commit_sha: str
    requested_by: str
    created_at: datetime
    finished_at: datetime | None
    reason: str | None
    is_rollback: bool
    known_good: bool


class Summaries(BaseModel):
    items: list[Summary]
    next_cursor: str | None


class EventOut(BaseModel):
    at: datetime
    state: str
    message: str


class ApprovalOut(BaseModel):
    id: str
    decision: str | None
    decided_by: str | None
    comment: str
    decided_at: datetime | None


class Detail(Summary):
    image: str
    note: str
    override_reason: str | None
    observation: str | None
    observed_at: datetime | None
    git_commit: str | None
    rollback_git_commit: str | None
    config_version: int | None
    url: str | None
    gates: list[Gate]
    events: list[EventOut]
    approval: ApprovalOut | None
    actions: list[str]  # what this person may do now
    next_environment: str | None


class Waiting(BaseModel):
    id: str
    deployment: Summary
    mine: bool


class Drift(BaseModel):
    detected_at: datetime
    message: str


class Build(BaseModel):
    id: str
    commit_sha: str
    title: str
    verified_at: datetime | None


class Place(BaseModel):
    """One service in one environment, as far as deployments are concerned."""

    service: str
    environment: str
    can_deploy: bool
    halted_reason: str | None
    active: Summary | None
    known_good: Summary | None
    builds: list[Build]
    drift: list[Drift]
    warning: str | None
    budget: str  # open, careful, blocked or unknown


class Config(BaseModel):
    version: int  # 0 means nothing was set and the defaults apply
    values: dict
    effective: chart.ServiceSettings
    note: str
    created_by: str | None
    created_at: datetime | None


class Configs(BaseModel):
    can_edit: bool
    current: Config
    history: list[Config]


# --- Reading ---

Requester = aliased(User)


def _visible(principal: Principal, permission: Permission = P.CATALOG_READ):
    query = (
        select(Deployment, ServiceEnvironment, Service, Environment, Artifact, Requester.email,
               Application.owner_team_id)
        .join(ServiceEnvironment, ServiceEnvironment.id == Deployment.service_environment_id)
        .join(Service, Service.id == ServiceEnvironment.service_id)
        .join(Application, Application.id == Service.application_id)
        .join(Environment, Environment.id == ServiceEnvironment.environment_id)
        .join(Artifact, Artifact.id == Deployment.artifact_id)
        .join(Requester, Requester.id == Deployment.requested_by)
    )  # fmt: skip
    teams = principal.visible_teams(permission)
    return query if teams is None else query.where(Application.owner_team_id.in_(teams))


def _summary(row) -> dict:
    deployment, place, service, environment, artifact, email, _ = row
    return {
        "id": str(deployment.id), "service_id": str(service.id), "service": service.slug,
        "application_id": str(service.application_id), "environment": environment.slug,
        "state": deployment.state, "strategy": deployment.strategy,
        "commit_sha": artifact.commit_sha, "requested_by": email,
        "created_at": deployment.created_at, "finished_at": deployment.finished_at,
        "reason": deployment.reason, "is_rollback": deployment.rollback_of_id is not None,
        "known_good": place.known_good_id == deployment.id,
    }  # fmt: skip


def _load(session: Session, principal: Principal, deployment_id: uuid.UUID):
    row = session.execute(_visible(principal).where(Deployment.id == deployment_id)).first()
    if not row:
        raise not_found("deployment")
    return row


def _deploy_permission(environment: Environment) -> Permission:
    return P.DEPLOY_PROD_REQUEST if environment.requires_approval else P.DEPLOY_NONPROD


def _next(session: Session, environment: Environment) -> Environment | None:
    query = select(Environment).where(Environment.rank > environment.rank)
    return session.scalar(query.order_by(Environment.rank).limit(1))


def _actions(session: Session, principal: Principal, row) -> list[str]:
    deployment, place, _, environment, _, _, team = row
    found, state = [], deployment.state
    if state in ("validating", "awaiting_approval") and (
        principal.can(_deploy_permission(environment), team)
    ):
        found.append("cancel")
    if (state == "awaiting_approval" and principal.can(P.DEPLOY_PROD_APPROVE, team)
            and deployment.requested_by != principal.user.id):  # fmt: skip
        found.append("decide")
    if principal.can(P.ROLLBACK, team):
        stoppable = state in ("syncing", "progressing", "verifying") and place.known_good_id
        if stoppable or (place.known_good_id == deployment.id and _previous(session, deployment)
                         and not _active(session, place)):  # fmt: skip
            found.append("rollback")
    following = _next(session, environment)
    if state == "succeeded" and following and principal.can(_deploy_permission(following), team):
        found.append("promote")
    return found


@router.get("/deployments")
def list_deployments(
    session: DbSession, principal: Reader, limit: Limit = 25,
    cursor: Annotated[uuid.UUID | None, Query()] = None,
    service_id: uuid.UUID | None = None, environment: str | None = None,
    active: bool = False,
) -> Summaries:  # fmt: skip
    query = _visible(principal)
    if service_id:
        query = query.where(Service.id == service_id)
    if environment:
        query = query.where(Environment.slug == environment)
    if active:
        query = query.where(Deployment.state.in_(ACTIVE))
    if cursor:
        query = query.where(Deployment.id < cursor)
    rows = session.execute(query.order_by(Deployment.id.desc()).limit(limit + 1)).all()
    items = [Summary(**_summary(row)) for row in rows[:limit]]
    return Summaries(items=items, next_cursor=items[-1].id if len(rows) > limit else None)


@router.get("/deployments/{deployment_id}")
def get_deployment(deployment_id: uuid.UUID, session: DbSession, principal: Reader) -> Detail:
    row = _load(session, principal, deployment_id)
    deployment, _, _, environment, *_ = row
    events = session.scalars(
        select(DeploymentEvent).where(DeploymentEvent.deployment_id == deployment.id)
        .order_by(DeploymentEvent.seq)
    )  # fmt: skip
    found = session.execute(
        select(Approval, User.email).outerjoin(User, User.id == Approval.decided_by)
        .where(Approval.deployment_id == deployment.id)
    ).first()  # fmt: skip
    version = session.scalar(
        select(ConfigVersion.version).where(ConfigVersion.id == deployment.config_version_id)
    )
    values, following = deployment.release["values"], _next(session, environment)
    return Detail(
        **_summary(row), image=values["image"], note=deployment.note,
        override_reason=deployment.override_reason, observation=deployment.observation,
        observed_at=deployment.observed_at, git_commit=deployment.commit_sha,
        rollback_git_commit=deployment.rollback_commit_sha, config_version=version,
        url=f"http://{values['hostname']}:28080" if values["hostname"] else None,
        gates=[Gate(**gate) for gate in deployment.gates],
        events=[EventOut(at=e.at, state=e.state, message=e.message) for e in events],
        approval=ApprovalOut(
            id=str(found[0].id), decision=found[0].decision, decided_by=found[1],
            comment=found[0].comment, decided_at=found[0].decided_at) if found else None,
        actions=_actions(session, principal, row),
        next_environment=following.slug if following else None,
    )  # fmt: skip


# --- A service in an environment ---


def _target(session: Session, principal: Principal, service_id: uuid.UUID, slug: str,
            permission: Permission = P.CATALOG_READ) -> tuple:  # fmt: skip
    query = (
        select(Service, Application.owner_team_id)
        .join(Application, Application.id == Service.application_id)
        .where(Service.id == service_id)
    )
    teams = principal.visible_teams(permission)
    if teams is not None:
        query = query.where(Application.owner_team_id.in_(teams))
    found = session.execute(query).first()
    if not found:
        raise not_found("service")
    environment = session.scalar(select(Environment).where(Environment.slug == slug))
    if not environment:
        raise not_found("environment")
    return found[0], environment, found[1]


def _place(session: Session, service: Service, environment: Environment) -> ServiceEnvironment:
    """The row for this pair, locked, so two requests cannot both decide it is free."""
    row = {"id": uuid.uuid7(), "service_id": service.id, "environment_id": environment.id,
           "namespace": f"{service.slug}-{environment.slug}"}  # fmt: skip
    session.execute(insert(ServiceEnvironment).values(row).on_conflict_do_nothing())
    return session.scalars(
        select(ServiceEnvironment)
        .where(ServiceEnvironment.service_id == service.id,
               ServiceEnvironment.environment_id == environment.id)
        .with_for_update()
    ).one()  # fmt: skip


def _find_place(session, service, environment) -> ServiceEnvironment | None:
    return session.scalar(
        select(ServiceEnvironment).where(ServiceEnvironment.service_id == service.id,
                                         ServiceEnvironment.environment_id == environment.id)
    )  # fmt: skip


def _active(session: Session, place: ServiceEnvironment) -> Deployment | None:
    return session.scalar(
        select(Deployment).where(Deployment.service_environment_id == place.id,
                                 Deployment.state.in_(ACTIVE))
    )  # fmt: skip


@router.get("/services/{service_id}/environments/{environment}/deployment")
def get_place(service_id: uuid.UUID, environment: str, session: DbSession,
              principal: Reader) -> Place:  # fmt: skip
    service, target, team = _target(session, principal, service_id, environment)
    place = _find_place(session, service, target)
    active = known = None
    drift = []
    if place:
        busy = _active(session, place)
        active = busy and Summary(**_summary(_load(session, principal, busy.id)))
        good = place.known_good_id
        known = good and Summary(**_summary(_load(session, principal, good)))
        drift = session.scalars(
            select(DriftEvent).where(DriftEvent.service_environment_id == place.id)
            .order_by(DriftEvent.detected_at.desc()).limit(5)
        )  # fmt: skip
    builds = session.execute(
        select(Artifact, PipelineRun.title)
        .join(PipelineRun, PipelineRun.id == Artifact.run_id)
        .where(Artifact.service_id == service.id, Artifact.status == "verified")
        .order_by(Artifact.id.desc()).limit(20)
    )  # fmt: skip
    strategy = _effective(session, service, target, place)[1].strategy
    return Place(
        service=service.slug, environment=target.slug,
        can_deploy=principal.can(_deploy_permission(target), team),
        halted_reason=place.halted_reason if place else None, active=active, known_good=known,
        builds=[Build(id=str(a.id), commit_sha=a.commit_sha, title=title,
                      verified_at=a.verified_at) for a, title in builds],
        drift=[Drift(detected_at=d.detected_at, message=d.message) for d in drift],
        warning={
            "recreate": "The service is down while pods are replaced.",
            "rolling": "A bad release reaches visitors before it is undone, "
                       "because nothing holds traffic back.",
        }.get(strategy),
        budget=_budget(session, place) if target.requires_approval else "open",
    )  # fmt: skip


@router.post("/services/{service_id}/environments/{environment}/resume", status_code=204)
def resume(service_id: uuid.UUID, environment: str, body: RollbackRequest, session: DbSession,
           principal: Restorer) -> None:  # fmt: skip
    """Allow deployments again after a person has dealt with a failed rollback."""
    service, target, _ = _target(session, principal, service_id, environment, P.ROLLBACK)
    place = _place(session, service, target)
    if not place.halted_reason:
        raise Problem(409, "not_halted", "Automation is not stopped here.")
    record(session, principal.user, "environment.resumed", "environment", place.namespace,
           before={"halted": place.halted_reason}, after={"reason": body.reason})  # fmt: skip
    place.halted_reason = None


# --- Starting ---


def _effective(session: Session, service: Service, environment: Environment,
               place: ServiceEnvironment | None):  # fmt: skip
    current = place and session.scalar(
        select(ConfigVersion).where(ConfigVersion.service_environment_id == place.id)
        .order_by(ConfigVersion.version.desc()).limit(1)
    )  # fmt: skip
    worker = is_worker(session, service)
    return current, chart.merged(environment.slug, worker, current.values if current else {})


def _budget(session: Session, place: ServiceEnvironment | None) -> str:
    """What the error budget that is worst off says about new releases."""
    if not place:
        return "unknown"
    states = {slo.policy(seen.remaining)
              for _, seen in budgets(session, Slo.service_environment_id == place.id)}  # fmt: skip
    return next((s for s in ("blocked", "careful", "open") if s in states), "unknown")


def _respect_budget(session: Session, principal: Principal, place: ServiceEnvironment,
                    strategy: str, worker: bool, override: str | None) -> None:  # fmt: skip
    """With little budget left, releases go carefully. With none, only repairs go out."""
    state = _budget(session, place)
    if state not in ("blocked", "careful"):
        return
    if state == "careful" and (worker or strategy == "canary"):
        return
    sre = principal.visible_teams(P.RELIABILITY_MANAGE) is None
    if override and sre:
        return
    if state == "careful":
        raise Problem(409, "error_budget_low", "Less than a quarter of the error budget is left, "
                      "so production needs the canary strategy. An SRE can allow an exception "
                      "with a reason.")  # fmt: skip
    raise Problem(409, "error_budget_used_up", "The error budget is used up. Only a repair may go "
                  "to production, started by an SRE with a reason.")  # fmt: skip


def _start(session: Session, principal: Principal, service: Service, environment: Environment,
           artifact: Artifact, *, note: str, override: str | None = None, test: bool = False,
           copy_of: Deployment | None = None, rollback_of: Deployment | None = None):  # fmt: skip
    place = _place(session, service, environment)
    if _active(session, place):
        raise Problem(409, "deployment_active", "Another deployment is in progress here.")
    deployment = Deployment(
        id=uuid.uuid7(), service_environment_id=place.id, artifact_id=artifact.id,
        requested_by=principal.user.id, note=note, override_reason=override, gates=[],
        rollback_of_id=rollback_of.id if rollback_of else None, state="validating",
        waited_seconds=0, test=rollback_of.test if rollback_of else test,
    )  # fmt: skip
    if copy_of:  # exactly what ran before, so nothing is built or judged differently
        deployment.release, deployment.strategy = copy_of.release, copy_of.strategy
        deployment.config_version_id = copy_of.config_version_id
    else:
        current, effective = _effective(session, service, environment, place)
        deployment.config_version_id = current.id if current else None
        deployment.strategy = effective.strategy
        values = chart.chart_values(
            effective, service=service.slug, environment=environment.slug,
            worker=is_worker(session, service), image=f"{artifact.image}@{artifact.digest}",
            commit=artifact.commit_sha, release=str(deployment.id),
            secrets=current_secrets(session, place.id), previous_secrets=_used(session, place),
        ) if artifact.status == "verified" else {}  # fmt: skip
        deployment.release = {"chart": get_settings().chart_commit, "values": values,
                              "settings": effective.model_dump()}  # fmt: skip
    # Tell people at once what the worker would refuse a moment later.
    reason = refusal(session, deployment, place, service, environment, artifact)
    if reason:
        raise Problem(409, "not_deployable", reason)
    if environment.requires_approval and not rollback_of:
        worker = is_worker(session, service)
        _respect_budget(session, principal, place, deployment.strategy, worker, override)
    session.add(deployment)
    session.flush()
    event(session, deployment, f"Requested by {principal.user.email}")
    record(session, principal.user, "deployment.requested", "deployment", deployment.id,
           after={"service": service.slug, "environment": environment.slug,
                  "commit": artifact.commit_sha, "strategy": deployment.strategy,
                  "override": override, "rollback": bool(rollback_of)})  # fmt: skip
    enqueue_deployment(session, deployment.id)
    return Summary(**_summary(_load(session, principal, deployment.id)))


def _used(session: Session, place: ServiceEnvironment) -> dict[str, int]:
    """The secrets of the release that works now."""
    good = session.get(Deployment, place.known_good_id) if place.known_good_id else None
    return good.release["values"].get("secrets", {}) if good else {}


@router.post("/deployments", status_code=202)
def deploy(body: NewDeployment, key: IdempotencyKey, session: DbSession,
           principal: Deployer) -> Summary:  # fmt: skip
    require_available()

    def start() -> Summary:
        service, environment, _ = _target(session, principal, body.service_id, body.environment)
        _allow(principal, session, service, environment)
        artifact = session.get(Artifact, body.artifact_id)
        if not artifact or artifact.service_id != service.id:
            raise not_found("artifact")
        return _start(session, principal, service, environment, artifact, note=body.note,
                      override=body.override_reason, test=body.test)  # fmt: skip

    return run_once(session, principal.user.id, key, "deployment.create", body, Summary, start)


def _allow(principal: Principal, session: Session, service: Service, environment: Environment):
    team = session.scalar(
        select(Application.owner_team_id).where(Application.id == service.application_id)
    )
    if not principal.can(_deploy_permission(environment), team):
        raise Problem(
            403, "forbidden", f"Your role cannot deploy this service to {environment.slug}."
        )


@router.post("/deployments/{deployment_id}/promote", status_code=202)
def promote(deployment_id: uuid.UUID, body: Promotion, key: IdempotencyKey, session: DbSession,
            principal: Deployer) -> Summary:  # fmt: skip
    """Deploy the very same image to the next environment."""
    require_available()

    def start() -> Summary:
        deployment, _, service, environment, artifact, *_ = _load(session, principal, deployment_id)
        following = _next(session, environment)
        if deployment.state != "succeeded" or not following:
            raise Problem(409, "not_promotable", "Only a successful deployment can move on.")
        _allow(principal, session, service, following)
        return _start(session, principal, service, following, artifact, note=body.note,
                      override=body.override_reason, test=body.test)  # fmt: skip

    return run_once(
        session, principal.user.id, key, f"deployment.promote:{deployment_id}", body, Summary, start
    )


def _previous(session: Session, deployment: Deployment) -> Deployment | None:
    """The last different release that worked here before this one."""
    earlier = session.scalars(
        select(Deployment)
        .where(Deployment.service_environment_id == deployment.service_environment_id,
               Deployment.state == "succeeded", Deployment.id < deployment.id)
        .order_by(Deployment.id.desc()).limit(50)
    )  # fmt: skip
    current = deployment.release["values"].get("release")
    # After going back from C to B, the next step back is A and not C again.
    skip = {current}
    if deployment.rollback_of_id:
        origin = session.scalar(
            select(Deployment).where(Deployment.service_environment_id
                                     == deployment.service_environment_id,
                                     Deployment.release["values"]["release"].astext == current)
            .order_by(Deployment.id).limit(1)
        )  # fmt: skip
        return next((d for d in earlier if d.id < origin.id
                     and d.release["values"]["release"] not in skip), None)  # fmt: skip
    return next((d for d in earlier if d.release["values"]["release"] not in skip), None)


@router.post("/deployments/{deployment_id}/rollback", status_code=202)
def rollback(deployment_id: uuid.UUID, body: RollbackRequest, key: IdempotencyKey,
             session: DbSession, principal: Restorer) -> Summary:  # fmt: skip
    """Stop a deployment in progress, or replace the current version with the one before it."""
    require_available()

    def start() -> Summary:
        row = _load(session, principal, deployment_id)
        deployment, place, service, environment, _, _, team = row
        if not principal.can(P.ROLLBACK, team):
            raise Problem(403, "forbidden", "Your role cannot roll back this service.")
        if deployment.state in ("syncing", "progressing", "verifying"):
            current = lock(session, deployment.id)
            session.refresh(current)
            if current.state not in ("syncing", "progressing", "verifying"):
                raise Problem(409, "too_late", "The deployment just changed. Look again.")
            if not place.known_good_id:
                raise Problem(409, "nothing_earlier", "There is no earlier version to return to.")
            why = f"Stopped by {principal.user.email}: {body.reason}"[:500]
            move(session, current, "rolling_back", why, principal.user, reason=why)
            enqueue_deployment(session, current.id)
            return Summary(**_summary(_load(session, principal, current.id)))
        if place.known_good_id != deployment.id:
            raise Problem(409, "not_current", "Only the version running now can be rolled back.")
        earlier = _previous(session, deployment)
        if not earlier:
            raise Problem(409, "nothing_earlier", "There is no earlier version to return to.")
        artifact = session.get(Artifact, earlier.artifact_id)
        return _start(session, principal, service, environment, artifact, note=body.reason,
                      copy_of=earlier, rollback_of=deployment)  # fmt: skip

    return run_once(
        session, principal.user.id, key, f"deployment.rollback:{deployment_id}", body, Summary,
        start,
    )  # fmt: skip


@router.post("/deployments/{deployment_id}/cancel", status_code=202)
def cancel(deployment_id: uuid.UUID, session: DbSession, principal: Deployer) -> Summary:
    _, _, service, environment, *_ = _load(session, principal, deployment_id)
    _allow(principal, session, service, environment)
    deployment = lock(session, deployment_id)
    session.refresh(deployment)
    if deployment.state not in ("validating", "awaiting_approval"):
        raise Problem(409, "too_late", "It is already being applied. Roll it back instead.")
    move(session, deployment, "cancelled", f"Cancelled by {principal.user.email}", principal.user)
    return Summary(**_summary(_load(session, principal, deployment_id)))


# --- Approvals ---


@router.get("/approvals")
def list_approvals(session: DbSession, principal: Reader) -> list[Waiting]:
    """Production deployments that wait for a decision."""
    rows = session.execute(
        _visible(principal).add_columns(Approval)
        .join(Approval, Approval.deployment_id == Deployment.id)
        .where(Deployment.state == "awaiting_approval").order_by(Deployment.id)
    ).all()  # fmt: skip
    return [Waiting(id=str(row[-1].id), deployment=Summary(**_summary(row[:-1])),
                    mine=row[0].requested_by == principal.user.id) for row in rows]  # fmt: skip


@router.post("/approvals/{approval_id}/decision")
def decide(approval_id: uuid.UUID, body: Decision, session: DbSession,
           principal: Approver) -> Summary:  # fmt: skip
    approval = session.get(Approval, approval_id)
    if not approval:
        raise not_found("approval")
    _load(session, principal, approval.deployment_id)
    deployment = lock(session, approval.deployment_id)
    session.refresh(deployment)
    if approval.requested_by == principal.user.id:
        raise Problem(403, "own_request", "You cannot decide on your own request.")
    if deployment.state != "awaiting_approval":
        raise Problem(409, "already_decided", "This no longer waits for a decision.")
    approval.decision, approval.comment = body.decision, body.comment
    approval.decided_by, approval.decided_at = principal.user.id, datetime.now(UTC)
    if body.decision == "approved":
        move(session, deployment, "committing", f"Approved by {principal.user.email}",
             principal.user)  # fmt: skip
        enqueue_deployment(session, deployment.id)
    else:
        reason = f"Rejected by {principal.user.email}" + (f": {body.comment}" if body.comment
                                                           else "")  # fmt: skip
        move(session, deployment, "rejected", reason, principal.user, reason=reason[:500])
    return Summary(**_summary(_load(session, principal, deployment.id)))


# --- Settings ---


def _config(session, service, environment, version: ConfigVersion | None) -> Config:
    values = version.values if version else {}
    email = version and session.scalar(select(User.email).where(User.id == version.created_by))
    return Config(
        version=version.version if version else 0, values=values,
        effective=chart.merged(environment.slug, is_worker(session, service), values),
        note=version.note if version else "", created_by=email or None,
        created_at=version.created_at if version else None,
    )  # fmt: skip


@router.get("/services/{service_id}/environments/{environment}/config")
def get_config(service_id: uuid.UUID, environment: str, session: DbSession,
               principal: Reader) -> Configs:  # fmt: skip
    service, target, team = _target(session, principal, service_id, environment)
    place = _find_place(session, service, target)
    versions = list(session.scalars(
        select(ConfigVersion).where(ConfigVersion.service_environment_id == place.id)
        .order_by(ConfigVersion.version.desc()).limit(20)
    )) if place else []  # fmt: skip
    history = [_config(session, service, target, version) for version in versions]
    current = history[0] if history else _config(session, service, target, None)
    can_edit = principal.can(_deploy_permission(target), team)
    return Configs(can_edit=can_edit, history=history, current=current)


@router.post("/services/{service_id}/environments/{environment}/config", status_code=201)
def set_config(service_id: uuid.UUID, environment: str, body: NewConfig, session: DbSession,
               principal: Deployer) -> Config:  # fmt: skip
    """Save new settings. They take effect with the next deployment."""
    service, target, _ = _target(session, principal, service_id, environment)
    _allow(principal, session, service, target)
    version = save_config(session, principal, service, target, body.values, body.note)
    return _config(session, service, target, version)


def save_config(session: Session, principal: Principal, service: Service, target: Environment,
                values: dict, note: str) -> ConfigVersion:  # fmt: skip
    """The caller has checked that this person may do it."""
    worker = is_worker(session, service)
    try:
        effective = chart.merged(target.slug, worker, values)
    except (ValidationError, TypeError) as error:
        first = error.errors()[0] if isinstance(error, ValidationError) else {}
        where = ".".join(str(part) for part in first.get("loc", ()))
        text = first.get("msg", "The settings are not valid.").removeprefix("Value error, ")
        raise Problem(422, "invalid_settings", f"{where}: {text}" if where else text) from None
    found = chart.problem(effective, target.slug, worker=worker, tier=service.tier)
    if found:
        raise Problem(422, "invalid_settings", found)
    place = _place(session, service, target)
    last = session.scalar(
        select(func.max(ConfigVersion.version))
        .where(ConfigVersion.service_environment_id == place.id)
    )  # fmt: skip
    # Only what the team changed. Defaults keep applying to the rest.
    version = ConfigVersion(
        service_environment_id=place.id, version=(last or 0) + 1, values=values,
        note=note, created_by=principal.user.id,
    )  # fmt: skip
    session.add(version)
    session.flush()
    session.refresh(version)
    record(session, principal.user, "config.changed", "environment", place.namespace,
           after={"version": version.version, "note": note,
                  "settings": sorted(values)})  # fmt: skip
    return version
