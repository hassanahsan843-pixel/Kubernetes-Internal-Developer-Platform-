import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select

from app.applications.models import Application, Service
from app.auth.access import Principal, Require
from app.core.db import DbSession
from app.core.errors import not_found
from app.core.permissions import Permission
from app.environments.cluster import Resources, look
from app.environments.models import Environment

router = APIRouter(tags=["environments"])
Reader = Annotated[Principal, Depends(Require(Permission.CATALOG_READ))]


class EnvironmentOut(BaseModel):
    slug: str
    name: str
    description: str
    requires_approval: bool


class ServiceResources(Resources):
    service: str
    application_id: str
    environment: str


@router.get("/environments")
def list_environments(session: DbSession, _: Reader) -> list[EnvironmentOut]:
    rows = session.scalars(select(Environment).order_by(Environment.rank))
    return [EnvironmentOut.model_validate(row, from_attributes=True) for row in rows]


@router.get("/services/{service_id}/environments/{environment}/resources")
def get_resources(
    service_id: uuid.UUID, environment: str, session: DbSession, principal: Reader
) -> ServiceResources:
    query = (
        select(Service.slug, Application.id)
        .join(Application, Application.id == Service.application_id)
        .where(Service.id == service_id)
    )
    teams = principal.visible_teams(Permission.CATALOG_READ)
    if teams is not None:
        query = query.where(Application.owner_team_id.in_(teams))
    found = session.execute(query).first()
    if not found:
        raise not_found("service")
    known = session.scalar(select(Environment.slug).where(Environment.slug == environment))
    if not known:
        raise not_found("environment")
    slug, application = found
    session.close()  # do not hold a database connection while waiting for the cluster
    return ServiceResources(**look(slug, known).model_dump(), service=slug, environment=known,
                            application_id=str(application))  # fmt: skip
