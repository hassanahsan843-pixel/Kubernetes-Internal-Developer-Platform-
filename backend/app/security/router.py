import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session, aliased

from app.applications.models import Application, Service
from app.audit.service import record
from app.auth.access import Principal, Require
from app.core.db import DbSession
from app.core.errors import Problem, not_found
from app.core.permissions import Permission as P
from app.deployments.models import Deployment, ServiceEnvironment
from app.environments.cluster import Unreachable
from app.environments.models import Environment
from app.pipelines.models import Artifact
from app.security import reports, service
from app.security.models import Finding, PolicyException
from app.security.reports import Violation
from app.security.scanner import LEVELS
from app.users.models import User
from app.workers.jobs import enqueue_exception, enqueue_scan

router = APIRouter(prefix="/security", tags=["security"])
Reader = Annotated[Principal, Depends(Require(P.CATALOG_READ))]
Writer = Annotated[Principal, Depends(Require(P.CATALOG_WRITE))]
Approver = Annotated[Principal, Depends(Require(P.POLICY_MANAGE))]
Reason = Annotated[str, Field(min_length=10, max_length=500)]


class PlaceOut(BaseModel):
    service_id: uuid.UUID
    service: str
    environment: str
    artifact_id: uuid.UUID
    commit_sha: str
    vulnerabilities: dict[str, int]
    scanned_at: datetime | None
    # Empty means that nothing is broken. None means that nobody knows.
    violations: list[Violation] | None
    can_edit: bool


class Overview(BaseModel):
    policies: Literal["checked", "not_installed", "unknown"]
    places: list[PlaceOut]


class FindingOut(BaseModel):
    id: uuid.UUID
    vulnerability: str
    severity: str
    package: str
    installed: str
    fixed: str
    title: str
    url: str
    service: str
    commit_sha: str
    environments: list[str]
    first_seen_at: datetime


class FindingPage(BaseModel):
    items: list[FindingOut]
    total: int


class NewException(BaseModel):
    service_id: uuid.UUID
    environment: str
    policy: Literal[tuple(service.EXCEPTIONS)]
    reason: Reason
    days: Annotated[int, Field(ge=1, le=90)]


class Decision(BaseModel):
    decision: Literal["approved", "rejected"]
    comment: Annotated[str, Field(max_length=500)] = ""


class ExceptionOut(BaseModel):
    id: uuid.UUID
    service_id: uuid.UUID
    service: str
    environment: str
    policy: str
    reason: str
    state: Literal["waiting", "active", "rejected", "ended"]
    requested_by: str
    created_at: datetime
    expires_at: datetime
    decided_by: str | None
    comment: str
    in_cluster: bool  # whether Git already holds the current state
    can_decide: bool
    can_end: bool


def _mine(query, principal: Principal, permission: P = P.CATALOG_READ):
    query = (
        query.join(Service, Service.id == ServiceEnvironment.service_id)
        .join(Application, Application.id == Service.application_id)
        .join(Environment, Environment.id == ServiceEnvironment.environment_id)
    )  # fmt: skip
    teams = principal.visible_teams(permission)
    return query if teams is None else query.where(Application.owner_team_id.in_(teams))


def _running(principal: Principal):
    query = (
        select(ServiceEnvironment, Service, Environment, Application, Artifact)
        .join(Deployment, Deployment.id == ServiceEnvironment.known_good_id)
        .join(Artifact, Artifact.id == Deployment.artifact_id)
    )  # fmt: skip
    return _mine(query, principal).order_by(Service.slug, Environment.rank)


@router.get("/overview")
def overview(session: DbSession, principal: Reader) -> Overview:
    rows = session.execute(_running(principal)).all()
    session.commit()  # the cluster can be slow, and a waiting connection helps nobody
    try:
        broken, state = reports.violations(), "checked"
    except reports.NotInstalled:
        broken, state = None, "not_installed"
    except Unreachable:
        broken, state = None, "unknown"
    return Overview(policies=state, places=[
        PlaceOut(
            service_id=svc.id, service=svc.slug, environment=environment.slug,
            artifact_id=artifact.id, commit_sha=artifact.commit_sha,
            vulnerabilities=artifact.vulnerabilities or {}, scanned_at=artifact.scanned_at,
            violations=None if broken is None else broken.get(place.namespace, []),
            can_edit=principal.can(P.CATALOG_WRITE, application.owner_team_id),
        )
        for place, svc, environment, application, artifact in rows
    ])  # fmt: skip


