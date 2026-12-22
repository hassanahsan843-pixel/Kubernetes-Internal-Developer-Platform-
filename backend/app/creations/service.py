"""Creates a service: generate, repository, push, protect, first build.

The current step is saved after each one completes. Every step can run again
safely, so a crash or a retry continues from where it stopped.
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.applications.models import Application, Service
from app.audit.service import record
from app.core.db import get_engine
from app.creations import generate as generator
from app.creations.github import GitHub, GitHubError
from app.creations.models import Creation
from app.teams.models import Team
from app.templates.models import Template, TemplateVersion

log = logging.getLogger(__name__)
BUILD_MINUTES = 30
NEXT = {"generate": "repository", "repository": "push", "push": "protect", "protect": "build"}


def _load(session: Session, creation_id: uuid.UUID):
    return session.execute(
        select(Creation, Service, Team.slug, Template.slug, TemplateVersion.commit_sha)
        .join(Service, Service.id == Creation.service_id)
        .join(Application, Application.id == Service.application_id)
        .join(Team, Team.id == Application.owner_team_id)
        .join(TemplateVersion, TemplateVersion.id == Creation.template_version_id)
        .join(Template, Template.id == TemplateVersion.template_id)
        .where(Creation.id == creation_id)
    ).first()


def advance(creation_id: uuid.UUID, github=GitHub) -> bool:
    """Run every remaining step. Returns False while the first build is still running."""
    while True:
        # Read, then close the transaction: no lock is held while GitHub answers.
        with Session(get_engine(), expire_on_commit=False) as session:
            row = _load(session, creation_id)
        if row is None or row[0].status != "running":
            return True
        creation, service, team, template, template_commit = row
        marker = f"Platform-Creation: {creation.id}"
        changes: dict = {}
        if creation.step in {"generate", "push"}:
            answers = {
                "template": template, "service": service.slug, "team": team, "tier": service.tier,
                "description": creation.description,
            }  # fmt: skip
            # Rendered before the repository exists, so a broken template leaves nothing behind.
            files = generator.generate(template_commit, answers)
        if creation.step != "generate":
            with github() as api:
                if creation.step == "repository":
                    changes["url"] = api.ensure_repository(service.slug, marker)
                elif creation.step == "push":
                    changes["commit_sha"] = api.ensure_files(service.slug, marker, files)
                    api.describe(service.slug, creation.description)
                    deadline = datetime.now(UTC) + timedelta(minutes=BUILD_MINUTES)
                    changes["build_deadline"] = deadline
                elif creation.step == "protect":
                    api.ensure_protected(service.slug)
                elif creation.step == "build":
                    result = api.build_result(service.slug, creation.commit_sha)
                    if result is None and datetime.now(UTC) < creation.build_deadline:
                        return False
                    if result != "success":
                        reason = result or f"no result within {BUILD_MINUTES} minutes"
                        raise GitHubError(f"The first pipeline did not pass: {reason}.")
        _save(creation_id, creation.step, changes)


def _save(creation_id: uuid.UUID, finished: str, changes: dict) -> None:
    with Session(get_engine()) as session, session.begin():
        creation = session.get(Creation, creation_id, with_for_update=True)
        if creation.step != finished or creation.status != "running":
            return
        service = session.get(Service, creation.service_id)
        if url := changes.pop("url", None):
            service.repository_url = url
            record(session, "system", "repository.created", "service", service.id,
                   after={"url": url})  # fmt: skip
        for name, value in changes.items():
            setattr(creation, name, value)
        creation.step = NEXT.get(finished, "done")
        if creation.step == "done":
            creation.status = "succeeded"
            record(session, "system", "service.created", "service", service.id)


def fail(creation_id: uuid.UUID, message: str) -> None:
    with Session(get_engine()) as session, session.begin():
        creation = session.get(Creation, creation_id, with_for_update=True)
        if creation and creation.status == "running":
            creation.status, creation.error = "failed", message[:500]
            record(session, "system", "service.creation_failed", "service", creation.service_id,
                   after={"step": creation.step, "error": creation.error})  # fmt: skip
