"""Keeps objectives, their numbers, their alerts and incidents up to date."""

import json
import logging
import uuid
from base64 import b64decode, b64encode
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.applications.models import Service
from app.core.db import get_engine
from app.creations.github import GitHub
from app.deployments.gitops import REPOSITORY
from app.deployments.models import ServiceEnvironment
from app.deployments.service import is_worker
from app.environments.cluster import Cluster, Unreachable
from app.environments.models import Environment
from app.monitoring.sources import PROMETHEUS
from app.reliability import incidents, slo
from app.reliability.models import Slo, SloMeasurement

log = logging.getLogger(__name__)
HOUR = timedelta(hours=1)
KEPT = timedelta(days=14)  # Prometheus forgets after fifteen


def _targets(session: Session, *where) -> list[tuple[Slo, slo.Target]]:
    rows = session.execute(
        select(Slo, Service, Environment.slug)
        .join(ServiceEnvironment, ServiceEnvironment.id == Slo.service_environment_id)
        .join(Service, Service.id == ServiceEnvironment.service_id)
        .join(Environment, Environment.id == ServiceEnvironment.environment_id)
        .where(Slo.archived_at.is_(None), *where).order_by(Slo.id)
    )  # fmt: skip
    return [
        (item, slo.Target(item.id, item.kind, item.objective, item.threshold_ms, service.slug,
                          environment, is_worker(session, service)))
        for item, service, environment in rows
    ]  # fmt: skip


# --- Alerts as code ---


def publish(place_id: uuid.UUID, github=GitHub) -> None:
    """Write the alert rules of one service in one environment to Git, if they changed."""
    with Session(get_engine()) as session:
        started = session.scalar(select(func.now()))
        namespace = session.scalar(
            select(ServiceEnvironment.namespace).where(ServiceEnvironment.id == place_id)
        )
        found = _targets(session, Slo.service_environment_id == place_id)
        # Only these versions are published. A change made meanwhile is still waiting.
        versions = {item.id: item.updated_at for item, _ in found}
        content = json.dumps(slo.manifest(namespace, [target for _, target in found]), indent=2)
    wanted = content.encode() + b"\n"
    with github() as api:
        url = f"/repos/{api.owner}/{REPOSITORY}/contents/rules/{namespace}.json"
        held = api._call("GET", url, missing_ok=True, params={"ref": "main"})
        if not held or b64decode(held["content"]) != wanted:
            body = {"message": f"Update the alerts of {namespace}", "branch": "main",
                    "content": b64encode(wanted).decode()}  # fmt: skip
            api._call("PUT", url, json=body | ({"sha": held["sha"]} if held else {}))
    with Session(get_engine()) as session, session.begin():
        for identifier, version in versions.items():
            session.execute(
                update(Slo).where(Slo.id == identifier, Slo.updated_at == version)
                .values(published_at=func.now(), updated_at=version)
            )  # fmt: skip
        session.execute(
            update(Slo).where(Slo.service_environment_id == place_id, Slo.archived_at < started)
            .values(published_at=func.now())
        )  # fmt: skip


def with_objectives(session: Session) -> list[uuid.UUID]:
    query = select(Slo.service_environment_id).where(Slo.archived_at.is_(None))
    return list(session.scalars(query.distinct()))


def unpublished(session: Session) -> list[uuid.UUID]:
    query = select(Slo.service_environment_id).where(Slo.published_at.is_(None))
    return list(session.scalars(query.distinct()))


# --- Numbers ---


def _value(series: list) -> dict[int, float]:
    if not series:
        return {}
    points = series[0].get("values") or [series[0]["value"]]
    return {int(at): float(value) for at, value in points if value not in ("NaN", "+Inf")}


def _ask(api, path: str, **query) -> dict[int, float]:
    reply = api.get(f"{PROMETHEUS}/{path}", **query)
    if reply is None:
        raise Unreachable("Monitoring is not running.")
    return _value(reply["data"]["result"])


