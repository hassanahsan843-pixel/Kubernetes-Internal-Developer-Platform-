"""What the catalog shows about a service's template."""

import uuid

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on

from app.applications.models import Service
from app.templates.models import Template, TemplateVersion, version_order
from app.upgrades.models import Upgrade


class TemplateUse(BaseModel):
    name: str
    version: str
    newest_version: str
    newest_version_id: str


class UpgradeOut(BaseModel):
    id: str
    to_version: str
    status: str
    error: str | None
    pull_request_url: str | None
    conflicts: list[str]


def upgrade_out(upgrade: Upgrade, version: str) -> UpgradeOut:
    return UpgradeOut(
        id=str(upgrade.id), to_version=version, status=upgrade.status, error=upgrade.error,
        pull_request_url=upgrade.pull_request_url, conflicts=upgrade.conflicts,
    )  # fmt: skip


def add_template_details(session, services: list) -> None:
    """Fill in `template` and `upgrade` with a fixed number of queries."""
    ids = [uuid.UUID(service.id) for service in services]
    used = {
        str(service_id): (template, version)
        for service_id, template, version in session.execute(
            select(Service.id, Template, TemplateVersion)
            .join(TemplateVersion, TemplateVersion.id == Service.template_version_id)
            .join(Template, Template.id == TemplateVersion.template_id)
            .where(Service.id.in_(ids))
        )
    }
    if not used:
        return
    newest = {}
    for version in sorted(session.scalars(select(TemplateVersion)), key=version_order):
        newest[version.template_id] = version
    latest = {
        str(upgrade.service_id): (upgrade, version)
        for upgrade, version in session.execute(
            select(Upgrade, TemplateVersion.version)
            .join(TemplateVersion, TemplateVersion.id == Upgrade.to_version_id)
            .where(Upgrade.service_id.in_(ids))
            .ext(distinct_on(Upgrade.service_id))
            .order_by(Upgrade.service_id, Upgrade.id.desc())
        )
    }
    for service in services:
        if service.id in used:
            template, version = used[service.id]
            top = newest[template.id]
            service.template = TemplateUse(
                name=template.name, version=version.version, newest_version=top.version,
                newest_version_id=str(top.id),
            )  # fmt: skip
        if service.id in latest:
            service.upgrade = upgrade_out(*latest[service.id])