@router.get("/findings")
def findings(session: DbSession, principal: Reader,
             severity: Literal[LEVELS] | None = None, fixable: bool = False,
             service_id: uuid.UUID | None = None,
             offset: Annotated[int, Query(ge=0)] = 0) -> FindingPage:  # fmt: skip
    """Known vulnerabilities in the images that run now, worst first."""
    # Placement comes first, so nobody learns about a service of another team.
    places = (
        _mine(select(Deployment.artifact_id, Service.slug,
                     func.array_agg(Environment.slug).label("environments"))
              .select_from(ServiceEnvironment)
              .join(Deployment, Deployment.id == ServiceEnvironment.known_good_id), principal)
        .group_by(Deployment.artifact_id, Service.slug)
    )  # fmt: skip
    if service_id:
        places = places.where(Service.id == service_id)
    places = places.subquery()
    query = (
        select(Finding, places.c.slug, places.c.environments, Artifact.commit_sha)
        .join(places, places.c.artifact_id == Finding.artifact_id)
        .join(Artifact, Artifact.id == Finding.artifact_id)
        .where(Finding.gone_at.is_(None))
    )  # fmt: skip
    if severity:
        query = query.where(Finding.severity == severity)
    if fixable:
        query = query.where(Finding.fixed != "")
    total = session.scalar(select(func.count()).select_from(query.subquery()))
    worst = case({level: i for i, level in enumerate(LEVELS)}, value=Finding.severity)
    rows = session.execute(
        query.order_by(worst, Finding.first_seen_at.desc(), Finding.id).limit(50).offset(offset)
    ).all()
    return FindingPage(total=total, items=[
        FindingOut(
            id=f.id, vulnerability=f.vulnerability, severity=f.severity, package=f.package,
            installed=f.installed, fixed=f.fixed, title=f.title, url=f.url, service=slug,
            commit_sha=commit, environments=sorted(where), first_seen_at=f.first_seen_at,
        )
        for f, slug, where, commit in rows
    ])  # fmt: skip


@router.post("/scans/{artifact_id}", status_code=202)
def scan_again(artifact_id: uuid.UUID, session: DbSession, principal: Reader) -> dict[str, str]:
    found = session.execute(
        select(Artifact, Application.owner_team_id)
        .join(Service, Service.id == Artifact.service_id)
        .join(Application, Application.id == Service.application_id)
        .where(Artifact.id == artifact_id)
    ).first()  # fmt: skip
    if not found or not principal.can(P.CATALOG_READ, found[1]):
        raise not_found("build")
    if not any(principal.can(allowed, found[1]) for allowed in (P.CATALOG_WRITE, P.POLICY_MANAGE)):
        raise Problem(403, "forbidden", "Only the owning team or security can start a scan.")
    if found[0].status != "verified":
        raise Problem(409, "not_verified", "Only an image with verified evidence can be scanned.")
    enqueue_scan(session, artifact_id)
    return {"status": "waiting"}


# --- Exceptions ---

Asker, Decider = aliased(User), aliased(User)


def _exceptions(session: Session, principal: Principal, *where) -> list[ExceptionOut]:
    query = (
        select(PolicyException, Service, Environment, Application, Asker.email, Decider.email)
        .join(ServiceEnvironment, ServiceEnvironment.id == PolicyException.service_environment_id)
        .join(Asker, Asker.id == PolicyException.requested_by)
        .outerjoin(Decider, Decider.id == PolicyException.decided_by)
    )  # fmt: skip
    rows = session.execute(
        _mine(query, principal).where(*where).order_by(PolicyException.id.desc()).limit(100)
    )
    return [_exception(principal, *row) for row in rows]


def _exception(principal, item, svc, environment, application, asker, decider) -> ExceptionOut:
    over = item.ended_at is not None or item.expires_at <= datetime.now(UTC)
    if item.decision == "rejected":
        state = "rejected"
    elif over:
        state = "ended"
    else:
        state = "active" if item.decision else "waiting"
    security = principal.can(P.POLICY_MANAGE, application.owner_team_id)
    return ExceptionOut(
        id=item.id, service_id=svc.id, service=svc.slug, environment=environment.slug,
        policy=item.policy, reason=item.reason, state=state, requested_by=asker,
        created_at=item.created_at, expires_at=item.expires_at, decided_by=decider,
        comment=item.comment, in_cluster=item.published_at is not None,
        can_decide=state == "waiting" and security and item.requested_by != principal.user.id,
        can_end=state in ("waiting", "active")
        and (security or principal.can(P.CATALOG_WRITE, application.owner_team_id)),
    )  # fmt: skip


