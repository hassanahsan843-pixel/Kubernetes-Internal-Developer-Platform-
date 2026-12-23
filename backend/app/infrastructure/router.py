import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session, aliased

from app.applications.models import Application, Service
from app.auth.access import Principal, Require
from app.core.config import get_settings
from app.core.db import DbSession
from app.core.errors import Problem, not_found
from app.core.idempotency import IdempotencyKey, run_once
from app.core.pages import Limit
from app.core.permissions import Permission
from app.environments.models import Environment
from app.infrastructure.catalog import MAX_PER_SERVICE, MAX_STORAGE_GB, MODULES, shrinks
from app.infrastructure.models import ACTIVE, InfrastructureResource, TerraformRun
from app.infrastructure.service import move, settle
from app.users.models import User
from app.workers.jobs import enqueue_terraform

router = APIRouter(prefix="/infrastructure", tags=["infrastructure"])
P = Permission
Reader = Annotated[Principal, Depends(Require(P.CATALOG_READ))]
Writer = Annotated[Principal, Depends(Require(P.CATALOG_WRITE))]
Approver = Annotated[Principal, Depends(Require(P.INFRA_APPROVE))]
Resource, Run = InfrastructureResource, TerraformRun
GONE = ("deleted", "cancelled")


class Choice(BaseModel):
    name: str
    title: str
    description: str
    default: str | int
    options: list[str | int] | None
    minimum: int | None
    maximum: int | None


class ModuleOut(BaseModel):
    id: str
    name: str
    description: str
    fields: list[Choice]


class Modules(BaseModel):
    available: bool
    items: list[ModuleOut]


class Connection(BaseModel):
    host: str
    port: int
    database: str
    secret: dict[str, str]


class Change(BaseModel):
    resource: str
    action: str
    fields: list[str]


class ResourceOut(BaseModel):
    id: str
    service_id: str
    service: str
    environment: str
    module: str
    name: str
    inputs: dict
    status: str
    connection: Connection | None
    drift: list[Change] | None
    checked_at: datetime | None
    active_request_id: str | None
    actions: list[str]


class RequestOut(BaseModel):
    id: str
    resource_id: str
    service_id: str
    service: str
    environment: str
    module: str
    name: str
    action: str
    status: str
    inputs: dict
    old_inputs: dict | None
    plan: list[Change] | None
    destructive: bool
    message: str | None
    note: str
    comment: str
    requested_by: str
    decided_by: str | None
    created_at: datetime
    finished_at: datetime | None
    replaces_id: str | None
    actions: list[str]


class Requests(BaseModel):
    items: list[RequestOut]
    next_cursor: str | None


class NewRequest(BaseModel):
    action: Literal["create", "change", "repair", "delete"]
    # For something new
    service_id: uuid.UUID | None = None
    environment: str | None = None
    module: str | None = None
    name: str | None = Field(None, pattern=r"^[a-z][a-z0-9-]{1,28}[a-z0-9]$")
    # For something that exists
    resource_id: uuid.UUID | None = None
    inputs: dict = {}
    note: str = Field("", max_length=500)


class Decision(BaseModel):
    decision: Literal["approved", "rejected"]
    comment: str = Field("", max_length=500)
    confirm: str | None = Field(None, max_length=30)


Requester, Decider = aliased(User), aliased(User)


def _visible(principal: Principal, query, permission: Permission = P.CATALOG_READ):
    teams = principal.visible_teams(permission)
    return query if teams is None else query.where(Application.owner_team_id.in_(teams))


def _requests(principal: Principal):
    return _visible(principal, (
        select(Run, Resource, Service, Environment.slug, Requester.email, Decider.email,
               Application.owner_team_id)
        .join(Resource, Resource.id == Run.resource_id)
        .join(Service, Service.id == Resource.service_id)
        .join(Application, Application.id == Service.application_id)
        .join(Environment, Environment.id == Resource.environment_id)
        .join(Requester, Requester.id == Run.requested_by)
        .outerjoin(Decider, Decider.id == Run.decided_by)
    ))  # fmt: skip


