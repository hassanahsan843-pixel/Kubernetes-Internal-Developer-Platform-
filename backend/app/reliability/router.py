import uuid
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import AwareDatetime, BaseModel, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session, aliased

from app.applications.models import Application, Service
from app.audit.service import record
from app.auth.access import Principal, Require
from app.core.db import DbSession
from app.core.errors import Problem, not_found
from app.core.permissions import Permission as P
from app.deployments.models import Deployment, DeploymentEvent, ServiceEnvironment
from app.deployments.service import is_worker
from app.environments.models import Environment
from app.pipelines.models import Artifact, PipelineRun
from app.reliability import dora, incidents, slo
from app.reliability.models import Incident, IncidentEvent, Slo, SloMeasurement
from app.reliability.service import budgets
from app.users.models import User
from app.workers.jobs import enqueue_rules

router = APIRouter(tags=["reliability"])
Reader = Annotated[Principal, Depends(Require(P.CATALOG_READ))]
Keeper = Annotated[Principal, Depends(Require(P.RELIABILITY_MANAGE))]
Objective = Annotated[float, Field(ge=50, le=99.99)]
Text = Annotated[str, Field(min_length=3, max_length=2000)]


class NewSlo(BaseModel):
    service_id: uuid.UUID
    environment: str
    kind: Literal["availability", "latency"]
    objective: Objective
    threshold_ms: Literal[slo.THRESHOLDS] | None = None
    window_days: Literal[7, 30] = 30

    @model_validator(mode="after")
    def _limit_belongs_to_latency(self):
        if (self.kind == "latency") != (self.threshold_ms is not None):
            raise ValueError("A time limit belongs to a latency objective, and only to that.")
        return self


class ChangedSlo(BaseModel):
    objective: Objective
    window_days: Literal[7, 30]


class SloOut(BaseModel):
    id: uuid.UUID
    service_id: uuid.UUID
    service: str
    environment: str
    kind: str
    objective: float
    threshold_ms: int | None
    window_days: int
    good: float
    total: float
    compliance: float | None
    remaining: float | None
    policy: str  # open, careful, blocked or unknown
    measured_at: datetime | None
    alerts_published: bool
    can_edit: bool


class Day(BaseModel):
    day: datetime
    bad: float
    total: float
    remaining: float | None  # of the whole budget, at the end of this day


class BudgetOut(SloOut):
    days: list[Day]


class IncidentOut(BaseModel):
    id: uuid.UUID
    number: int
    title: str
    severity: int
    state: str
    source: str
    service_id: uuid.UUID
    service: str
    environment: str
    firing: list[str]
    deployment_id: uuid.UUID | None
    lead: str | None
    started_at: datetime
    detected_at: datetime
    recovered_at: datetime | None
    resolved_at: datetime | None


class IncidentPage(BaseModel):
    items: list[IncidentOut]
    next_cursor: uuid.UUID | None


class IncidentEventOut(BaseModel):
    at: datetime
    kind: str
    message: str
    actor: str
    deployment_id: uuid.UUID | None


class IncidentDetail(IncidentOut):
    acknowledged_at: datetime | None
    closed_at: datetime | None
    events: list[IncidentEventOut]
    has_report: bool
    next_states: list[str]  # what this person may choose now
    can_edit: bool


class NewIncident(BaseModel):
    service_id: uuid.UUID
    environment: str
    title: Annotated[str, Field(min_length=3, max_length=200)]
    severity: Annotated[int, Field(ge=1, le=4)]
    started_at: AwareDatetime | None = None


class Transition(BaseModel):
    state: Literal["acknowledged", "investigating", "mitigating", "resolved", "closed"]
    message: Annotated[str, Field(max_length=2000)] = ""


class Severity(BaseModel):
    severity: Annotated[int, Field(ge=1, le=4)]
    reason: Text


class Note(BaseModel):
    message: Text


class Report(BaseModel):
    text: Annotated[str, Field(min_length=1, max_length=50_000)]
    saved: bool = False  # false for a draft that nobody has saved yet


class DoraOut(BaseModel):
    days: int
    changes: int
    deployments: int
    per_day: float
    lead_median: float | None
    lead_p90: float | None
    failures: int
    failure_rate: float | None
    recovery_median: float | None
    unrecovered: int
    incidents: int
    detect_median: float | None
    repair_median: float | None


