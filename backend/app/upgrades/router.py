import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select

from app.applications.models import Application, Service
from app.audit.service import record
from app.auth.access import Principal, Require
from app.core.db import DbSession
from app.core.errors import Problem, not_found
from app.core.idempotency import IdempotencyKey, run_once
from app.core.permissions import Permission
from app.creations.models import Creation
from app.creations.router import require_available
from app.templates.models import TemplateVersion, version_order
from app.upgrades.details import UpgradeOut, upgrade_out
from app.upgrades.models import Upgrade
from app.workers.jobs import enqueue, upgrade_service

router = APIRouter(tags=["creation"])
Writer = Annotated[Principal, Depends(Require(Permission.CATALOG_WRITE))]


class UpgradeIn(BaseModel):
    template_version_id: uuid.UUID


@router.post("/services/{service_id}/template-upgrade", status_code=202)
def start_upgrade(
    service_id: uuid.UUID, body: UpgradeIn, key: IdempotencyKey, session: DbSession,
    principal: Writer,
) -> UpgradeOut:  # fmt: skip
    require_available()

    def start() -> UpgradeOut:
        # Locked, so two people cannot start an upgrade of one service together.
        row = session.execute(
            select(Service, Application.owner_team_id, Creation.status)
            .join(Application, Application.id == Service.application_id)
            .outerjoin(Creation, Creation.service_id == Service.id)
            .where(Service.id == service_id)
            .with_for_update(of=Service)
        ).first()
        if not row or not principal.can(Permission.CATALOG_WRITE, row[1]):
            raise not_found("service")
        service, _, created = row
        if created != "succeeded":
            raise Problem(409, "not_from_template", "Only a service created here can be upgraded.")
        current = session.get(TemplateVersion, service.template_version_id)
        target = session.get(TemplateVersion, body.template_version_id)
        if not target or target.template_id != current.template_id:
            raise not_found("template")
        if version_order(target) <= version_order(current):
            raise Problem(409, "not_newer", f"The service already uses {current.version}.")
        running = select(Upgrade.id).where(
            Upgrade.service_id == service_id, Upgrade.status == "running"
        )
        if session.scalar(running):
            raise Problem(409, "upgrade_running", "An upgrade of this service is in progress.")
        upgrade = Upgrade(
            service_id=service_id, to_version_id=target.id, requested_by=principal.user.id
        )
        session.add(upgrade)
        session.flush()
        record(session, principal.user, "service.upgrade_started", "service", service_id,
               after={"from": current.version, "to": target.version})  # fmt: skip
        enqueue(session, upgrade_service, upgrade_id=str(upgrade.id))
        return upgrade_out(upgrade, target.version)

    operation = f"service.upgrade:{service_id}"
    return run_once(session, principal.user.id, key, operation, body, UpgradeOut, start)
