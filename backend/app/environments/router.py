import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select

from app.auth.access import Principal, Require
from app.core.db import DbSession
from app.core.permissions import Permission
from app.environments.access import locate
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
    place = locate(session, principal, service_id, environment)
    session.close()  # do not hold a database connection while waiting for the cluster
    seen = look(place.service, place.environment).model_dump()
    return ServiceResources(**seen, service=place.service, environment=place.environment,
                            application_id=str(place.application_id))  # fmt: skip
