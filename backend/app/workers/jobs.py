"""Background jobs, stored in PostgreSQL.

A job may run more than once: a worker can die after doing the work and before
recording it. Each job therefore checks the current state before acting.
"""

import logging
import uuid
from datetime import timedelta

import httpx
import procrastinate
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app import models as _models  # noqa: F401
from app import notifications
from app.applications.models import Application
from app.audit.service import record
from app.auth.models import LoginSession
from app.core.config import get_settings
from app.core.context import correlation_id
from app.core.db import get_engine
from app.core.idempotency import StoredResponse
from app.core.telemetry import CARRIED, origin
from app.creations.github import GitHubError
from app.creations.service import advance, fail
from app.deployments import drift
from app.deployments import service as deployments
from app.environments.cluster import Unreachable
from app.infrastructure import service as infrastructure
from app.pipelines import service as pipelines
from app.pipelines.evidence import Unavailable
from app.pipelines.models import PipelineRun, WebhookDelivery
from app.reliability import service as reliability
from app.risk import service as risk
from app.security import service as security
from app.upgrades import service as upgrades
from app.usage import service as usage

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 5
_retry = procrastinate.RetryStrategy(max_attempts=MAX_ATTEMPTS, exponential_wait=3)
jobs = procrastinate.App(connector=procrastinate.SyncPsycopgConnector())


def enqueue(session: Session, task, *, delay_seconds: int = 0, **arguments) -> int:
    """Add a job inside the caller's transaction."""
    options = {"connection": session.connection().connection.driver_connection}
    if delay_seconds:
        options["schedule_in"] = {"seconds": delay_seconds}
    for name in ("creation_id", "upgrade_id", "run_id"):
        if name in arguments:
            options["lock"] = f"{name}:{arguments[name]}"  # never two workers on the same one
    return task.configure(**options).defer(**arguments, **{CARRIED: origin()})


def enqueue_once(session: Session, task, name: str, *, delay_seconds: int = 0,
                 running: str | None = None, **arguments) -> None:  # fmt: skip
    """Add a job unless the same one is already waiting."""
    later = {"schedule_in": {"seconds": delay_seconds}} if delay_seconds else {}
    try:
        with session.begin_nested():
            connection = session.connection().connection.driver_connection
            lock = running or f"{name}:running"
            task.configure(connection=connection, queueing_lock=name, lock=lock, **later).defer(
                **arguments, **{CARRIED: origin()}
            )
    except procrastinate.exceptions.AlreadyEnqueued:
        pass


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


@jobs.task(name="service.upgrade", retry=_retry, pass_context=True)
def upgrade_service(context: procrastinate.JobContext, upgrade_id: str) -> None:
    upgrade = uuid.UUID(upgrade_id)
    try:
        upgrades.advance(upgrade)
    except Exception as error:
        known = isinstance(error, GitHubError)
        if (error.retry if known else True) and context.job.attempts + 1 < MAX_ATTEMPTS:
            raise
        log.exception("template upgrade failed")
        upgrades.fail(upgrade, str(error) if known else "An internal error stopped the upgrade.")


@jobs.periodic(cron="*/15 * * * *")
@jobs.task(name="templates.refresh", queueing_lock="refresh")
def refresh_template_versions(timestamp: int) -> None:
    """Upgrades take effect when their pull request merges, which happens on GitHub."""
    upgrades.refresh()


@jobs.task(name="pipelines.sync", retry=_retry)
def sync_pipelines(service_id: str) -> None:
    waiting = pipelines.sync(uuid.UUID(service_id))
    with Session(get_engine()) as session, session.begin():
        for artifact in waiting:
            enqueue_once(session, verify_artifact, f"verify:{artifact}", artifact_id=str(artifact))


@jobs.task(name="artifact.verify")
def verify_artifact(artifact_id: str) -> None:
    """The next poll asks again, so an outage never exhausts this job."""
    try:
        pipelines.verify(uuid.UUID(artifact_id))
    except (Unavailable, GitHubError) as error:
        log.warning("artifact not verified yet: %s", error)


@jobs.task(name="pipeline.rerun", retry=_retry)
def rerun_pipeline(run_id: str) -> None:
    run = uuid.UUID(run_id)
    pipelines.rerun(run)
    with Session(get_engine()) as session, session.begin():
        service = session.scalar(select(PipelineRun.service_id).where(PipelineRun.id == run))
        enqueue_once(session, sync_pipelines, f"sync:{service}", service_id=str(service))