def _request_out(principal: Principal, row) -> RequestOut:
    run, resource, service, environment, requester, decider, team = row
    actions, own = [], run.requested_by == principal.user.id
    if run.status == "awaiting_approval" and not own and principal.can(P.INFRA_APPROVE, team):
        actions.append("decide")
    if run.status in ("planning", "awaiting_approval") and principal.can(P.CATALOG_WRITE, team):
        actions.append("cancel")
    return RequestOut(
        id=str(run.id), resource_id=str(resource.id), service_id=str(service.id),
        service=service.slug, environment=environment, module=resource.module, name=resource.name,
        action=run.action, status=run.status, inputs=run.inputs,
        old_inputs=resource.inputs if run.action == "change" and run.status in ACTIVE else None,
        plan=run.plan_summary, destructive=run.destructive, message=run.message, note=run.note,
        comment=run.comment, requested_by=requester, decided_by=decider,
        created_at=run.created_at, finished_at=run.finished_at,
        replaces_id=str(run.replaces_id) if run.replaces_id else None, actions=actions,
    )  # fmt: skip


def _load(session: Session, principal: Principal, run_id: uuid.UUID) -> RequestOut:
    row = session.execute(_requests(principal).where(Run.id == run_id)).first()
    if not row:
        raise not_found("request")
    return _request_out(principal, row)


@router.get("/modules")
def list_modules(principal: Reader) -> Modules:
    items = []
    for name, module in MODULES.items():
        fields = []
        for field, info in module.inputs.model_json_schema()["properties"].items():
            fields.append(Choice(
                name=field, title=info["title"], description=info["description"],
                default=info["default"], options=info.get("enum"),
                minimum=info.get("minimum"), maximum=info.get("maximum")))  # fmt: skip
        items.append(ModuleOut(id=name, name=module.name, description=module.description,
                               fields=fields))  # fmt: skip
    return Modules(available=get_settings().terraform_enabled, items=items)


@router.get("/resources")
def list_resources(session: DbSession, principal: Reader,
                   service_id: uuid.UUID | None = None) -> list[ResourceOut]:  # fmt: skip
    active = (
        select(Run.id).where(Run.resource_id == Resource.id, Run.status.in_(ACTIVE))
        .scalar_subquery()
    )  # fmt: skip
    query = _visible(principal, (
        select(Resource, Service, Environment.slug, Application.owner_team_id, active)
        .join(Service, Service.id == Resource.service_id)
        .join(Application, Application.id == Service.application_id)
        .join(Environment, Environment.id == Resource.environment_id)
        .where(Resource.status.not_in(GONE)).order_by(Service.slug, Environment.rank, Resource.name)
    ))  # fmt: skip
    if service_id:
        query = query.where(Service.id == service_id)
    found = []
    for resource, service, environment, team, busy in session.execute(query):
        actions = []
        if principal.can(P.CATALOG_WRITE, team) and not busy:
            actions = {"ready": ["change", "delete"], "failed": ["repair", "delete"]}.get(
                resource.status, [])  # fmt: skip
            if resource.drift:
                actions = ["repair", *actions]
        found.append(ResourceOut(
            id=str(resource.id), service_id=str(service.id), service=service.slug,
            environment=environment, module=resource.module, name=resource.name,
            inputs=resource.inputs, status=resource.status, connection=resource.connection,
            drift=resource.drift, checked_at=resource.checked_at,
            active_request_id=str(busy) if busy else None, actions=actions,
        ))  # fmt: skip
    return found


