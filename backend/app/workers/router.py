from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import text

from app.audit.service import record
from app.auth.access import Principal, Require
from app.core.db import DbSession
from app.core.errors import not_found
from app.core.permissions import Permission

router = APIRouter(prefix="/jobs", tags=["jobs"])
Operator = Annotated[Principal, Depends(Require(Permission.JOBS_MANAGE))]


class FailedJob(BaseModel):
    id: int
    task: str
    attempts: int
    failed_at: datetime | None


@router.get("/failed")
def failed_jobs(session: DbSession, _: Operator) -> list[FailedJob]:
    rows = session.execute(
        text(
            "SELECT j.id, j.task_name AS task, j.attempts, max(e.at) AS failed_at "
            "FROM procrastinate_jobs j LEFT JOIN procrastinate_events e "
            "ON e.job_id = j.id AND e.type = 'failed' WHERE j.status = 'failed' "
            "GROUP BY j.id ORDER BY j.id DESC LIMIT 100"
        )
    )
    return [FailedJob(**row) for row in rows.mappings()]


@router.post("/{job_id}/retry", status_code=202)
def retry_job(job_id: int, session: DbSession, actor: Operator) -> None:
    task = session.scalar(
        text(
            "SELECT task_name FROM procrastinate_jobs WHERE id = :id AND status = 'failed' "
            "FOR UPDATE"
        ),
        {"id": job_id},
    )
    if not task:
        raise not_found("job")
    session.execute(
        text("SELECT procrastinate_retry_job_v2(:id, now(), NULL, NULL, NULL)"), {"id": job_id}
    )
    record(session, actor.user, "job.retried", "job", job_id, after={"task": task})