def _places(query, principal: Principal, permission: P = P.CATALOG_READ):
    """Join a query that has ServiceEnvironment to the service, and filter it by team."""
    query = (
        query.join(Service, Service.id == ServiceEnvironment.service_id)
        .join(Application, Application.id == Service.application_id)
        .join(Environment, Environment.id == ServiceEnvironment.environment_id)
    )
    teams = principal.visible_teams(permission)
    return query if teams is None else query.where(Application.owner_team_id.in_(teams))


def _place(session: Session, principal: Principal, service_id: uuid.UUID, environment: str):
    query = _places(select(ServiceEnvironment, Service, Environment, Application), principal)
    found = session.execute(
        query.where(Service.id == service_id, Environment.slug == environment)
    ).first()
    if not found:
        raise not_found("deployed service")
    _allow(principal, found[3].owner_team_id)
    return found


def _allow(principal: Principal, team: uuid.UUID) -> None:
    if not principal.can(P.RELIABILITY_MANAGE, team):
        raise Problem(403, "forbidden", "Only the owning team or an SRE can change this.")


# --- Objectives ---


def _slos(session: Session, principal: Principal, *where) -> list[SloOut]:
    query = select(Slo.id, ServiceEnvironment, Service, Environment, Application).join(
        ServiceEnvironment, ServiceEnvironment.id == Slo.service_environment_id
    )
    rows = session.execute(
        _places(query, principal).where(Slo.archived_at.is_(None), *where)
        .order_by(Service.slug, Environment.rank, Slo.kind)
    ).all()  # fmt: skip
    seen = {item.id: (item, left) for item, left in budgets(session, Slo.id.in_(
        [row[0] for row in rows]))}  # fmt: skip
    result = []
    for identifier, _, service, environment, application in rows:
        item, left = seen[identifier]
        result.append(SloOut(
            id=item.id, service_id=service.id, service=service.slug, environment=environment.slug,
            kind=item.kind, objective=item.objective, threshold_ms=item.threshold_ms,
            window_days=item.window_days, **asdict(left), policy=slo.policy(left.remaining),
            measured_at=item.measured_at, alerts_published=item.published_at is not None,
            can_edit=principal.can(P.RELIABILITY_MANAGE, application.owner_team_id),
        ))  # fmt: skip
    return result


def _slo(session: Session, principal: Principal, slo_id: uuid.UUID) -> SloOut:
    found = _slos(session, principal, Slo.id == slo_id)
    if not found:
        raise not_found("objective")
    return found[0]


def _editable(session: Session, principal: Principal, slo_id: uuid.UUID) -> Slo:
    if not _slo(session, principal, slo_id).can_edit:
        raise Problem(403, "forbidden", "Only the owning team or an SRE can change this.")
    return session.get(Slo, slo_id, with_for_update=True)


@router.get("/slos")
def list_slos(session: DbSession, principal: Reader, service_id: uuid.UUID | None = None,
              environment: str | None = None) -> list[SloOut]:  # fmt: skip
    where = [Service.id == service_id] if service_id else []
    where += [Environment.slug == environment] if environment else []
    return _slos(session, principal, *where)


@router.post("/slos", status_code=201)
def create_slo(body: NewSlo, session: DbSession, principal: Keeper) -> SloOut:
    place, service, _, _ = _place(session, principal, body.service_id, body.environment)
    if body.kind == "latency" and is_worker(session, service):
        raise Problem(422, "no_requests", "A worker answers no requests, so only the share of "
                      "work that succeeds can be an objective.")  # fmt: skip
    session.scalar(
        select(ServiceEnvironment.id).where(ServiceEnvironment.id == place.id).with_for_update()
    )
    if session.scalar(select(Slo.id).where(
        Slo.service_environment_id == place.id, Slo.kind == body.kind, Slo.archived_at.is_(None)
    )):  # fmt: skip
        raise Problem(409, "slo_exists", "There is already an objective of this kind here.")
    item = Slo(
        id=uuid.uuid7(), service_environment_id=place.id, kind=body.kind, objective=body.objective,
        threshold_ms=body.threshold_ms, window_days=body.window_days, created_by=principal.user.id,
    )  # fmt: skip
    session.add(item)
    session.flush()
    record(session, principal.user, "slo.created", "slo", item.id,
           after={"place": place.namespace, **body.model_dump(exclude={"service_id"})})  # fmt: skip
    enqueue_rules(session, place.id)
    return _slo(session, principal, item.id)


