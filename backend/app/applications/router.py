import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert

from app.applications.models import Application, Service
from app.audit.service import record
from app.auth.access import Principal, Require
from app.core.db import DbSession
from app.core.errors import Problem, not_found
from app.core.idempotency import IdempotencyKey, run_once
from app.core.pages import Cursor, Limit, Page, page
from app.core.permissions import Permission
from app.creations.models import Creation
from app.teams.router import SLUG
from app.upgrades.details import TemplateUse, UpgradeOut, add_template_details
from app.workers.jobs import activate_application, enqueue

router = APIRouter(tags=["catalog"])
Reader = Annotated[Principal, Depends(Require(Permission.CATALOG_READ))]
Writer = Annotated[Principal, Depends(Require(Permission.CATALOG_WRITE))]


class ApplicationIn(BaseModel):
    slug: str = Field(min_length=2, max_length=40, pattern=SLUG)
    name: str = Field(min_length=1, max_length=100)
    description: str = Field("", max_length=1000)
    owner_team_id: uuid.UUID


class ApplicationPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    description: str | None = Field(None, max_length=1000)


class ApplicationOut(BaseModel):
    id: str
    slug: str
    name: str
    description: str
    owner_team_id: str
    status: str
    version: int


class Dashboard(BaseModel):
    applications: dict[str, int]


class ServiceIn(BaseModel):
    slug: str = Field(min_length=2, max_length=40, pattern=SLUG)
    runtime: Literal["python", "nodejs", "java", "static"]
    tier: Literal[1, 2, 3] = 3


class ServiceOut(ServiceIn):
    id: str
    application_id: str
    repository_url: str | None = None
    creation_id: str | None = None
    template: TemplateUse | None = None
    upgrade: UpgradeOut | None = None


class ApplicationDetail(ApplicationOut):
    services: list[ServiceOut]


def _out(app: Application) -> ApplicationOut:
    return ApplicationOut(
        id=str(app.id), slug=app.slug, name=app.name, description=app.description,
        owner_team_id=str(app.owner_team_id), status=app.status, version=app.version,
    )  # fmt: skip


def _service_out(service: Service, creation_id: uuid.UUID | None = None) -> ServiceOut:
    return ServiceOut(
        id=str(service.id), application_id=str(service.application_id), slug=service.slug,
        runtime=service.runtime, tier=service.tier, repository_url=service.repository_url,
        creation_id=str(creation_id) if creation_id else None,
    )  # fmt: skip


def _visible(principal: Principal, permission: Permission):
    """Every query starts here, so another team's rows are never even fetched."""
    query = select(Application)
    teams = principal.visible_teams(permission)
    return query if teams is None else query.where(Application.owner_team_id.in_(teams))


def _load(session, principal, permission, application_id, *, lock=False) -> Application:
    query = _visible(principal, permission).where(Application.id == application_id)
    found = session.scalar(query.with_for_update() if lock else query)
    if not found:
        raise not_found("application")
    return found


@router.get("/applications")
def list_applications(
    session: DbSession, principal: Reader, limit: Limit = 50, cursor: Cursor = None,
    q: Annotated[str, Query(max_length=100)] = "",
) -> Page[ApplicationOut]:  # fmt: skip
    query = _visible(principal, Permission.CATALOG_READ)
    if q:
        matches = [c.icontains(q, autoescape=True) for c in (Application.slug, Application.name)]
        query = query.where(or_(*matches))
    if cursor:
        query = query.where(Application.id < cursor)
    rows = session.scalars(query.order_by(Application.id.desc()).limit(limit + 1))
    return page(list(rows), limit, _out)


@router.get("/dashboard")
def dashboard(session: DbSession, principal: Reader) -> Dashboard:
    """Only what the platform really knows. Later generations add the other measures."""
    visible = _visible(principal, Permission.CATALOG_READ).subquery()
    counts = session.execute(select(visible.c.status, func.count()).group_by(visible.c.status))
    return Dashboard(applications={status: count for status, count in counts})


@router.post("/applications", status_code=202)
def register_application(
    body: ApplicationIn, key: IdempotencyKey, session: DbSession, principal: Writer
) -> ApplicationOut:
    def create() -> ApplicationOut:
        if not principal.can(Permission.CATALOG_WRITE, body.owner_team_id):
            raise not_found("team")
        row = {"id": uuid.uuid7(), "status": "registering", "version": 1, **body.model_dump()}
        added = session.scalar(
            insert(Application).values(row)
            .on_conflict_do_nothing(index_elements=[Application.slug]).returning(Application.id)
        )  # fmt: skip
        if not added:
            raise Problem(409, "slug_taken", "An application with this slug already exists.")
        record(session, principal.user, "application.registered", "application", added,
               after=body.model_dump(mode="json"))  # fmt: skip
        # Same transaction: the job exists only if the application does.
        enqueue(session, activate_application, application_id=str(added))
        return _out(session.get(Application, added))

    return run_once(
        session, principal.user.id, key, "application.register", body, ApplicationOut, create
    )


@router.get("/applications/{application_id}")
def get_application(
    application_id: uuid.UUID, session: DbSession, principal: Reader, response: Response
) -> ApplicationDetail:
    app = _load(session, principal, Permission.CATALOG_READ, application_id)
    services = session.execute(
        select(Service, Creation.id)
        .outerjoin(Creation, Creation.service_id == Service.id)
        .where(Service.application_id == app.id)
        .order_by(Service.slug)
    )
    found = [_service_out(*row) for row in services]
    add_template_details(session, found)
    response.headers["ETag"] = f'"{app.version}"'
    return ApplicationDetail(**_out(app).model_dump(), services=found)


@router.patch("/applications/{application_id}")
def update_application(
    application_id: uuid.UUID, body: ApplicationPatch, session: DbSession, principal: Writer,
    response: Response, if_match: Annotated[str, Header()],
) -> ApplicationOut:  # fmt: skip
    app = _load(session, principal, Permission.CATALOG_WRITE, application_id, lock=True)
    if if_match != f'"{app.version}"':
        raise Problem(412, "version_changed", "Someone else changed this. Reload and try again.")
    changes = body.model_dump(exclude_none=True)
    before = {name: getattr(app, name) for name in changes}
    if changes != before:
        for name, value in changes.items():
            setattr(app, name, value)
        session.flush()
        record(session, principal.user, "application.updated", "application", app.id,
               before=before, after=changes)  # fmt: skip
    response.headers["ETag"] = f'"{app.version}"'
    return _out(app)


@router.post("/applications/{application_id}/services", status_code=201)
def add_service(
    application_id: uuid.UUID, body: ServiceIn, key: IdempotencyKey, session: DbSession,
    principal: Writer,
) -> ServiceOut:  # fmt: skip
    def create() -> ServiceOut:
        app = _load(session, principal, Permission.CATALOG_WRITE, application_id)
        row = {"id": uuid.uuid7(), "application_id": app.id, **body.model_dump()}
        added = session.scalar(
            insert(Service).values(row)
            .on_conflict_do_nothing(index_elements=[Service.slug]).returning(Service.id)
        )  # fmt: skip
        if not added:
            raise Problem(409, "slug_taken", "A service with this slug already exists.")
        record(session, principal.user, "service.registered", "service", added,
               after=body.model_dump())  # fmt: skip
        return _service_out(session.get(Service, added))

    operation = f"service.register:{application_id}"
    return run_once(session, principal.user.id, key, operation, body, ServiceOut, create)
