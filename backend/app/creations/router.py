import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.applications.models import Application, Service
from app.audit.service import record
from app.auth.access import Principal, Require
from app.core.config import get_settings
from app.core.db import DbSession
from app.core.errors import Problem, not_found
from app.core.idempotency import IdempotencyKey, run_once
from app.core.permissions import Permission
from app.creations.models import Creation
from app.creations.service import BUILD_MINUTES
from app.teams.router import SLUG
from app.templates.models import Template, TemplateVersion
from app.workers.jobs import create_service, enqueue

router = APIRouter(tags=["creation"])
Reader = Annotated[Principal, Depends(Require(Permission.CATALOG_READ))]
Writer = Annotated[Principal, Depends(Require(Permission.CATALOG_WRITE))]


class CreationIn(BaseModel):
    slug: str = Field(min_length=2, max_length=40, pattern=SLUG)
    # One line: it becomes the repository description.
    description: str = Field("", max_length=300, pattern=r"^[^\x00-\x1f\x7f]*$")
    tier: Literal[1, 2, 3] = 3
    template_version_id: uuid.UUID


class CreationOut(BaseModel):
    id: str
    application_id: str
    service_slug: str
    template: str
    template_version: str
    status: str
    step: str
    error: str | None
    repository_url: str | None


class Availability(BaseModel):
    available: bool


def _available() -> bool:
    settings = get_settings()
    key = settings.github_app_private_key.get_secret_value()
    return bool(settings.github_owner and settings.github_app_id and key)


def _require_available() -> None:
    if not _available():
        raise Problem(503, "github_not_configured", "Repository creation is not set up yet.")


def _find(session, principal, permission, creation_id):
    query = (
        select(Creation, Service, Template.name, TemplateVersion.version)
        .join(Service, Service.id == Creation.service_id)
        .join(Application, Application.id == Service.application_id)
        .join(TemplateVersion, TemplateVersion.id == Creation.template_version_id)
        .join(Template, Template.id == TemplateVersion.template_id)
        .where(Creation.id == creation_id)
    )
    teams = principal.visible_teams(permission)
    if teams is not None:
        query = query.where(Application.owner_team_id.in_(teams))
    found = session.execute(query.with_for_update(of=Creation)).first()
    if not found:
        raise not_found("creation")
    return found


def _out(row) -> CreationOut:
    creation, service, template, version = row
    return CreationOut(
        id=str(creation.id), application_id=str(service.application_id),
        service_slug=service.slug, template=template, template_version=version,
        status=creation.status, step=creation.step, error=creation.error,
        repository_url=service.repository_url,
    )  # fmt: skip


@router.get("/creations/availability")
def availability(_: Reader) -> Availability:
    return Availability(available=_available())


@router.post("/applications/{application_id}/creations", status_code=202)
def start_creation(
    application_id: uuid.UUID, body: CreationIn, key: IdempotencyKey, session: DbSession,
    principal: Writer,
) -> CreationOut:  # fmt: skip
    _require_available()

    def start() -> CreationOut:
        app = session.get(Application, application_id)
        if not app or not principal.can(Permission.CATALOG_WRITE, app.owner_team_id):
            raise not_found("application")
        version = session.get(TemplateVersion, body.template_version_id)
        if not version:
            raise not_found("template")
        runtime = session.get(Template, version.template_id).runtime
        # The unique identifier reserves the name.
        row = {"id": uuid.uuid7(), "application_id": app.id, "slug": body.slug,
               "runtime": runtime, "tier": body.tier}  # fmt: skip
        service_id = session.scalar(
            insert(Service).values(row)
            .on_conflict_do_nothing(index_elements=[Service.slug]).returning(Service.id)
        )  # fmt: skip
        if not service_id:
            raise Problem(409, "slug_taken", "A service with this identifier already exists.")
        creation = Creation(
            service_id=service_id, template_version_id=version.id,
            requested_by=principal.user.id, description=body.description,
        )  # fmt: skip
        session.add(creation)
        session.flush()
        record(session, principal.user, "service.creation_started", "service", service_id,
               after=body.model_dump(mode="json"))  # fmt: skip
        enqueue(session, create_service, creation_id=str(creation.id))
        return _out(_find(session, principal, Permission.CATALOG_WRITE, creation.id))

    operation = f"service.create:{application_id}"
    return run_once(session, principal.user.id, key, operation, body, CreationOut, start)


@router.get("/creations/{creation_id}")
def get_creation(creation_id: uuid.UUID, session: DbSession, principal: Reader) -> CreationOut:
    return _out(_find(session, principal, Permission.CATALOG_READ, creation_id))


@router.post("/creations/{creation_id}/retry", status_code=202)
def retry_creation(creation_id: uuid.UUID, session: DbSession, principal: Writer) -> CreationOut:
    _require_available()
    row = _find(session, principal, Permission.CATALOG_WRITE, creation_id)
    creation = row[0]
    if creation.status != "failed":
        raise Problem(409, "not_failed", "Only a failed creation can be retried.")
    creation.status, creation.error = "running", None
    if creation.step == "build":
        creation.build_deadline = datetime.now(UTC) + timedelta(minutes=BUILD_MINUTES)
    record(session, principal.user, "service.creation_retried", "service", creation.service_id,
           after={"step": creation.step})  # fmt: skip
    enqueue(session, create_service, creation_id=str(creation.id))
    return _out(row)