@router.patch("/slos/{slo_id}")
def change_slo(slo_id: uuid.UUID, body: ChangedSlo, session: DbSession,
               principal: Keeper) -> SloOut:  # fmt: skip
    item = _editable(session, principal, slo_id)
    before = {"objective": item.objective, "window_days": item.window_days}
    item.objective, item.window_days, item.published_at = body.objective, body.window_days, None
    session.flush()
    record(session, principal.user, "slo.changed", "slo", item.id, before=before,
           after=body.model_dump())  # fmt: skip
    enqueue_rules(session, item.service_environment_id)
    return _slo(session, principal, slo_id)


@router.delete("/slos/{slo_id}", status_code=204)
def delete_slo(slo_id: uuid.UUID, session: DbSession, principal: Keeper) -> None:
    """The numbers stay, so a report about the past remains correct."""
    item = _editable(session, principal, slo_id)
    item.archived_at, item.published_at = datetime.now(UTC), None
    record(session, principal.user, "slo.deleted", "slo", item.id,
           before={"kind": item.kind, "objective": item.objective})  # fmt: skip
    enqueue_rules(session, item.service_environment_id)


@router.get("/slos/{slo_id}/budget")
def get_budget(slo_id: uuid.UUID, session: DbSession, principal: Reader) -> BudgetOut:
    item = _slo(session, principal, slo_id)
    day = func.date_trunc("day", SloMeasurement.hour, "UTC")
    since = datetime.now(UTC) - timedelta(days=item.window_days)
    rows = session.execute(
        select(day, func.sum(SloMeasurement.bad), func.sum(SloMeasurement.total))
        .where(SloMeasurement.slo_id == slo_id, SloMeasurement.hour > since)
        .group_by(day).order_by(day)
    ).all()  # fmt: skip
    days, spent = [], 0.0
    everything = sum(total for _, _, total in rows)
    for at, bad, total in rows:
        spent += bad
        # Always against the budget of the whole period, so the last day equals today's value.
        left = slo.budget(item.objective, spent, everything).remaining
        days.append(Day(day=at, bad=bad, total=total, remaining=left))
    return BudgetOut(**item.model_dump(), days=days)


# --- Incidents ---

Lead = aliased(User)


def _incidents(principal: Principal):
    query = (
        select(Incident, ServiceEnvironment, Service, Environment, Application, Lead.email)
        .join(ServiceEnvironment, ServiceEnvironment.id == Incident.service_environment_id)
        .outerjoin(Lead, Lead.id == Incident.lead_id)
    )  # fmt: skip
    return _places(query, principal)


def _summary(row) -> dict:
    item, _, service, environment, _, lead = row
    return {
        "id": item.id, "number": item.number, "title": item.title, "severity": item.severity,
        "state": item.state, "source": item.source, "service_id": service.id,
        "service": service.slug, "environment": environment.slug, "firing": item.alerts,
        "deployment_id": item.deployment_id, "lead": lead, "started_at": item.started_at,
        "detected_at": item.detected_at, "recovered_at": item.recovered_at,
        "resolved_at": item.resolved_at,
    }  # fmt: skip


def _load(session: Session, principal: Principal, incident_id: uuid.UUID, *, change=False):
    row = session.execute(_incidents(principal).where(Incident.id == incident_id)).first()
    if not row:
        raise not_found("incident")
    if change:
        _allow(principal, row[4].owner_team_id)
        session.refresh(row[0], with_for_update=True)
    return row


def _events(session: Session, incident_id: uuid.UUID) -> list[IncidentEvent]:
    return list(session.scalars(
        select(IncidentEvent).where(IncidentEvent.incident_id == incident_id)
        .order_by(IncidentEvent.at, IncidentEvent.seq)
    ))  # fmt: skip


def _detail(session: Session, principal: Principal, incident_id: uuid.UUID) -> IncidentDetail:
    session.flush()
    row = _load(session, principal, incident_id)
    item, can_edit = row[0], principal.can(P.RELIABILITY_MANAGE, row[4].owner_team_id)
    return IncidentDetail(
        **_summary(row), acknowledged_at=item.acknowledged_at, closed_at=item.closed_at,
        events=[IncidentEventOut(at=e.at, kind=e.kind, message=e.message, actor=e.actor,
                                 deployment_id=e.deployment_id)
                for e in _events(session, incident_id)],
        has_report=item.report is not None, can_edit=can_edit,
        next_states=list(incidents.NEXT[item.state]) if can_edit else [],
    )  # fmt: skip


