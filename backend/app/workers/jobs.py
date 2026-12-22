"""Background jobs, stored in PostgreSQL.

A job may run more than once: a worker can die after doing the work and before
recording it. Each job therefore checks the current state before acting.
"""

import logging
import uuid

import procrastinate
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from app import models as _models  # noqa: F401
from app.applications.models import Application
from app.audit.service import record
from app.auth.models import LoginSession
from app.core.config import get_settings
from app.core.db import get_engine
from app.core.idempotency import StoredResponse
from app.creations.github import GitHubError
from app.creations.service import advance, fail

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 5
_retry = procrastinate.RetryStrategy(max_attempts=MAX_ATTEMPTS, exponential_wait=3)
jobs = procrastinate.App(connector=procrastinate.SyncPsycopgConnector())


def enqueue(session: Session, task, *, delay_seconds: int = 0, **arguments) -> int:
    """Add a job inside the caller's transaction."""
    options = {"connection": session.connection().connection.driver_connection}
    if delay_seconds:
        options["schedule_in"] = {"seconds": delay_seconds}
    if creation := arguments.get("creation_id"):
        options["lock"] = f"creation:{creation}"  # never two workers on one creation
    return task.configure(**options).defer(**arguments)


@jobs.task(name="application.activate", retry=_retry)
def activate_application(application_id: str) -> None:
    """Finish registration. G2 adds repository creation in front of this step."""
    with Session(get_engine()) as session, session.begin():
        app = session.scalar(
            select(Application).where(Application.id == uuid.UUID(application_id)).with_for_update()
        )
        if app is None or app.status != "registering":
            return
        app.status = "active"
        record(session, "system", "application.activated", "application", app.id,
               before={"status": "registering"}, after={"status": "active"})  # fmt: skip


@jobs.task(name="service.create", retry=_retry, pass_context=True)
def create_service(context: procrastinate.JobContext, creation_id: str) -> None:
    creation = uuid.UUID(creation_id)
    try:
        finished = advance(creation)
    except Exception as error:
        known = isinstance(error, GitHubError)
        temporary = error.retry if known else True
        if temporary and context.job.attempts + 1 < MAX_ATTEMPTS:
            raise
        # Details go to the log. People see a reason only when it is safe to show.
        log.exception("service creation failed")
        fail(creation, str(error) if known else "An internal error stopped this step.")
        return
    if not finished:
        with Session(get_engine()) as session, session.begin():
            enqueue(session, create_service, delay_seconds=10, creation_id=creation_id)


@jobs.periodic(cron="17 3 * * *")
@jobs.task(name="retention.clean", queueing_lock="retention", retry=_retry)
def clean_expired(timestamp: int) -> None:
    with Session(get_engine()) as session, session.begin():
        for model, column, keep in (
            (LoginSession, LoginSession.expires_at, "7 days"),
            (StoredResponse, StoredResponse.created_at, "7 days"),
        ):
            session.execute(delete(model).where(column < func.now() - text(f"interval '{keep}'")))


@jobs.periodic(cron="* * * * * */10")
@jobs.task(name="jobs.recover", queueing_lock="recover", pass_context=True)
async def recover_stalled(context: procrastinate.JobContext, timestamp: int) -> None:
    """Requeue work held by a worker that stopped sending heartbeats."""
    manager = context.app.job_manager
    limit = get_settings().worker_stalled_seconds
    for job in await manager.get_stalled_jobs(seconds_since_heartbeat=limit):
        log.warning("requeueing stalled job", extra={"fields": {"job": job.id}})
        await manager.retry_job(job)