def measure(cluster=Cluster, now: datetime | None = None) -> None:
    """Copy hourly counts into the database, which keeps them longer than Prometheus."""
    now = now or datetime.now(UTC)
    this_hour = now.replace(minute=0, second=0, microsecond=0)
    with Session(get_engine()) as session:
        found = [(item.id, item.measured_at, target) for item, target in _targets(session)]
    if not found:
        return
    with cluster() as api:
        for identifier, measured, target in found:
            # Look at the last hours again, because an hour is incomplete until it is over.
            start = max(measured or now - KEPT, now - KEPT) - 2 * HOUR
            start = start.replace(minute=0, second=0, microsecond=0)
            hours: dict[datetime, tuple[float, float]] = {}
            bad, total = slo.increases(target, "1h")
            period = {"start": (start + HOUR).timestamp(), "end": this_hour.timestamp(),
                      "step": slo.HOUR}  # fmt: skip
            bads = _ask(api, "query_range", query=bad, **period)
            for at, count in _ask(api, "query_range", query=total, **period).items():
                hours[datetime.fromtimestamp(at, UTC) - HOUR] = (bads.get(at, 0), count)
            passed = int((now - this_hour).total_seconds())
            if passed >= 60:
                bad, total = slo.increases(target, f"{passed}s")
                at = now.timestamp()
                count = sum(_ask(api, "query", query=total, time=at).values())
                hours[this_hour] = (sum(_ask(api, "query", query=bad, time=at).values()), count)
            _store(identifier, hours, now)


def _store(identifier: uuid.UUID, hours: dict[datetime, tuple[float, float]], now) -> None:
    rows = [
        {"slo_id": identifier, "hour": hour, "bad": min(max(bad, 0), total), "total": total}
        for hour, (bad, total) in hours.items() if total > 0
    ]  # fmt: skip
    with Session(get_engine()) as session, session.begin():
        if rows:
            new = insert(SloMeasurement).values(rows)
            # Prometheus may have lost what was already counted. Never replace more with less.
            session.execute(new.on_conflict_do_update(
                index_elements=["slo_id", "hour"],
                set_={"bad": new.excluded.bad, "total": new.excluded.total},
                where=SloMeasurement.total <= new.excluded.total,
            ))  # fmt: skip
        session.execute(
            update(Slo)
            .where(Slo.id == identifier)
            .values(measured_at=now, updated_at=Slo.updated_at)
        )


def budgets(session: Session, *where, now: datetime | None = None) -> list[tuple[Slo, slo.Budget]]:
    """The state of every objective that matches."""
    now = now or datetime.now(UTC)
    items = list(session.scalars(select(Slo).where(Slo.archived_at.is_(None), *where)))
    result = []
    for item in items:
        bad, total = session.execute(
            select(func.coalesce(func.sum(SloMeasurement.bad), 0.0),
                   func.coalesce(func.sum(SloMeasurement.total), 0.0))
            .where(SloMeasurement.slo_id == item.id,
                   SloMeasurement.hour > now - timedelta(days=item.window_days))
        ).one()  # fmt: skip
        result.append((item, slo.budget(item.objective, bad, total)))
    return result


# --- Incidents ---


def firing(cluster=Cluster) -> dict[str, list[dict]]:
    """Alerts that fire now, by namespace. No answer is an error and never "nothing"."""
    with cluster() as api:
        reply = api.get(f"{PROMETHEUS}/alerts")
    if reply is None:
        raise Unreachable("Monitoring is not running.")
    found: dict[str, list[dict]] = {}
    for alert in reply["data"]["alerts"]:
        labels = alert["labels"]
        if alert["state"] != "firing" or "namespace" not in labels or "burn" not in labels:
            continue
        kind = labels.get("kind")
        found.setdefault(labels["namespace"], []).append({
            "name": f"{labels['burn']} {kind}" if kind else labels["burn"],
            "burn": labels["burn"], "since": datetime.fromisoformat(alert["activeAt"]),
            "summary": alert.get("annotations", {}).get("summary", labels["alertname"]),
        })  # fmt: skip
    return found


def detect(cluster=Cluster) -> None:
    try:
        found = firing(cluster)
    except Unreachable as error:
        log.warning("alerts not read: %s", error)  # what is open stays as it is
        return
    with Session(get_engine()) as session, session.begin():
        incidents.after_alerts(session, found)