@router.get("/requests")
def list_requests(session: DbSession, principal: Reader, limit: Limit = 25,
                  cursor: Annotated[uuid.UUID | None, Query()] = None,
                  waiting: bool = False) -> Requests:  # fmt: skip
    query = _requests(principal)
    if waiting:
        query = query.where(Run.status == "awaiting_approval")
    if cursor:
        query = query.where(Run.id < cursor)
    rows = session.execute(query.order_by(Run.id.desc()).limit(limit + 1)).all()
    items = [_request_out(principal, row) for row in rows[:limit]]
    return Requests(items=items, next_cursor=items[-1].id if len(rows) > limit else None)


@router.get("/requests/{request_id}")
def get_request(request_id: uuid.UUID, session: DbSession, principal: Reader) -> RequestOut:
    return _load(session, principal, request_id)


def _checked(module: str, inputs: dict) -> dict:
    if module not in MODULES:
        raise not_found("module")
    try:
        return MODULES[module].inputs.model_validate(inputs).model_dump()
    except ValidationError as error:
        first = error.errors()[0]
        field = ".".join(str(part) for part in first["loc"]) or "inputs"
        raise Problem(422, "invalid_inputs", f"{field}: {first['msg']}") from None


def _service(session: Session, principal: Principal, service_id: uuid.UUID | None) -> Service:
    query = (
        select(Service).join(Application, Application.id == Service.application_id)
        .where(Service.id == service_id)
        .with_for_update(of=Service)  # two requests cannot both take the last place in the quota
    )  # fmt: skip
    found = session.scalar(_visible(principal, query, P.CATALOG_WRITE))
    if not found:
        raise not_found("service")
    return found


def _within_quota(session: Session, service: Service, environment_id: uuid.UUID, inputs: dict,
                  ignore: uuid.UUID | None = None) -> None:  # fmt: skip
    """Counts what exists and what is on its way."""
    others = session.scalars(
        select(Resource).where(
            Resource.service_id == service.id,
            Resource.environment_id == environment_id,
            Resource.status.not_in(GONE),
            Resource.id != (ignore or uuid.UUID(int=0)),
        )
    ).all()
    if len(others) >= MAX_PER_SERVICE:
        raise Problem(
            409,
            "quota_exceeded",
            f"A service can have {MAX_PER_SERVICE} of these in one environment.",
        )
    disk = inputs.get("storage_gb", 0) * inputs.get("copies", 1)
    used = sum(r.inputs.get("storage_gb", 0) * r.inputs.get("copies", 1) for r in others)
    if disk + used > MAX_STORAGE_GB:
        raise Problem(
            409,
            "quota_exceeded",
            f"This needs {disk} GB. Of the {MAX_STORAGE_GB} GB that a service can have in "
            f"one environment, {max(MAX_STORAGE_GB - used, 0)} GB are free.",
        )


@router.post("/requests", status_code=202)
def create_request(body: NewRequest, key: IdempotencyKey, session: DbSession,
                   principal: Writer) -> RequestOut:  # fmt: skip
    if not get_settings().terraform_enabled:
        raise Problem(
            503, "infrastructure_unavailable", "Infrastructure requests are switched off."
        )

    def start() -> RequestOut:
        resource, inputs = (_new if body.action == "create" else _existing)(
            session, principal, body
        )
        run = Run(resource_id=resource.id, action=body.action, inputs=inputs, note=body.note,
                  status="new", requested_by=principal.user.id)  # fmt: skip
        run.id = uuid.uuid7()
        session.add(run)
        move(session, run, "planning", actor=principal.user)
        session.flush()
        enqueue_terraform(session, run.id)
        return _load(session, principal, run.id)

    return run_once(session, principal.user.id, key, "infrastructure", body, RequestOut, start)