@jobs.periodic(cron="* * * * * */30")
@jobs.task(name="pipelines.poll", queueing_lock="poll")
def poll_pipelines(timestamp: int) -> None:
    """Every 30 seconds for services with work in progress, every 2 minutes for the rest."""
    if not get_settings().github_available:
        return
    with Session(get_engine()) as session, session.begin():
        everything = timestamp % 120 < 30
        for service in session.scalars(pipelines.tracked(active_only=not everything)):
            enqueue_once(session, sync_pipelines, f"sync:{service.id}", service_id=str(service.id))


@jobs.task(name="notify.send", retry=_retry)
def notify(text: str) -> None:
    try:
        notifications.send(text)
    except httpx.HTTPError as error:  # its text names the address, which is a secret
        raise RuntimeError(f"not announced: {type(error).__name__}") from None


def _known_as(name: str) -> None:
    """Work that a timer picked up again has lost its request. Its log lines stay together."""
    if not correlation_id.get():
        correlation_id.set(name)


def enqueue_deployment(session: Session, deployment_id: uuid.UUID, delay_seconds: int = 0) -> None:
    enqueue_once(session, advance_deployment, f"deployment:{deployment_id}",
                 delay_seconds=delay_seconds, deployment_id=str(deployment_id))  # fmt: skip


@jobs.task(name="deployment.advance")
def advance_deployment(deployment_id: str) -> None:
    _known_as(f"deployment-{deployment_id}")
    deployment = uuid.UUID(deployment_id)
    try:
        delay = deployments.advance(deployment)
    except Exception:
        # Stopping would leave a release half done with nobody watching it.
        log.exception("deployment step failed")
        delay = deployments.LATER
    if delay is not None:
        with Session(get_engine()) as session, session.begin():
            enqueue_deployment(session, deployment, delay)


@jobs.periodic(cron="* * * * * */15")
@jobs.task(name="deployments.poll", queueing_lock="deployments")
def poll_deployments(timestamp: int) -> None:
    """Pick up any deployment whose next step was lost."""
    with Session(get_engine()) as session, session.begin():
        for deployment in deployments.unfinished(session):
            enqueue_deployment(session, deployment)


@jobs.periodic(cron="* * * * * */30")
@jobs.task(name="drift.scan", queueing_lock="drift")
def scan_drift(timestamp: int) -> None:
    if get_settings().cluster_url:
        drift.scan()


def enqueue_terraform(session: Session, run_id: uuid.UUID) -> None:
    enqueue_once(session, run_terraform, f"terraform:{run_id}", run_id=str(run_id))


@jobs.task(name="terraform.run", queue="terraform")
def run_terraform(run_id: str) -> None:
    """Runs in the Terraform runner, the only process that may change requested resources."""
    _known_as(f"terraform-{run_id}")
    again = infrastructure.execute(uuid.UUID(run_id))
    if again:
        with Session(get_engine()) as session, session.begin():
            enqueue_terraform(session, again)


@jobs.task(name="terraform.check", queue="terraform")
def check_terraform(resource_id: str) -> None:
    infrastructure.check(uuid.UUID(resource_id))


@jobs.periodic(cron="* * * * * */30")
@jobs.task(name="terraform.poll", queueing_lock="terraform")
def poll_terraform(timestamp: int) -> None:
    """Pick up any request whose next step was lost."""
    with Session(get_engine()) as session, session.begin():
        for run in infrastructure.waiting(session):
            enqueue_terraform(session, run)


@jobs.periodic(cron="41 2 * * *")
@jobs.task(name="terraform.nightly", queueing_lock="terraform-nightly", retry=_retry)
def check_all_terraform(timestamp: int) -> None:
    with Session(get_engine()) as session, session.begin():
        for resource in infrastructure.ready(session):
            enqueue_once(session, check_terraform, f"terraform-check:{resource}",
                         resource_id=str(resource))  # fmt: skip


def enqueue_rules(session: Session, place_id: uuid.UUID) -> None:
    enqueue_once(session, publish_rules, f"slo:{place_id}", place_id=str(place_id))


@jobs.task(name="slo.publish", retry=_retry)
def publish_rules(place_id: str) -> None:
    reliability.publish(uuid.UUID(place_id))


@jobs.task(name="slo.renew", queueing_lock="slo-renew")
def renew_rules() -> None:
    """After an update of the platform the same objectives may give better rules."""
    with Session(get_engine()) as session, session.begin():
        for place in reliability.with_objectives(session):
            enqueue_rules(session, place)


