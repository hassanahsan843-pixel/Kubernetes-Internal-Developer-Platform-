"""Numbers about the platform itself that only its database knows."""

from prometheus_client import Gauge
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import get_settings

WAITING = Gauge("idp_jobs_waiting", "Jobs that are due and not started", ["queue"])
OLDEST = Gauge("idp_jobs_oldest_waiting_seconds", "Age of the oldest job that is due", ["queue"])
FAILED = Gauge("idp_jobs_failed", "Jobs that gave up in the last day")
WORKERS = Gauge("idp_workers_alive", "Workers that sent a sign of life recently")
RELEASES = Gauge("idp_deployments_unfinished", "Deployments in progress", ["state"])


def measure(session: Session) -> None:
    WAITING.clear()
    OLDEST.clear()
    RELEASES.clear()
    for queue in ("default", "terraform"):
        WAITING.labels(queue).set(0)
        OLDEST.labels(queue).set(0)
    due = text("""
        SELECT queue_name, count(*) AS jobs,
               extract(epoch FROM now() - min(greatest(scheduled_at, added))) AS oldest
        FROM procrastinate_jobs j
        CROSS JOIN LATERAL (
          SELECT max(at) AS added FROM procrastinate_events e WHERE e.job_id = j.id) e
        WHERE status = 'todo' AND coalesce(scheduled_at, now()) <= now() GROUP BY 1""")
    for queue, jobs, oldest in session.execute(due):
        WAITING.labels(queue).set(jobs)
        OLDEST.labels(queue).set(max(0, oldest or 0))
    failed = text("SELECT count(DISTINCT j.id) FROM procrastinate_jobs j "
                  "JOIN procrastinate_events e ON e.job_id = j.id AND e.type = 'failed' "
                  "WHERE j.status = 'failed' AND e.at > now() - interval '1 day'")  # fmt: skip
    FAILED.set(session.scalar(failed))
    alive = text("SELECT count(*) FROM procrastinate_workers "
                 "WHERE last_heartbeat > now() - make_interval(secs => :limit)")  # fmt: skip
    WORKERS.set(session.scalar(alive, {"limit": get_settings().worker_stalled_seconds}))
    states = text("SELECT state, count(*) FROM deployments WHERE finished_at IS NULL GROUP BY 1")
    for state, number in session.execute(states):
        RELEASES.labels(state).set(number)