@router.get("/incidents")
def list_incidents(
    session: DbSession, principal: Reader, state: Literal["open", "all"] = "open",
    service_id: uuid.UUID | None = None, cursor: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> IncidentPage:  # fmt: skip
    query = _incidents(principal)
    if state == "open":
        query = query.where(Incident.state != "closed")
    if service_id:
        query = query.where(Service.id == service_id)
    if cursor:
        query = query.where(Incident.id < cursor)
    rows = session.execute(query.order_by(Incident.id.desc()).limit(limit + 1)).all()
    items = [IncidentOut(**_summary(row)) for row in rows[:limit]]
    return IncidentPage(items=items, next_cursor=items[-1].id if len(rows) > limit else None)


@router.post("/incidents", status_code=201)
def open_incident(body: NewIncident, session: DbSession, principal: Keeper) -> IncidentDetail:
    place = _place(session, principal, body.service_id, body.environment)[0]
    now = datetime.now(UTC)
    if body.started_at and body.started_at > now:
        raise Problem(422, "invalid_start", "An incident cannot start in the future.")
    if incidents.current(session, place.id):
        raise Problem(409, "incident_open", "There is already an open incident here. Add what you "
                      "know to that one.")  # fmt: skip
    item = incidents.open_incident(
        session, place, title=body.title, level=body.severity, source="person",
        started=body.started_at or now, actor=principal.user,
    )  # fmt: skip
    return _detail(session, principal, item.id)


@router.get("/incidents/{incident_id}")
def get_incident(incident_id: uuid.UUID, session: DbSession, principal: Reader) -> IncidentDetail:
    return _detail(session, principal, incident_id)


@router.post("/incidents/{incident_id}/transition")
def move_incident(incident_id: uuid.UUID, body: Transition, session: DbSession,
                  principal: Keeper) -> IncidentDetail:  # fmt: skip
    item = _load(session, principal, incident_id, change=True)[0]
    now, before = datetime.now(UTC), item.state
    if body.state not in incidents.NEXT[before]:
        raise Problem(409, "not_possible", f"An incident that is {before} cannot become "
                      f"{body.state}. Someone else may have changed it.")  # fmt: skip
    if body.state == "resolved" and any(not name.startswith("slow") for name in item.alerts):
        raise Problem(409, "still_firing", "An alert still fires, so visitors still notice it.")
    if body.state == "closed" and item.severity <= 2 and not item.report:
        raise Problem(409, "report_needed", "Save the report first. An incident this serious "
                      "needs one.")  # fmt: skip
    if before == "resolved" and body.state == "investigating":
        if incidents.current(session, item.service_environment_id):
            raise Problem(409, "incident_open", "A newer incident is open here. Continue there.")
        incidents.reopen(session, item, body.message or "It was not over", principal.user)
        return _detail(session, principal, incident_id)
    item.state = body.state
    if body.state == "acknowledged":
        item.acknowledged_at, item.lead_id = now, principal.user.id
    elif body.state == "resolved":
        item.resolved_at, item.recovered_at = now, item.recovered_at or now
    elif body.state == "closed":
        item.closed_at = now
    what = body.state.capitalize() + (f": {body.message}" if body.message else "")
    incidents.note(session, item, "state", what, actor=principal.user.email)
    record(session, principal.user, f"incident.{body.state}", "incident", item.id,
           before={"state": before}, after={"state": body.state})  # fmt: skip
    return _detail(session, principal, incident_id)


@router.post("/incidents/{incident_id}/severity")
def set_severity(incident_id: uuid.UUID, body: Severity, session: DbSession,
                 principal: Keeper) -> IncidentDetail:  # fmt: skip
    item = _load(session, principal, incident_id, change=True)[0]
    if item.state == "closed":
        raise Problem(409, "closed", "This incident is closed.")
    before, item.severity = item.severity, body.severity
    incidents.note(session, item, "state", f"Severity {before} became {body.severity}: "
                   f"{body.reason}", actor=principal.user.email)  # fmt: skip
    record(session, principal.user, "incident.severity", "incident", item.id,
           before={"severity": before}, after=body.model_dump())  # fmt: skip
    return _detail(session, principal, incident_id)


@router.post("/incidents/{incident_id}/notes", status_code=201)
def add_note(incident_id: uuid.UUID, body: Note, session: DbSession,
             principal: Keeper) -> IncidentDetail:  # fmt: skip
    item = _load(session, principal, incident_id, change=True)[0]
    incidents.note(session, item, "note", body.message, actor=principal.user.email)
    return _detail(session, principal, incident_id)


@router.get("/incidents/{incident_id}/report")
def get_report(incident_id: uuid.UUID, session: DbSession, principal: Reader) -> Report:
    item, place, *_ = _load(session, principal, incident_id)
    if item.report is not None:
        return Report(text=item.report, saved=True)
    text = incidents.draft(item, place.namespace, _events(session, incident_id))
    return Report(text=text[:50_000])


@router.put("/incidents/{incident_id}/report")
def save_report(incident_id: uuid.UUID, body: Report, session: DbSession,
                principal: Keeper) -> Report:  # fmt: skip
    item = _load(session, principal, incident_id, change=True)[0]
    if item.state == "closed":
        raise Problem(409, "closed", "The report of a closed incident stays as it is.")
    if item.severity <= 2 and "\nTODO\n" in body.text.replace("\r", "") + "\n":
        raise Problem(422, "report_unfinished", "Some sections still say TODO.")
    item.report = body.text
    record(session, principal.user, "incident.report", "incident", item.id,
           after={"length": len(body.text)})  # fmt: skip
    return Report(text=body.text, saved=True)


# --- Delivery ---


@router.get("/analytics/dora")
def get_dora(
    session: DbSession, principal: Reader, days: Annotated[int, Query(ge=1, le=365)] = 30,
    include_tests: bool = False, service_id: uuid.UUID | None = None,
) -> DoraOut:  # fmt: skip
    since = datetime.now(UTC) - timedelta(days=days)
    more = [Service.id == service_id] if service_id else []
    if not include_tests:
        more.append(Deployment.test.is_(False))
    undone = aliased(Deployment)
    seen = (
        select(func.min(DeploymentEvent.at))
        .where(DeploymentEvent.deployment_id == Deployment.id,
               DeploymentEvent.state.in_(("rolling_back", "failed"))).scalar_subquery()
    )  # fmt: skip
    query = (
        select(Deployment, PipelineRun.started_at, seen)
        .join(ServiceEnvironment, ServiceEnvironment.id == Deployment.service_environment_id)
        .join(Artifact, Artifact.id == Deployment.artifact_id)
        .join(PipelineRun, PipelineRun.id == Artifact.run_id)
    )
    rows = session.execute(
        _places(query, principal).where(
            Environment.requires_approval, Deployment.finished_at >= since,
            Deployment.rollback_of_id.is_(None), *more,
            Deployment.state.in_(("succeeded", "failed", "rolled_back", "rollback_failed")))
    ).all()  # fmt: skip
    ids = [row[0].id for row in rows]
    query = select(undone).where(undone.rollback_of_id.in_(ids)).order_by(undone.id.desc())
    later = {d.rollback_of_id: d for d in session.scalars(query)}
    query = select(Incident).where(Incident.deployment_id.in_(ids)).order_by(Incident.id.desc())
    linked = {i.deployment_id: i for i in session.scalars(query)}
    changes = []
    for item, built, stopped in rows:
        back, incident = later.get(item.id), linked.get(item.id)
        if item.state != "succeeded":
            recovered = item.finished_at if item.state == "rolled_back" else None
            noticed = stopped or item.finished_at
            recovered = recovered or (incident.recovered_at if incident else None)
        else:
            noticed = incident.detected_at if incident else back.created_at if back else None
            recovered = (incident.recovered_at if incident else None) or (
                back.finished_at if back and back.state == "succeeded" else None)  # fmt: skip
        changes.append(dora.Change(
            built_at=built, finished_at=item.finished_at, succeeded=item.state == "succeeded",
            failed=item.state != "succeeded" or bool(back or incident),
            failure_seen=noticed, recovered_at=recovered,
        ))  # fmt: skip
    query = _incidents(principal).where(
        Environment.requires_approval, Incident.detected_at >= since
    )
    if not include_tests:
        tests = select(Deployment.id).where(Deployment.test)
        query = query.where(Incident.deployment_id.is_(None) | Incident.deployment_id.not_in(tests))
    found = [row[0] for row in session.execute(
        query.where(Service.id == service_id) if service_id else query)]  # fmt: skip
    detected = [(i.detected_at - i.started_at).total_seconds() for i in found]
    repaired = [(i.recovered_at - i.started_at).total_seconds() for i in found if i.recovered_at]
    return DoraOut(
        days=days, **asdict(dora.calculate(changes, days)), incidents=len(found),
        detect_median=dora.percentile(detected, 0.5), repair_median=dora.percentile(repaired, 0.5),
    )  # fmt: skip
