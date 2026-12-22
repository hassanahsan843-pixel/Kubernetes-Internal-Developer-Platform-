"""Keeps pipeline runs and artifacts in step with GitHub.

Polling is what makes this correct. A webhook only makes it sooner, so a missed
one costs time and never information.
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.applications.models import Service
from app.audit.service import record
from app.core.config import get_settings
from app.core.db import get_engine
from app.creations.github import GitHub, GitHubError
from app.creations.models import Creation
from app.pipelines import evidence
from app.pipelines.models import Artifact, PipelineRun
from app.templates.models import TemplateVersion

log = logging.getLogger(__name__)
PAGES = 10
RETRY_AFTER = timedelta(minutes=2)


def _due():
    """Unverified artifacts, except those whose last check failed moments ago."""
    return Artifact.status == "pending", or_(
        Artifact.reason.is_(None), Artifact.updated_at < func.now() - RETRY_AFTER
    )


def tracked(active_only: bool = False):
    """Services with a repository of ours, optionally only those with work in progress."""
    query = (
        select(Service)
        .join(Creation, Creation.service_id == Service.id)
        .where(Service.repository_url.is_not(None))
    )
    if active_only:
        busy = select(PipelineRun.service_id).where(PipelineRun.status != "completed")
        waiting = select(Artifact.service_id).where(*_due())
        query = query.where(Service.id.in_(busy.union(waiting)) | (Creation.status == "running"))
    return query


def sync(service_id: uuid.UUID, github=GitHub) -> list[uuid.UUID]:
    """Record every run GitHub has. Returns artifacts that still need verification."""
    with Session(get_engine(), expire_on_commit=False) as session:
        service = session.scalar(tracked().where(Service.id == service_id))
        if service is None:
            return []
        rows = session.execute(
            select(PipelineRun.github_run_id, PipelineRun.attempt, PipelineRun.status)
            .where(PipelineRun.service_id == service_id)
        )  # fmt: skip
        known = {(run, attempt): status for run, attempt, status in rows}
    seen = {run for run, _ in known}
    found: dict[tuple[int, int], dict] = {}
    with github() as api:
        for page in range(1, PAGES + 1):
            batch = api.runs(service.slug, page)
            for run in batch:
                found[run["id"], run["run_attempt"]] = run
            # Everything older than a run we know was saved together with it.
            if len(batch) < 100 or any(run["id"] in seen for run in batch):
                break
        # A re-run hides the attempt before it, which may never have been seen to finish.
        for run, attempt in known:
            if known[run, attempt] != "completed" and (run, attempt) not in found:
                found[run, attempt] = api.run_attempt(service.slug, run, attempt)
        changed = [r for number, r in found.items() if known.get(number) != "completed"]
        jobs = {id(r): api.run_jobs(service.slug, r["id"], r["run_attempt"]) for r in changed}
    # One transaction, oldest first, so an interruption never leaves a hidden gap.
    with Session(get_engine()) as session, session.begin():
        for run in sorted(changed, key=lambda r: (r["id"], r["run_attempt"])):
            _save(session, service, run, jobs[id(run)])
        session.flush()
        waiting = select(Artifact.id).where(Artifact.service_id == service_id, *_due())
        return list(session.scalars(waiting))


def _time(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _save(session: Session, service: Service, run: dict, jobs: list[dict]) -> None:
    done = run["status"] == "completed"
    row = {
        "service_id": service.id, "github_run_id": run["id"], "attempt": run["run_attempt"],
        "event": run["event"], "branch": (run["head_branch"] or "")[:255],
        "commit_sha": run["head_sha"], "title": (run["display_title"] or "")[:200],
        "url": run["html_url"], "status": run["status"], "conclusion": run["conclusion"],
        "started_at": _time(run["run_started_at"]),
        "finished_at": _time(run["updated_at"]) if done else None,
        "jobs": [_job(job) for job in jobs],
    }  # fmt: skip
    changes = {k: row[k] for k in ("status", "conclusion", "finished_at", "jobs", "started_at")}
    saved = session.scalar(
        insert(PipelineRun)
        .values(id=uuid.uuid7(), **row)
        .on_conflict_do_update(
            index_elements=["github_run_id", "attempt"],
            set_=changes | {"updated_at": datetime.now(UTC)},
            where=PipelineRun.status != "completed",  # an older answer never reopens a run
        )
        .returning(PipelineRun.id)
    )
    # Only these runs publish an image.
    if not saved or not done or run["conclusion"] != "success":
        return
    if run["event"] != "push" or run["head_branch"] != "main":
        return
    artifact = {"id": uuid.uuid7(), "service_id": service.id, "run_id": saved,
                "commit_sha": run["head_sha"], "status": "pending"}  # fmt: skip
    session.execute(
        insert(Artifact)
        .values(artifact)
        .on_conflict_do_update(
            index_elements=["service_id", "commit_sha"],
            set_={"run_id": saved, "status": "pending", "reason": None},
            where=Artifact.status == "rejected",  # the re-run may have repaired it
        )
    )


def _job(job: dict) -> dict:
    return {
        "id": job["id"], "name": job["name"], "status": job["status"],
        "conclusion": job["conclusion"], "started_at": job["started_at"],
        "finished_at": job["completed_at"],
        "failed_step": next((s["name"] for s in job.get("steps") or []
                             if s["conclusion"] == "failure"), None),
    }  # fmt: skip


def signers(session: Session, current: uuid.UUID | None) -> tuple[str, ...]:
    """The shared pipeline at each published commit, the service's own version first."""
    source = get_settings().template_source.removesuffix(".git")
    versions = session.scalars(select(TemplateVersion).order_by(TemplateVersion.id.desc()))
    commits = [v.commit_sha for v in sorted(versions, key=lambda v: v.id != current)]
    pipeline = f"{source}/.github/workflows/service-ci.yml"
    return tuple(f"{pipeline}@{commit}" for commit in dict.fromkeys(commits))