def _new(session: Session, principal: Principal, body: NewRequest) -> tuple[Resource, dict]:
    if not (body.service_id and body.environment and body.module and body.name):
        raise Problem(422, "incomplete", "Choose a service, an environment, a type and a name.")
    service = _service(session, principal, body.service_id)
    environment = session.scalar(select(Environment).where(Environment.slug == body.environment))
    if not environment:
        raise not_found("environment")
    inputs = _checked(body.module, body.inputs)
    _within_quota(session, service, environment.id, inputs)
    session.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"infra:{body.name}"))))
    taken = session.scalar(select(Resource.id).where(
        Resource.environment_id == environment.id, Resource.name == body.name,
        Resource.status.not_in(GONE)))  # fmt: skip
    if taken:
        raise Problem(409, "name_taken", "This name is already used in that environment.")
    resource = Resource(service_id=service.id, environment_id=environment.id, module=body.module,
                        name=body.name, inputs=inputs)  # fmt: skip
    session.add(resource)
    session.flush()
    return resource, inputs


def _existing(session: Session, principal: Principal, body: NewRequest) -> tuple[Resource, dict]:
    resource = session.get(Resource, body.resource_id) if body.resource_id else None
    if resource is None or resource.status in GONE:
        raise not_found("resource")
    service = _service(session, principal, resource.service_id)
    session.refresh(resource, with_for_update=True)
    busy = select(Run.id).where(Run.resource_id == resource.id, Run.status.in_(ACTIVE))
    if session.scalar(busy):
        raise Problem(409, "busy", "Another request for this is not finished yet.")
    allowed = {"ready": ("change", "repair", "delete"), "failed": ("repair", "delete")}
    if body.action not in allowed.get(resource.status, ()):
        raise Problem(409, "not_possible", "That is not possible in its current state.")
    if body.action != "change":
        latest = session.scalar(
            select(Run.inputs).where(Run.resource_id == resource.id, Run.status == "failed",
                                     Run.decided_by.is_not(None)).order_by(Run.id.desc()).limit(1)
        )  # fmt: skip
        # After a failed change, repairing means finishing what was approved.
        unfinished = resource.status == "failed" and latest
        return resource, latest if unfinished else resource.inputs
    inputs = _checked(resource.module, body.inputs)
    if inputs == resource.inputs:
        raise Problem(409, "unchanged", "These are the current settings.")
    if shrinks(resource.inputs, inputs):
        raise Problem(422, "disk_cannot_shrink", "A disk can grow but never shrink.")
    _within_quota(session, service, resource.environment_id, inputs, ignore=resource.id)
    return resource, inputs


def _locked(session: Session, request_id: uuid.UUID) -> Run:
    return session.get(Run, request_id, with_for_update=True, populate_existing=True)


@router.post("/requests/{request_id}/decision")
def decide(request_id: uuid.UUID, body: Decision, session: DbSession,
           principal: Approver) -> RequestOut:  # fmt: skip
    seen = _load(session, principal, request_id)
    run = _locked(session, request_id)
    if run.requested_by == principal.user.id:
        raise Problem(403, "own_request", "You cannot decide on your own request.")
    if run.status != "awaiting_approval":
        raise Problem(409, "already_decided", "This no longer waits for a decision.")
    if body.decision == "approved" and run.destructive and body.confirm != seen.name:
        raise Problem(422, "confirmation_needed",
                      "This deletes or replaces something. Type its name to confirm.")  # fmt: skip
    decided = {"decided_by": principal.user.id, "decided_at": datetime.now(UTC),
               "comment": body.comment}  # fmt: skip
    move(session, run, body.decision, actor=principal.user, **decided)
    if body.decision == "approved":
        enqueue_terraform(session, run.id)
    else:
        settle(session, run)
    session.flush()
    return _load(session, principal, request_id)


@router.post("/requests/{request_id}/cancel")
def cancel(request_id: uuid.UUID, session: DbSession, principal: Writer) -> RequestOut:
    if "cancel" not in _load(session, principal, request_id).actions:
        raise Problem(409, "not_possible", "This can no longer be cancelled.")
    run = _locked(session, request_id)
    if run.status not in ("planning", "awaiting_approval"):
        raise Problem(409, "not_possible", "This can no longer be cancelled.")
    move(session, run, "cancelled", f"Cancelled by {principal.user.email}", principal.user)
    settle(session, run)
    session.flush()
    return _load(session, principal, request_id)
