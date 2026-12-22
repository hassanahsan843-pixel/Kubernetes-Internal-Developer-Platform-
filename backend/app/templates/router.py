import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.audit.service import record
from app.auth.access import Principal, Require
from app.core.db import DbSession
from app.core.errors import Problem, not_found
from app.core.idempotency import IdempotencyKey, run_once
from app.core.permissions import Permission
from app.creations.models import Creation
from app.templates.models import Template, TemplateVersion

router = APIRouter(prefix="/templates", tags=["templates"])
Reader = Annotated[Principal, Depends(Require(Permission.CATALOG_READ))]
Manager = Annotated[Principal, Depends(Require(Permission.TEMPLATE_MANAGE))]


class VersionIn(BaseModel):
    version: str = Field(max_length=20, pattern=r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
    # Pinned to a commit, so moving the tag later cannot change what services get.
    commit_sha: str = Field(pattern=r"^[0-9a-f]{40}$")


class VersionOut(VersionIn):
    id: str
    services: int = 0


class TemplateOut(BaseModel):
    id: str
    slug: str
    name: str
    description: str
    runtime: str
    versions: list[VersionOut]  # newest first


def _order(version: TemplateVersion) -> tuple[int, ...]:
    return tuple(map(int, version.version.split(".")))


def _version_out(version: TemplateVersion, services: int = 0) -> VersionOut:
    return VersionOut(
        id=str(version.id), version=version.version, commit_sha=version.commit_sha,
        services=services,
    )  # fmt: skip


@router.get("")
def list_templates(session: DbSession, _: Reader) -> list[TemplateOut]:
    counted = select(Creation.template_version_id, func.count()).group_by(
        Creation.template_version_id
    )
    used = dict(session.execute(counted).all())
    versions = sorted(session.scalars(select(TemplateVersion)), key=_order, reverse=True)
    return [
        TemplateOut(
            id=str(t.id), slug=t.slug, name=t.name, description=t.description, runtime=t.runtime,
            versions=[
                _version_out(v, used.get(v.id, 0)) for v in versions if v.template_id == t.id
            ],
        )
        for t in session.scalars(select(Template).order_by(Template.name))
    ]  # fmt: skip


@router.post("/{template_id}/versions", status_code=201)
def publish_version(
    template_id: uuid.UUID, body: VersionIn, key: IdempotencyKey, session: DbSession,
    actor: Manager,
) -> VersionOut:  # fmt: skip
    def publish() -> VersionOut:
        if not session.get(Template, template_id):
            raise not_found("template")
        row = {"id": uuid.uuid7(), "template_id": template_id, **body.model_dump()}
        added = session.scalar(
            insert(TemplateVersion).values(row).on_conflict_do_nothing()
            .returning(TemplateVersion.id)
        )  # fmt: skip
        if not added:
            raise Problem(409, "version_exists", "This version is already published.")
        record(session, actor.user, "template.published", "template", template_id,
               after=body.model_dump())  # fmt: skip
        return _version_out(session.get(TemplateVersion, added))

    operation = f"template.publish:{template_id}"
    return run_once(session, actor.user.id, key, operation, body, VersionOut, publish)
