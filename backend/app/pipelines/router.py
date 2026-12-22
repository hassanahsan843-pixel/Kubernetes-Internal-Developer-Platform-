import re
import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import select, tuple_

from app.applications.models import Application, Service
from app.audit.service import record
from app.auth.access import Principal, Require
from app.core.db import DbSession
from app.core.errors import Problem, not_found
from app.core.idempotency import IdempotencyKey, run_once
from app.core.pages import Limit
from app.core.permissions import Permission
from app.creations.github import GitHub, GitHubError
from app.creations.router import require_available
from app.pipelines.models import Artifact, PipelineRun
from app.workers.jobs import enqueue, rerun_pipeline

router = APIRouter(tags=["pipelines"])
Reader = Annotated[Principal, Depends(Require(Permission.CATALOG_READ))]
Writer = Annotated[Principal, Depends(Require(Permission.CATALOG_WRITE))]


class Job(BaseModel):
    id: int
    name: str
    status: str
    conclusion: str | None
    started_at: datetime | None
    finished_at: datetime | None
    failed_step: str | None


class ArtifactOut(BaseModel):
    id: str
    service_id: str
    commit_sha: str
    status: str
    reason: str | None
    image: str | None
    digest: str | None
    signer: str | None
    components: int | None
    vulnerabilities: dict[str, int] | None
    scanned_at: datetime | None
    verified_at: datetime | None


class Run(BaseModel):
    id: str
    service_id: str
    service: str
    application_id: str
    attempt: int
    event: str
    branch: str
    commit_sha: str
    title: str
    url: str
    status: str
    conclusion: str | None
    started_at: datetime
    finished_at: datetime | None
    artifact_status: str | None


class Runs(BaseModel):
    items: list[Run]
    next_cursor: str | None


class RunDetail(Run):
    jobs: list[Job]
    artifact: ArtifactOut | None


class Empty(BaseModel):
    """A request without a body."""


class Log(BaseModel):
    text: str
    truncated: bool


def _artifact(row: Artifact) -> ArtifactOut:
    ids = {"id": str(row.id), "service_id": str(row.service_id)}
    fields = {name: getattr(row, name) for name in ArtifactOut.model_fields if name not in ids}
    return ArtifactOut(**ids, **fields)


def _run(run: PipelineRun, service: Service, artifact: Artifact | None) -> dict:
    return {
        "id": str(run.id), "service_id": str(service.id), "service": service.slug,
        "application_id": str(service.application_id), "attempt": run.attempt,
        "event": run.event, "branch": run.branch, "commit_sha": run.commit_sha,
        "title": run.title, "url": run.url, "status": run.status, "conclusion": run.conclusion,
        "started_at": run.started_at, "finished_at": run.finished_at,
        "artifact_status": artifact.status if artifact else None,
    }  # fmt: skip


def _visible(principal: Principal, permission: Permission = Permission.CATALOG_READ):
    query = (
        select(PipelineRun, Service, Artifact)
        .join(Service, Service.id == PipelineRun.service_id)
        .join(Application, Application.id == Service.application_id)
        .outerjoin(Artifact, Artifact.run_id == PipelineRun.id)
    )
    teams = principal.visible_teams(permission)
    return query if teams is None else query.where(Application.owner_team_id.in_(teams))


@router.get("/pipelines")
def list_pipelines(
    session: DbSession, principal: Reader, limit: Limit = 25,
    cursor: Annotated[uuid.UUID | None, Query()] = None,
    service_id: uuid.UUID | None = None,
    failed: bool = False,
) -> Runs:  # fmt: skip
    query = _visible(principal)
    if service_id:
        query = query.where(PipelineRun.service_id == service_id)
    if failed:
        query = query.where(PipelineRun.conclusion.in_(["failure", "timed_out"]))
    place = tuple_(PipelineRun.started_at, PipelineRun.id)
    if cursor:
        last = session.get(PipelineRun, cursor)
        if last is None:
            raise not_found("pipeline")
        query = query.where(place < (last.started_at, last.id))
    order = (PipelineRun.started_at.desc(), PipelineRun.id.desc())
    rows = session.execute(query.order_by(*order).limit(limit + 1)).all()
    items = [Run(**_run(*row)) for row in rows[:limit]]
    return Runs(items=items, next_cursor=items[-1].id if len(rows) > limit else None)


def _load(session, principal, run_id, permission=Permission.CATALOG_READ):
    row = session.execute(_visible(principal, permission).where(PipelineRun.id == run_id)).first()
    if not row:
        raise not_found("pipeline")
    return row


@router.get("/pipelines/{run_id}")
def get_pipeline(run_id: uuid.UUID, session: DbSession, principal: Reader) -> RunDetail:
    run, service, artifact = _load(session, principal, run_id)
    return RunDetail(**_run(run, service, artifact), jobs=run.jobs,
                     artifact=_artifact(artifact) if artifact else None)  # fmt: skip


@router.get("/pipelines/{run_id}/logs")
def get_log(run_id: uuid.UUID, job: int, session: DbSession, principal: Reader) -> Log:
    run, service, _ = _load(session, principal, run_id)
    if job not in [known["id"] for known in run.jobs]:
        raise not_found("job")
    require_available()
    try:
        with GitHub() as api:
            content, truncated = api.job_log(service.slug, job)
    except GitHubError as error:
        raise Problem(502, "log_unavailable", str(error)) from error
    if content is None:
        raise Problem(404, "no_log", "GitHub has no log for this job yet, or has deleted it.")
    text = content.decode("utf-8", "replace").lstrip("\ufeff")
    text = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", text)  # colours for terminals
    text = re.sub(r"^\d{4}-\d\d-\d\dT[\d:.]+Z ", "", text, flags=re.MULTILINE)
    return Log(text=text, truncated=truncated)


@router.post("/pipelines/{run_id}/rerun", status_code=202)
def rerun(
    run_id: uuid.UUID, key: IdempotencyKey, session: DbSession, principal: Writer
) -> Run:  # fmt: skip
    require_available()
    nothing = Empty()

    def start() -> Run:
        run, service, artifact = _load(session, principal, run_id, Permission.CATALOG_WRITE)
        newest = session.scalar(
            select(PipelineRun.attempt).where(PipelineRun.github_run_id == run.github_run_id)
            .order_by(PipelineRun.attempt.desc()).limit(1)
        )  # fmt: skip
        if run.status != "completed" or newest != run.attempt:
            raise Problem(409, "not_finished", "Only the newest, finished attempt can run again.")
        record(session, principal.user, "pipeline.rerun", "pipeline", run.id,
               after={"service": service.slug, "commit": run.commit_sha})  # fmt: skip
        enqueue(session, rerun_pipeline, run_id=str(run.id))
        return Run(**_run(run, service, artifact))

    return run_once(
        session, principal.user.id, key, f"pipeline.rerun:{run_id}", nothing, Run, start
    )


@router.get("/artifacts/{artifact_id}")
def get_artifact(artifact_id: uuid.UUID, session: DbSession, principal: Reader) -> ArtifactOut:
    row = session.execute(_visible(principal).where(Artifact.id == artifact_id)).first()
    if not row:
        raise not_found("artifact")
    return _artifact(row[2])
