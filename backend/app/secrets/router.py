import re
import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel, SecretStr, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.applications.models import Application, Service
from app.audit.service import record
from app.auth.access import Principal, Require
from app.core.config import get_settings
from app.core.db import DbSession
from app.core.errors import Problem, not_found
from app.core.permissions import Permission as P
from app.deployments.models import Deployment, ServiceEnvironment
from app.environments.cluster import Unreachable
from app.environments.models import Environment
from app.secrets import vault
from app.secrets.models import SecretReference
from app.users.models import User

router = APIRouter(prefix="/services/{service_id}/environments/{environment}/secrets",
                   tags=["secrets"])  # fmt: skip
Reader = Annotated[Principal, Depends(Require(P.CATALOG_READ))]
Name = Annotated[str, Path(pattern="^[A-Z][A-Z0-9_]{1,63}$")]
MOST = 30


class SecretOut(BaseModel):
    """What the platform knows about a secret. Its value is not part of it."""

    name: str
    version: int
    changed_by: str
    changed_at: datetime
    in_use: int | None  # the version in the release that works now


class Secrets(BaseModel):
    service: str
    can_change: bool
    items: list[SecretOut]


class NewValue(BaseModel):
    value: SecretStr

    @field_validator("value")
    @classmethod
    def sensible(cls, value: SecretStr) -> SecretStr:
        text = value.get_secret_value()
        if not 1 <= len(text.encode()) <= 16_384 or "\0" in text:
            raise ValueError("A secret holds 1 to 16384 bytes of text.")
        return value


def _place(session: Session, principal: Principal, service_id: uuid.UUID, environment: str,
           change: bool = False):  # fmt: skip
    query = (
        select(ServiceEnvironment, Service.slug, Application.owner_team_id,
               Environment.requires_approval)
        .join(Service, Service.id == ServiceEnvironment.service_id)
        .join(Application, Application.id == Service.application_id)
        .join(Environment, Environment.id == ServiceEnvironment.environment_id)
        .where(Service.id == service_id, Environment.slug == environment)
    )  # fmt: skip
    found = session.execute(query).first()
    if not found or not principal.can(P.CATALOG_READ, found[2]):
        raise not_found("deployed service")
    place, name, team, production = found
    needed = P.DEPLOY_PROD_REQUEST if production else P.DEPLOY_NONPROD
    allowed = principal.can(needed, team)
    if change and not allowed:
        raise Problem(403, "forbidden", "Your role cannot change secrets here.")
    return place, name, allowed


def _all(session: Session, place: ServiceEnvironment, name: str, can_change: bool) -> Secrets:
    good = session.get(Deployment, place.known_good_id) if place.known_good_id else None
    used = good.release["values"].get("secrets", {}) if good else {}
    rows = session.execute(
        select(SecretReference, User.email).join(User, User.id == SecretReference.changed_by)
        .where(SecretReference.service_environment_id == place.id,
               SecretReference.removed_at.is_(None))
        .order_by(SecretReference.name)
    )  # fmt: skip
    items = [SecretOut(name=item.name, version=item.version, changed_by=email,
                       changed_at=item.changed_at, in_use=used.get(item.name))
             for item, email in rows]  # fmt: skip
    return Secrets(service=name, can_change=can_change, items=items)


@router.get("")
def list_secrets(service_id: uuid.UUID, environment: str, session: DbSession,
                 principal: Reader) -> Secrets:  # fmt: skip
    return _all(session, *_place(session, principal, service_id, environment))


@router.put("/{name}")
def set_secret(service_id: uuid.UUID, environment: str, name: Name, body: NewValue,
               session: DbSession, principal: Reader) -> Secrets:  # fmt: skip
    """Store a new value. A running service keeps the old one until its next release."""
    found = _place(session, principal, service_id, environment, change=True)
    place = found[0]
    if not get_settings().cluster_url:
        raise Problem(503, "vault_unavailable", "The platform is not connected to Vault.")
    if re.match(r"(OTEL_|KUBERNETES_|PATH$|PYTHON|LD_)", name):
        raise Problem(422, "name_reserved", "This name would change how the service itself runs.")
    session.scalar(  # one change at a time, so the newest version always wins
        select(ServiceEnvironment.id).where(ServiceEnvironment.id == place.id).with_for_update()
    )
    items = {item.name: item for item in session.scalars(
        select(SecretReference).where(SecretReference.service_environment_id == place.id,
                                      SecretReference.removed_at.is_(None)))}  # fmt: skip
    if name not in items and len(items) >= MOST:
        raise Problem(409, "too_many_secrets", f"A service holds at most {MOST} secrets.")
    try:
        version = vault.store(place.namespace, name, body.value.get_secret_value())
    except vault.Sealed:
        raise Problem(503, "vault_sealed", "Vault is locked after a restart. Services keep "
                      "running. A platform engineer must unlock it.") from None  # fmt: skip
    except Unreachable, KeyError, TypeError:
        raise Problem(503, "vault_unavailable", "Vault does not answer. Nothing was "
                      "changed.") from None  # fmt: skip
    item, now = items.get(name), datetime.now(UTC)
    before = {"version": item.version} if item else None
    if not item:
        item = SecretReference(id=uuid.uuid7(), service_environment_id=place.id, name=name)
        session.add(item)
    item.version, item.changed_by, item.changed_at = version, principal.user.id, now
    record(session, principal.user, "secret.changed", "environment", place.namespace,
           before=before, after={"name": name, "version": version})  # fmt: skip
    session.flush()
    return _all(session, *found)


@router.delete("/{name}")
def remove_secret(service_id: uuid.UUID, environment: str, name: Name, session: DbSession,
                  principal: Reader) -> Secrets:  # fmt: skip
    """The next release does without it. Vault keeps it, because a rollback may need it."""
    found = _place(session, principal, service_id, environment, change=True)
    place = found[0]
    item = session.scalar(
        select(SecretReference).where(
            SecretReference.service_environment_id == place.id, SecretReference.name == name,
            SecretReference.removed_at.is_(None)).with_for_update()
    )  # fmt: skip
    if not item:
        raise not_found("secret")
    item.removed_at = datetime.now(UTC)
    record(session, principal.user, "secret.removed", "environment", place.namespace,
           before={"name": name, "version": item.version})  # fmt: skip
    session.flush()
    return _all(session, *found)