def _one(session: Session, principal: Principal, exception_id: uuid.UUID) -> ExceptionOut:
    session.flush()
    found = _exceptions(session, principal, PolicyException.id == exception_id)
    if not found:
        raise not_found("exception")
    return found[0]


@router.get("/exceptions")
def list_exceptions(session: DbSession, principal: Reader,
                    show: Literal["open", "all"] = "open") -> list[ExceptionOut]:  # fmt: skip
    valid = PolicyException.decision.is_distinct_from("rejected")
    open_ones = [PolicyException.ended_at.is_(None), PolicyException.expires_at > func.now(), valid]
    where = [] if show == "all" else open_ones
    return _exceptions(session, principal, *where)


@router.post("/exceptions", status_code=201)
def ask(body: NewException, session: DbSession, principal: Writer) -> ExceptionOut:
    query = _mine(select(ServiceEnvironment, Application), principal).where(
        Service.id == body.service_id, Environment.slug == body.environment)  # fmt: skip
    found = session.execute(query).first()
    if not found:
        raise not_found("deployed service")
    place, application = found
    if not principal.can(P.CATALOG_WRITE, application.owner_team_id):
        raise Problem(403, "forbidden", "Only the owning team can ask for an exception.")
    session.scalar(
        select(ServiceEnvironment.id).where(ServiceEnvironment.id == place.id).with_for_update()
    )
    service.end_expired(session)
    if session.scalar(select(PolicyException.id).where(
        PolicyException.service_environment_id == place.id, PolicyException.policy == body.policy,
        PolicyException.ended_at.is_(None), PolicyException.decision.is_distinct_from("rejected"),
    )):  # fmt: skip
        raise Problem(409, "exception_exists", "There is already an open exception for this.")
    item = PolicyException(
        id=uuid.uuid7(), service_environment_id=place.id, policy=body.policy, reason=body.reason,
        requested_by=principal.user.id, expires_at=datetime.now(UTC) + timedelta(days=body.days),
    )  # fmt: skip
    session.add(item)
    record(session, principal.user, "exception.requested", "policy_exception", item.id, after={
        "place": place.namespace, "policy": body.policy, "days": body.days,
        "reason": body.reason})  # fmt: skip
    return _one(session, principal, item.id)


@router.post("/exceptions/{exception_id}/decision")
def decide(exception_id: uuid.UUID, body: Decision, session: DbSession,
           principal: Approver) -> ExceptionOut:  # fmt: skip
    _one(session, principal, exception_id)
    item = session.get(PolicyException, exception_id, with_for_update=True, populate_existing=True)
    if item.requested_by == principal.user.id:
        raise Problem(403, "own_request", "You cannot decide on your own request.")
    if item.decision or item.ended_at or item.expires_at <= datetime.now(UTC):
        raise Problem(409, "already_decided", "This no longer waits for a decision.")
    item.decision, item.comment = body.decision, body.comment
    item.decided_by, item.decided_at = principal.user.id, datetime.now(UTC)
    record(session, principal.user, f"exception.{body.decision}", "policy_exception", item.id,
           after={"policy": item.policy, "comment": body.comment})  # fmt: skip
    if body.decision == "approved":
        enqueue_exception(session, item.id)
    return _one(session, principal, exception_id)


@router.post("/exceptions/{exception_id}/end")
def end(exception_id: uuid.UUID, session: DbSession, principal: Reader) -> ExceptionOut:
    seen = _one(session, principal, exception_id)
    item = session.get(PolicyException, exception_id, with_for_update=True, populate_existing=True)
    if not seen.can_end:
        raise Problem(403, "forbidden", "Only the owning team or security can end this.")
    if item.ended_at or item.decision == "rejected":
        raise Problem(409, "already_ended", "This exception has already ended.")
    item.ended_at, item.published_at = datetime.now(UTC), None
    record(session, principal.user, "exception.ended", "policy_exception", item.id,
           before={"policy": item.policy})  # fmt: skip
    if item.decision:
        enqueue_exception(session, item.id)
    return _one(session, principal, exception_id)