def verify(artifact_id: uuid.UUID, github=GitHub) -> None:
    """Check one artifact. Raises Unavailable when the check could not run."""
    settings = get_settings()
    with Session(get_engine(), expire_on_commit=False) as session:
        row = session.execute(
            select(Artifact, Service.slug, Service.template_version_id)
            .join(Service, Service.id == Artifact.service_id)
            .where(Artifact.id == artifact_id, Artifact.status == "pending")
        ).first()
        if row is None:
            return
        artifact, slug, version = row
        allowed = signers(session, version)
    name = f"{settings.github_owner.lower()}/idp-{slug}"
    image, digest, proof, reason = f"ghcr.io/{name}", None, None, None
    expected = evidence.Expected(allowed, f"{settings.github_owner}/{slug}", artifact.commit_sha)
    with github() as api:
        token = api.token
    try:
        digest = evidence.find_digest(name, f"sha-{artifact.commit_sha}", token)
        proof = evidence.check(f"{image}@{digest}", expected, token)
    except evidence.Rejected as error:
        reason = str(error)
    except evidence.Unavailable as error:
        _note(artifact_id, str(error))
        raise
    with Session(get_engine()) as session, session.begin():
        saved = session.get(Artifact, artifact_id, with_for_update=True)
        if saved.status != "pending":
            return
        saved.image, saved.digest, saved.reason = image, digest, reason
        saved.status = "verified" if proof else "rejected"
        if proof:
            saved.signer, saved.components = proof.signer, proof.components
            saved.vulnerabilities, saved.scanned_at = proof.vulnerabilities, proof.scanned_at
            saved.verified_at = datetime.now(UTC)
        record(session, "system", f"artifact.{saved.status}", "artifact", saved.id,
               after={"service": slug, "commit": saved.commit_sha, "digest": digest,
                      "reason": reason})  # fmt: skip


def _note(artifact_id: uuid.UUID, reason: str) -> None:
    """Say why an artifact is still waiting."""
    with Session(get_engine()) as session, session.begin():
        saved = session.get(Artifact, artifact_id, with_for_update=True)
        if saved.status == "pending":
            saved.reason, saved.updated_at = reason, datetime.now(UTC)


def rerun(run_id: uuid.UUID, github=GitHub) -> None:
    """Start the next attempt, unless an interrupted try already did."""
    with Session(get_engine(), expire_on_commit=False) as session:
        run = session.get(PipelineRun, run_id)
        slug = session.scalar(select(Service.slug).where(Service.id == run.service_id))
    with github() as api:
        now = api.run(slug, run.github_run_id)
        if now["run_attempt"] == run.attempt and now["status"] == "completed":
            api.rerun(slug, run.github_run_id, only_failed=run.conclusion != "success")


__all__ = ["GitHubError", "rerun", "sync", "tracked", "verify"]
