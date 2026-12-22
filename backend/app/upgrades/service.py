"""Opens a pull request that moves a service to a newer template version."""

import logging
import re
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.applications.models import Application, Service
from app.audit.service import record
from app.core.config import get_settings
from app.core.db import get_engine
from app.creations import generate as generator
from app.creations.github import GitHub, GitHubError
from app.creations.models import Creation
from app.teams.models import Team
from app.templates.models import Template, TemplateVersion, version_order
from app.upgrades.models import Upgrade

log = logging.getLogger(__name__)
PREFIX = "platform/upgrade-"
ANSWERS = ".copier-answers.yml"


def current_version(content: bytes | None, versions: list[TemplateVersion]):
    """Match the version a repository claims to one the platform published."""
    found = re.search(
        rb"^_commit: ['\"]?([\w.-]{7,60}|v[\d.]{5,20})['\"]?\s*$", content or b"", re.MULTILINE
    )
    if not found:
        return None
    claimed = found[1].decode()
    for version in versions:
        if claimed == f"v{version.version}" or (
            re.fullmatch(r"[0-9a-f]{7,40}", claimed) and version.commit_sha.startswith(claimed)
        ):
            return version
    return None


def advance(upgrade_id: uuid.UUID, github=GitHub) -> None:
    with Session(get_engine(), expire_on_commit=False) as session:
        row = session.execute(
            select(Upgrade, Service, Team.slug, TemplateVersion, Creation.description)
            .join(Service, Service.id == Upgrade.service_id)
            .join(Creation, Creation.service_id == Service.id)
            .join(Application, Application.id == Service.application_id)
            .join(Team, Team.id == Application.owner_team_id)
            .join(TemplateVersion, TemplateVersion.id == Upgrade.to_version_id)
            .where(Upgrade.id == upgrade_id)
        ).first()
        if row is None or row[0].status != "running":
            return
        upgrade, service, team, target, description = row
        template = session.get(Template, target.template_id)
        versions = list(
            session.scalars(
                select(TemplateVersion).where(TemplateVersion.template_id == template.id)
            )
        )
    # Unique to this request, so a branch that exists can only be ours.
    branch = f"{PREFIX}{target.version}-{upgrade.id.hex[-8:]}"
    name = service.slug
    with github() as api:
        for pull in api.pulls(name, state="open"):
            if pull["head"]["ref"].startswith(PREFIX) and pull["head"]["ref"] != branch:
                raise GitHubError(f"Another upgrade is still open: {pull['html_url']}")
        # Work from the same commit again if the branch was made before a crash.
        base = api.branch_base(name, branch) or api.main_commit(name)
        current = current_version(api.read_file(name, ANSWERS, base), versions)
        if current is None:
            raise GitHubError(f"{ANSWERS} does not name a version that the platform published.")
        if version_order(current) >= version_order(target):
            raise GitHubError(f"The service already uses version {current.version}.")
        answers = {
            "template": template.slug, "service": name, "team": team, "tier": service.tier,
            "description": description,
        }  # fmt: skip
        changes, conflicts = generator.upgrade(
            api.archive(name, base), current.commit_sha, target.commit_sha, answers
        )
        title = f"Upgrade the {template.name} template to {target.version}"
        api.ensure_branch(name, branch, base, title, changes)
        url = api.pull_for(name, branch) or api.open_pull(
            name, branch, title, _body(current, target, conflicts), draft=bool(conflicts)
        )
    with Session(get_engine()) as session, session.begin():
        saved = session.get(Upgrade, upgrade_id, with_for_update=True)
        if saved.status == "running":
            saved.status, saved.pull_request_url, saved.conflicts = "opened", url, conflicts
            record(session, "system", "service.upgrade_opened", "service", service.id,
                   after={"url": url, "to": target.version, "conflicts": conflicts})  # fmt: skip


def _body(current, target, conflicts: list[str]) -> str:
    text = (
        f"Moves this service from template version {current.version} to {target.version}. "
        "Your own changes were kept wherever they did not touch the same lines.\n"
    )
    if conflicts:
        files = "\n".join(f"- `{path}`" for path in conflicts)
        text += (
            "\n**These files need a decision from you.** Look for the lines between "
            f"`<<<<<<<` and `>>>>>>>`, then mark this pull request as ready.\n\n{files}\n"
        )
    return text


def fail(upgrade_id: uuid.UUID, message: str) -> None:
    with Session(get_engine()) as session, session.begin():
        upgrade = session.get(Upgrade, upgrade_id, with_for_update=True)
        if upgrade and upgrade.status == "running":
            upgrade.status, upgrade.error = "failed", message[:500]
            record(session, "system", "service.upgrade_failed", "service", upgrade.service_id,
                   after={"error": upgrade.error})  # fmt: skip


def refresh(github=GitHub) -> None:
    """Record which version each service's main branch really uses."""
    if not get_settings().github_available:
        return
    with Session(get_engine(), expire_on_commit=False) as session:
        services = list(
            session.scalars(
                select(Service)
                .join(Creation, Creation.service_id == Service.id)
                .where(Creation.status == "succeeded")
            )
        )
        versions = {v.id: v for v in session.scalars(select(TemplateVersion))}
    with github() as api:
        for service in services:
            known = versions[service.template_version_id]
            same = [v for v in versions.values() if v.template_id == known.template_id]
            try:
                found = current_version(api.read_file(service.slug, ANSWERS), same)
            except GitHubError:
                log.warning("could not read a template version", exc_info=True)
                continue
            if found and found.id != known.id:
                with Session(get_engine()) as session, session.begin():
                    session.get(Service, service.id).template_version_id = found.id
                    record(session, "system", "service.template_changed", "service", service.id,
                           before={"version": known.version},
                           after={"version": found.version})  # fmt: skip
