import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query
from pydantic import AwareDatetime, BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.applications.models import Application, Service
from app.auth.access import Principal, Require
from app.core.db import DbSession
from app.core.errors import Problem, not_found
from app.core.permissions import Permission
from app.deployments.models import Deployment, ServiceEnvironment
from app.environments.access import locate
from app.environments.cluster import Unreachable
from app.environments.models import Environment
from app.monitoring import sources

router = APIRouter(tags=["monitoring"])
Reader = Annotated[Principal, Depends(Require(Permission.CATALOG_READ))]
KEPT = timedelta(days=7)  # logs are deleted after this, traces after three days
Trace = Annotated[str, Path(pattern="^[0-9a-f]{32}$")]


class ServiceHealth(sources.Overview):
    service_id: uuid.UUID
    service: str
    application: str


class Release(BaseModel):
    id: uuid.UUID
    at: datetime
    version: str
    state: str


class ServiceNumbers(sources.Numbers):
    service: str
    application_id: uuid.UUID
    releases: list[Release]


class TraceDetails(BaseModel):
    trace_id: str
    at: datetime
    spans: list[sources.Span]
    logs: list[sources.Line] | None  # None means that the logs could not be read


def _ask(call, *args, **options):
    """No answer is reported as such, so nobody takes silence for a healthy service."""
    try:
        return call(*args, **options)
    except (Unreachable, KeyError, TypeError, ValueError) as error:
        raise Problem(503, "monitoring_unavailable", "Monitoring does not answer. This says "
                      "nothing about the services themselves.") from error  # fmt: skip


def _visible(principal: Principal, query):
    teams = principal.visible_teams(Permission.CATALOG_READ)
    return query if teams is None else query.where(Application.owner_team_id.in_(teams))


def _place(session: Session, principal: Principal, service_id: uuid.UUID, environment: str):
    place = locate(session, principal, service_id, environment)
    session.close()  # do not hold a database connection while waiting for the cluster
    return place


def _period(start: datetime | None, end: datetime | None, default: timedelta):
    now = datetime.now(UTC)
    end = min(end or now, now)
    start = max(start or end - default, now - KEPT)
    if start >= end:
        raise Problem(422, "invalid_period", "The period must end after it starts, and logs and "
                      "traces go back at most 7 days.")  # fmt: skip
    return start, end


@router.get("/monitoring")
def list_health(environment: str, session: DbSession, principal: Reader) -> list[ServiceHealth]:
    if not session.scalar(select(Environment.id).where(Environment.slug == environment)):
        raise not_found("environment")
    query = (
        select(Service.id, Service.slug, Application.name, ServiceEnvironment.namespace)
        .join(Application, Application.id == Service.application_id)
        .join(ServiceEnvironment, ServiceEnvironment.service_id == Service.id)
        .join(Environment, Environment.id == ServiceEnvironment.environment_id)
        .where(Environment.slug == environment)
        .order_by(Service.slug)
    )
    services = session.execute(_visible(principal, query)).all()
    session.close()
    if not services:
        return []
    seen = _ask(sources.overview, environment)
    return [
        ServiceHealth(service_id=service_id, service=slug, application=application,
                      **seen.get(namespace, sources.Overview()).model_dump())
        for service_id, slug, application, namespace in services
    ]  # fmt: skip


@router.get("/monitoring/missing")
def list_missing(principal: Reader) -> list[str]:
    return _ask(sources.not_measured)


@router.get("/monitoring/alerts")
def list_platform_alerts(principal: Reader) -> list[str]:
    return _ask(sources.platform_alerts)


@router.get("/services/{service_id}/environments/{environment}/metrics")
def get_metrics(
    service_id: uuid.UUID, environment: str, session: DbSession, principal: Reader,
    minutes: Annotated[int, Query(ge=5, le=15 * 24 * 60)] = 60,
) -> ServiceNumbers:  # fmt: skip
    place = locate(session, principal, service_id, environment)
    since = datetime.now(UTC) - timedelta(minutes=minutes)
    rows = session.scalars(
        select(Deployment)
        .join(ServiceEnvironment, ServiceEnvironment.id == Deployment.service_environment_id)
        .where(ServiceEnvironment.namespace == place.namespace, Deployment.created_at >= since)
        .order_by(Deployment.created_at.desc())
        .limit(20)
    )
    releases = [
        Release(id=row.id, at=row.created_at, state=row.state,
                version=str(row.release["values"]["version"]))
        for row in rows
    ]  # fmt: skip
    session.close()
    seen = _ask(sources.numbers, place.namespace, place.service, minutes)
    return ServiceNumbers(**seen.model_dump(), service=place.service, releases=releases,
                          application_id=place.application_id)  # fmt: skip


@router.get("/services/{service_id}/environments/{environment}/logs")
def get_logs(
    service_id: uuid.UUID, environment: str, session: DbSession, principal: Reader,
    start: AwareDatetime | None = None, end: AwareDatetime | None = None,
    search: Annotated[str, Query(max_length=200)] = "",
    level: Literal["", "warning", "error"] = "",
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> list[sources.Line]:  # fmt: skip
    place = _place(session, principal, service_id, environment)
    period = _period(start, end, timedelta(hours=1))
    return _ask(sources.logs, [place.namespace], *period, search=search, level=level,
                limit=limit)  # fmt: skip


@router.get("/services/{service_id}/environments/{environment}/traces")
def list_traces(
    service_id: uuid.UUID, environment: str, session: DbSession, principal: Reader,
    start: AwareDatetime | None = None, end: AwareDatetime | None = None, failed: bool = False,
) -> list[sources.TraceSummary]:  # fmt: skip
    place = _place(session, principal, service_id, environment)
    period = _period(start, end, timedelta(hours=1))
    return _ask(sources.traces, place.namespace, *period, failed=failed)


@router.get("/services/{service_id}/environments/{environment}/traces/{trace_id}")
def get_trace(
    service_id: uuid.UUID, environment: str, trace_id: Trace, session: DbSession, principal: Reader
) -> TraceDetails:
    place = locate(session, principal, service_id, environment)
    query = select(ServiceEnvironment.namespace).join(
        Service, Service.id == ServiceEnvironment.service_id
    ).join(Application, Application.id == Service.application_id)  # fmt: skip
    visible = {*session.scalars(_visible(principal, query)), place.namespace}
    session.close()
    found = _ask(sources.trace, trace_id, visible)
    # Someone else's trace looks the same as one that does not exist.
    if not found or all(span.namespace != place.namespace for span in found[1]):
        raise not_found("trace")
    at, spans = found
    return TraceDetails(trace_id=trace_id, at=at, spans=spans,
                        logs=_trace_logs(trace_id, at, spans))  # fmt: skip


def _trace_logs(trace_id: str, at: datetime, spans: list[sources.Span]):
    namespaces = sorted({span.namespace for span in spans if span.namespace})
    end = at + timedelta(seconds=max(span.offset + span.seconds for span in spans))
    margin = timedelta(minutes=1)
    try:
        lines = sources.logs(namespaces, at - margin, end + margin, trace_id=trace_id, limit=500)
    except Unreachable, KeyError, TypeError, ValueError:
        return None  # the trace is still worth showing
    return lines[::-1]  # in the order they happened
