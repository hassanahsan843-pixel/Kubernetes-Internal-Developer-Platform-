"""Numbers about the platform itself that only its database knows."""

from datetime import timedelta

from prometheus_client.core import GaugeMetricFamily as Gauge
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.pipelines.models import Artifact
from app.security.service import running


class Numbers:
    """Read anew for each answer. Several processes answer, so none may remember them."""

    def __init__(self, session: Session):
        self.families = list(_measure(session))

    def collect(self):
        return self.families


def _measure(session: Session):
    waiting = Gauge("idp_jobs_waiting", "Jobs that are due and not started", labels=["queue"])
    oldest = Gauge("idp_jobs_oldest_waiting_seconds", "Age of the oldest job that is due",
                   labels=["queue"])  # fmt: skip
    due = text("""
        SELECT queue_name, count(*) AS jobs,
               extract(epoch FROM now() - min(greatest(scheduled_at, added))) AS oldest
        FROM procrastinate_jobs j
        CROSS JOIN LATERAL (
          SELECT max(at) AS added FROM procrastinate_events e WHERE e.job_id = j.id) e
        WHERE status = 'todo' AND coalesce(scheduled_at, now()) <= now() GROUP BY 1""")
    found = {"default": (0, 0), "terraform": (0, 0)}
    found |= {queue: (jobs, age) for queue, jobs, age in session.execute(due)}
    for queue, (jobs, age) in found.items():
        waiting.add_metric([queue], jobs)
        oldest.add_metric([queue], max(0, age or 0))
    yield from (waiting, oldest)
    failed = text("SELECT count(DISTINCT j.id) FROM procrastinate_jobs j "
                  "JOIN procrastinate_events e ON e.job_id = j.id AND e.type = 'failed' "
                  "WHERE j.status = 'failed' AND e.at > now() - interval '1 day'")  # fmt: skip
    yield Gauge("idp_jobs_failed", "Jobs that gave up in the last day",
                value=session.scalar(failed))  # fmt: skip
    alive = text("SELECT count(*) FROM procrastinate_workers "
                 "WHERE last_heartbeat > now() - make_interval(secs => :limit)")  # fmt: skip
    limit = {"limit": get_settings().worker_stalled_seconds}
    yield Gauge("idp_workers_alive", "Workers that sent a sign of life recently",
                value=session.scalar(alive, limit))  # fmt: skip
    releases = Gauge("idp_deployments_unfinished", "Deployments in progress", labels=["state"])
    states = text("SELECT state, count(*) FROM deployments WHERE finished_at IS NULL GROUP BY 1")
    for state, number in session.execute(states):
        releases.add_metric([state], number)
    yield releases
    yield from _connections(session)
    late = select(func.count()).where(
        Artifact.id.in_(select(running().subquery().c.artifact_id)), Artifact.status == "verified",
        Artifact.scanned_at < func.now() - timedelta(days=3),
    )  # fmt: skip
    yield Gauge("idp_scans_overdue", "Images in use without a scan for three days",
                value=session.scalar(late))  # fmt: skip


def _connections(session: Session):
    """Of every login. The state of foreign ones is hidden, their number is not."""
    seen = Gauge("idp_database_connections", "Open connections to the database",
                 labels=["login", "state"])  # fmt: skip
    rows = text("SELECT coalesce(usename, '?'), coalesce(state, 'hidden'), count(*) "
                "FROM pg_stat_activity WHERE backend_type = 'client backend' "
                "GROUP BY 1, 2")  # fmt: skip
    for login, state, number in session.execute(rows):
        seen.add_metric([login, state], number)
    yield seen
    most = text("SELECT current_setting('max_connections')::int "
                "- current_setting('superuser_reserved_connections')::int")  # fmt: skip
    yield Gauge("idp_database_connections_limit", "Connections that the database allows",
                value=session.scalar(most))  # fmt: skip
