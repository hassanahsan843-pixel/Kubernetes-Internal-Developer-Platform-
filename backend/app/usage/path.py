"""How well the prepared way works: from a template to production, and what people use."""

import uuid
from datetime import UTC, datetime, timedelta
from statistics import median
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import func, select

from app.applications.models import Application, Service
from app.auth.access import Principal, Require
from app.core.db import DbSession
from app.core.permissions import Permission as P
from app.creations.models import Creation
from app.deployments.models import Deployment, ServiceEnvironment
from app.environments.cluster import Cluster, Unreachable
from app.environments.models import Environment
from app.monitoring.sources import PROMETHEUS
from app.reliability.dora import percentile
from app.templates.models import Template, TemplateVersion, version_order

router = APIRouter(prefix="/analytics", tags=["analytics"])
Reader = Annotated[Principal, Depends(Require(P.CATALOG_READ))]
DAYS = 7
CALLS = "sum by (method, route) (increase(idp_http_request_duration_seconds_count{%s}[7d]))"


class TemplateAdoption(BaseModel):
    template: str
    services: int
    newest: int  # how many of them have its newest version


class Path(BaseModel):
    """Services started from a template in this time, and how far each came until now."""

    days: int
    started: int
    created: int
    failed: int
    released: int  # ran in any environment
    production: int
    first_release_median: float | None  # seconds, of those that were released
    first_release_p90: float | None
    first_production_median: float | None
    templates: list[TemplateAdoption]  # all services, whenever they were made
    without_template: int


class Call(BaseModel):
    method: str
    route: str
    requests: int
    failed: int  # because of a fault in the platform


class Calls(BaseModel):
    known: bool
    days: int = DAYS
    items: list[Call] = []


def _firsts(session, *where) -> dict[uuid.UUID, datetime]:
    """When each service was released for the first time."""
    return dict(session.execute(
        select(ServiceEnvironment.service_id, func.min(Deployment.finished_at))
        .join(Deployment, Deployment.service_environment_id == ServiceEnvironment.id)
        .join(Environment, Environment.id == ServiceEnvironment.environment_id)
        .where(Deployment.state == "succeeded", Deployment.rollback_of_id.is_(None),
               Deployment.test.is_(False), *where)
        .group_by(ServiceEnvironment.service_id)).all())  # fmt: skip


@router.get("/golden-path")
def get_path(session: DbSession, principal: Reader,
             days: Annotated[int, Query(ge=1, le=365)] = 90) -> Path:  # fmt: skip
    teams = principal.visible_teams(P.CATALOG_READ)
    mine = [] if teams is None else [Application.owner_team_id.in_(teams)]
    since = datetime.now(UTC) - timedelta(days=days)
    made = session.execute(
        select(Creation.service_id, Creation.created_at, Creation.status)
        .join(Service, Service.id == Creation.service_id)
        .join(Application, Application.id == Service.application_id)
        .where(Creation.created_at >= since, *mine)
    ).all()  # fmt: skip
    ran, real = _firsts(session), _firsts(session, Environment.requires_approval)
    first = [(ran[i] - at).total_seconds() for i, at, _ in made if i in ran]
    live = [(real[i] - at).total_seconds() for i, at, _ in made if i in real]
    versions = {v.id: v for v in session.scalars(select(TemplateVersion))}
    newest: dict[uuid.UUID, TemplateVersion] = {}
    for one in sorted(versions.values(), key=version_order):
        newest[one.template_id] = one
    used = session.scalars(
        select(Service.template_version_id)
        .join(Application, Application.id == Service.application_id).where(*mine)
    ).all()  # fmt: skip
    current = [versions[i] for i in used if i]
    return Path(
        days=days, started=len(made), created=sum(row[2] == "succeeded" for row in made),
        failed=sum(row[2] == "failed" for row in made), released=len(first), production=len(live),
        first_release_median=median(first) if first else None,
        first_release_p90=percentile(first, 0.9),
        first_production_median=median(live) if live else None,
        templates=[
            TemplateAdoption(
                template=template.name, services=sum(v.template_id == template.id for v in current),
                newest=sum(v is newest.get(template.id) for v in current))
            for template in session.scalars(select(Template).order_by(Template.name))],
        without_template=sum(i is None for i in used),
    )  # fmt: skip


@router.get("/api-usage")
def get_calls(principal: Reader) -> Calls:
    """What of the platform's own interface is used. Counts only, nothing about who."""
    try:
        with Cluster() as api:
            found = [api.get(f"{PROMETHEUS}/query", query=CALLS % which)
                     for which in ("", 'code=~"5.."')]  # fmt: skip
    except Unreachable:
        return Calls(known=False)
    if None in found:
        return Calls(known=False)
    seen, broken = (
        {(s["metric"].get("method", ""), s["metric"].get("route", "")): round(float(s["value"][1]))
         for s in reply["data"]["result"]} for reply in found)  # fmt: skip
    items = [Call(method=method, route=route, requests=count, failed=broken.get((method, route), 0))
             for (method, route), count in seen.items() if count]  # fmt: skip
    return Calls(known=True, items=sorted(items, key=lambda i: (-i.requests, i.route))[:50])