@jobs.periodic(cron="*/5 * * * *")
@jobs.task(name="slo.measure", queueing_lock="slo-measure")
def measure_objectives(timestamp: int) -> None:
    settings = get_settings()
    if settings.github_available:
        with Session(get_engine()) as session, session.begin():
            for place in reliability.unpublished(session):
                enqueue_rules(session, place)
    if settings.cluster_url:
        try:
            reliability.measure()
        except Unreachable as error:
            log.warning("objectives not measured: %s", error)  # the next run catches up


@jobs.periodic(cron="* * * * * */15")
@jobs.task(name="incidents.detect", queueing_lock="incidents", lock="incidents")
def detect_incidents(timestamp: int) -> None:
    if get_settings().cluster_url:
        reliability.detect()


def enqueue_scan(session: Session, artifact_id: uuid.UUID) -> None:
    # One scan at a time: each needs much memory, and they share the list of vulnerabilities.
    enqueue_once(session, scan_image, f"scan:{artifact_id}", running="scan",
                 artifact_id=str(artifact_id))  # fmt: skip


@jobs.task(name="security.scan", retry=_retry)
def scan_image(artifact_id: str) -> None:
    if get_settings().scanner_cache:
        security.scan(uuid.UUID(artifact_id))


@jobs.periodic(cron="23 * * * *")
@jobs.task(name="security.nightly", queueing_lock="security-scans", retry=_retry)
def scan_running(timestamp: int) -> None:
    """Looks every hour for images without a scan from the last day. A laptop sleeps at night."""
    with Session(get_engine()) as session, session.begin():
        for artifact in security.due(session):
            enqueue_scan(session, artifact)


def enqueue_exception(session: Session, exception_id: uuid.UUID) -> None:
    enqueue_once(session, publish_exception, f"exception:{exception_id}",
                 exception_id=str(exception_id))  # fmt: skip


@jobs.task(name="security.publish_exception", retry=_retry)
def publish_exception(exception_id: str) -> None:
    security.publish(uuid.UUID(exception_id))


@jobs.periodic(cron="*/5 * * * *")
@jobs.task(name="security.exceptions", queueing_lock="security-exceptions")
def tend_exceptions(timestamp: int) -> None:
    with Session(get_engine()) as session, session.begin():
        security.end_expired(session)
        if get_settings().github_available:
            for item in security.unpublished(session):
                enqueue_exception(session, item)


@jobs.periodic(cron="4 * * * *")
@jobs.task(name="usage.count", queueing_lock="usage", lock="usage")
def count_usage(timestamp: int) -> None:
    """A few minutes after the hour, when its last measurements have arrived."""
    if get_settings().cluster_url:
        try:
            usage.roll_up()
            usage.advise()
        except Unreachable as error:
            log.warning("usage not counted: %s", error)  # the next run catches up


@jobs.periodic(cron="* * * * * */20")
@jobs.task(name="risk.estimate", queueing_lock="risk", lock="risk")
def estimate_risk(timestamp: int) -> None:
    settings = get_settings()
    if settings.risk_estimates and settings.github_available:
        risk.estimate()


@jobs.periodic(cron="23 * * * *")
@jobs.task(name="risk.compare", queueing_lock="risk-compare")
def compare_risk(timestamp: int) -> None:
    if get_settings().risk_estimates:
        risk.compare()


@jobs.periodic(cron="17 3 * * *")
@jobs.task(name="retention.clean", queueing_lock="retention", retry=_retry)
def clean_expired(timestamp: int) -> None:
    with Session(get_engine()) as session, session.begin():
        for model, column, days in (
            (LoginSession, LoginSession.expires_at, 7),
            (StoredResponse, StoredResponse.created_at, 7),
            (WebhookDelivery, WebhookDelivery.received_at, 30),
        ):
            session.execute(delete(model).where(column < func.now() - timedelta(days=days)))


@jobs.periodic(cron="* * * * * */10")
@jobs.task(name="jobs.recover", queueing_lock="recover", pass_context=True)
async def recover_stalled(context: procrastinate.JobContext, timestamp: int) -> None:
    """Requeue work held by a worker that stopped sending heartbeats."""
    manager = context.app.job_manager
    limit = get_settings().worker_stalled_seconds
    for job in await manager.get_stalled_jobs(seconds_since_heartbeat=limit):
        log.warning("requeueing stalled job", extra={"fields": {"job": job.id}})
        await manager.retry_job(job)
