import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.applications.models import Application, Service
from app.auth.access import Principal
from app.core.errors import not_found
from app.core.permissions import Permission
from app.environments.models import Environment


@dataclass(frozen=True)
class Place:
    """One service in one environment, which this person may see."""

    service_id: uuid.UUID
    service: str
    application_id: uuid.UUID
    environment: str

    @property
    def namespace(self) -> str:
        return f"{self.service}-{self.environment}"


def locate(
    session: Session, principal: Principal, service_id: uuid.UUID, environment: str
) -> Place:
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
    return Place(service_id, found[0], found[1], known)
