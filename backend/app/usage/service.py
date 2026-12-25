"""Counts what services use, hour by hour, and keeps the suggestions up to date."""

import logging
import re
import uuid
from collections import defaultdict
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.applications.models import Service
from app.core.db import get_engine
from app.deployments import settings as chart
from app.deployments.models import ConfigVersion, Deployment, ServiceEnvironment
from app.deployments.service import is_worker
from app.environments.cluster import Cluster, Unreachable
from app.environments.models import Environment
from app.infrastructure.models import InfrastructureResource
from app.monitoring.sources import PROMETHEUS
from app.usage.models import Recommendation, Usage, UsageHour
from app.usage.rules import WEEK, Facts, suggestions

log = logging.getLogger(__name__)
HOUR = timedelta(hours=1)
KEPT = timedelta(days=14)  # Prometheus forgets after fifteen
CHUNK = 24  # hours in one question
GIB = 2**30

PLACE = 'namespace=~".+-(dev|staging|production)"'
RUNNING = f'on (namespace, pod) (kube_pod_status_phase{{{PLACE},phase="Running"}} == 1)'


def _hourly(what: str) -> str:
    """The average of an hour, looked at every 15 seconds. Times one hour, that is unit-hours.

    Pods of a release live for seconds, so looking once a minute counts them badly. Moments
    without numbers do not lower the average, up to a tenth of the hour. A longer silence
    counts as no use, because the computer was probably off.
    """
    seen = "scalar(clamp_min(count_over_time(count(kube_pod_info)[1h:15s]), 216))"
    return f"sum by (namespace, name) (sum_over_time(({what})[1h:15s])) / {seen}"


def _by_pod(what: str) -> str:
    return f'label_replace(sum by (namespace, pod) ({what}), "name", "$1", "pod", "(.*)")'


def _requested(resource: str) -> str:
    return _by_pod(f'kube_pod_container_resource_requests{{{PLACE},resource="{resource}"}} '
                   f"and {RUNNING}")  # fmt: skip


def _counted(metric: str, more: str = "") -> str:
    """How much a counter grew in an hour.

    Not with increase(): it guesses what happened before the first and after the last measurement,
    and makes a pod that lived for half a minute a quarter bigger. A pod from before the hour that
    was not seen when it began counts from its first measurement, a new pod from zero.
    """
    series = f"{metric}{{{PLACE}{more}}}"
    older = (f"on (namespace, pod) (max by (namespace, pod) "
             f"(max_over_time(kube_pod_start_time{{{PLACE}}}[1h])) < time() - 3600)")  # fmt: skip
    grown = (
        f"max_over_time({series}[1h]) - (({series} offset 1h) "
        f"or (min_over_time({series}[1h]) and {older}) or max_over_time({series}[1h]) * 0)"
    )
    return f"sum by (namespace, name) ({_by_pod(grown)})"


CLAIMS = "kube_persistentvolumeclaim_resource_requests_storage_bytes"
QUERIES = {  # column, question, how many of what it answers make one unit
    "cpu_used": (_counted("container_cpu_usage_seconds_total", ',container!=""'), 3600),
    "cpu_requested": (_hourly(_requested("cpu")), 1),
    "memory_used": (
        # A pod that has ended keeps its last value for five minutes.
        _hourly(_by_pod(f'container_memory_working_set_bytes{{{PLACE},container!=""}} '
                        f"and {RUNNING}")), GIB),
    "memory_requested": (_hourly(_requested("memory")), GIB),
    "storage": (_hourly(
        f'label_replace({CLAIMS}{{{PLACE}}}, "name", "$1", "persistentvolumeclaim", "(.*)")'),
        GIB),
    "received": (_counted("container_network_receive_bytes_total"), GIB),
    "sent": (_counted("container_network_transmit_bytes_total"), GIB),
}  # fmt: skip
# Both sources of numbers have to be there. The storage ones come from the second.
MEASURED = ("sum(count_over_time((count(container_memory_working_set_bytes) "
            "and count(kube_pod_info))[1h:1m])) / 60")  # fmt: skip


def _ask(api, query: str, start: datetime, end: datetime) -> list[tuple[dict, dict]]:
    reply = api.get(f"{PROMETHEUS}/query_range", query=query, start=start.timestamp(),
                    end=end.timestamp(), step=3600)  # fmt: skip
    if reply is None:
        raise Unreachable("Monitoring is not running.")
    return [
        (series["metric"], {datetime.fromtimestamp(at, UTC): float(value)
                            for at, value in series["values"] if value not in ("NaN", "+Inf")})
        for series in reply["data"]["result"]
    ]  # fmt: skip


def owners(session: Session):
    """Finds the service that something in the cluster belongs to."""
    places = dict(
        session.execute(select(ServiceEnvironment.namespace, ServiceEnvironment.id)).all()
    )
    data = defaultdict(list)
    rows = session.execute(
        select(InfrastructureResource.name, Environment.slug, ServiceEnvironment.id)
        .join(Environment, Environment.id == InfrastructureResource.environment_id)
        .join(ServiceEnvironment, (ServiceEnvironment.service_id
                                   == InfrastructureResource.service_id)
              & (ServiceEnvironment.environment_id == InfrastructureResource.environment_id))
    )  # fmt: skip
    for name, environment, place in rows:
        data[f"data-{environment}"].append((name, place))
    for names in data.values():  # the longest name first, so "shop-cache" is not taken for "shop"
        names.sort(key=lambda item: -len(item[0]))

    def find(namespace: str, name: str) -> uuid.UUID | None:
        if namespace in data:
            # A pod or disk is called like the resource, with a number and more after it, and
            # some disks have the name of their purpose in front.
            return next((place for known, place in data[namespace]
                         if re.search(rf"(^|-){re.escape(known)}(-|$)", name)), None)  # fmt: skip
        return places.get(namespace)

    return find


def roll_up(cluster=Cluster, now: datetime | None = None) -> int:
    """Store every hour that is over and not stored yet. Returns how many there were."""
    now = now or datetime.now(UTC)
    this_hour = now.replace(minute=0, second=0, microsecond=0)
    done = 0
    with Session(get_engine()) as session:
        last = session.scalar(select(func.max(UsageHour.hour)))
        find = owners(session)
    begin = max(last + HOUR if last else this_hour - KEPT, this_hour - KEPT)
    with cluster() as api:
        while begin < this_hour:
            end = min(begin + CHUNK * HOUR, this_hour)
            done += _store(api, find, begin, end)
            begin = end
    return done


def _store(api, find, begin: datetime, end: datetime) -> int:
    # A value at three o'clock is about the hour from two to three.
    first, last = begin + HOUR, end
    measured = {}
    for _, values in _ask(api, MEASURED, first, last):
        measured = values
    rows: dict[tuple, dict[str, float]] = defaultdict(lambda: dict.fromkeys(QUERIES, 0.0))
    for column, (query, unit) in QUERIES.items():
        for labels, values in _ask(api, query, first, last):
            place = find(labels.get("namespace", ""), labels.get("name", ""))
            if place:
                for at, value in values.items():
                    rows[place, at - HOUR][column] += value / unit
    hours = [first + n * HOUR for n in range(int((last - first) / HOUR) + 1)]
    with Session(get_engine()) as session, session.begin():
        session.execute(insert(UsageHour).on_conflict_do_nothing(), [
            {"hour": at - HOUR, "measured": min(measured.get(at, 0), 1)}
            for at in hours])  # fmt: skip
        if rows:
            session.execute(insert(Usage).on_conflict_do_nothing(), [
                {"service_environment_id": place, "hour": hour, **values}
                for (place, hour), values in rows.items()])  # fmt: skip
    return len(hours)


# --- Suggestions ---

APP = f'{PLACE},container="app"'
WEEKLY = {
    "memory": f"max by (namespace) (quantile_over_time(0.95, "
              f"container_memory_working_set_bytes{{{APP}}}[7d])) / {2**20}",
    "cpu": "max by (namespace) (quantile_over_time(0.95, (sum by (namespace, pod) "
           f"(rate(container_cpu_usage_seconds_total{{{APP}}}[5m])))[7d:5m])) * 1000",
    "throttled": f"sum by (namespace) (increase(container_cpu_cfs_throttled_periods_total{{{APP}}}"
                 "[1d])) / sum by (namespace) (increase(container_cpu_cfs_periods_total"
                 f"{{{APP}}}[1d]))",
}  # fmt: skip
VISITS = ('sum by (namespace) (label_replace(rate(envoy_cluster_upstream_rq_xx[1h]), "namespace", '
          '"$1", "envoy_cluster_name", "httproute/([^/]+)/.*"))')  # fmt: skip


def facts(api, session: Session, now: datetime) -> dict[str, Facts]:
    seen: dict[str, dict] = defaultdict(dict)
    for name, query in WEEKLY.items():
        for labels, values in _ask(api, query, now, now):
            for value in values.values():
                seen[labels["namespace"]][name] = value
    this_hour = now.replace(minute=0, second=0, microsecond=0)
    since = this_hour - WEEK * HOUR
    visits = {labels.get("namespace"): values
              for labels, values in _ask(api, VISITS, since + HOUR, this_hour)}  # fmt: skip
    # Only hours that were measured well, and in which the service really ran.
    rows = session.execute(
        select(ServiceEnvironment.namespace, Usage.hour)
        .join(Usage, Usage.service_environment_id == ServiceEnvironment.id)
        .join(UsageHour, UsageHour.hour == Usage.hour)
        .where(Usage.hour >= since, UsageHour.measured > 0.9, Usage.memory_used > 0)
    )  # fmt: skip
    ran = defaultdict(list)
    for namespace, hour in rows:
        ran[namespace].append(hour)
    return {
        namespace: Facts(
            hours=len(ran[namespace]), memory_p95_mb=values.get("memory"),
            cpu_p95_m=values.get("cpu"), throttled=values.get("throttled"),
            requests=[visits.get(namespace, {}).get(hour + HOUR, 0) for hour in ran[namespace]],
        )
        for namespace, values in seen.items()
    }  # fmt: skip


def advise(cluster=Cluster, now: datetime | None = None) -> None:
    """Add new suggestions, renew open ones, and close those that no longer apply."""
    now = now or datetime.now(UTC)
    with Session(get_engine()) as session, session.begin():
        with cluster() as api:
            known = facts(api, session, now)
        rows = session.execute(
            select(ServiceEnvironment, Service, Environment.slug)
            .join(Service, Service.id == ServiceEnvironment.service_id)
            .join(Environment, Environment.id == ServiceEnvironment.environment_id)
            .where(ServiceEnvironment.known_good_id.is_not(None))
        ).all()  # fmt: skip
        for place, service, environment in rows:
            if place.namespace not in known:
                continue  # not measured, so nothing is known and nothing changes
            worker = is_worker(session, service)
            good = session.get(Deployment, place.known_good_id)
            values = session.scalar(
                select(ConfigVersion.values)
                .where(ConfigVersion.service_environment_id == place.id)
                .order_by(ConfigVersion.version.desc()).limit(1)
            )  # fmt: skip
            # What runs decides whether something is wrong. The newest settings decide whether
            # somebody already did something about it.
            running = chart.ServiceSettings.model_validate(good.release["settings"])
            newest = chart.merged(environment, worker, values or {})
            before, after = running.model_dump(), newest.model_dump()
            found = {}
            for one in suggestions(known[place.namespace], running, environment=environment,
                                   worker=worker, tier=service.tier):  # fmt: skip
                if not one.changes or any(before[key] == after[key] for key in one.changes):
                    found[one.rule] = one
            _keep(session, place.id, found, now)


def _keep(session: Session, place: uuid.UUID, found: dict, now: datetime) -> None:
    query = select(Recommendation).where(Recommendation.service_environment_id == place)
    still = query.where(Recommendation.status == "open").with_for_update()
    items = {item.rule_id: item for item in session.scalars(still)}
    for rule, item in items.items():
        if rule not in found:
            item.status = "outdated"
    # What somebody turned down stays away for a month.
    declined = set(session.scalars(
        select(Recommendation.rule_id).where(
            Recommendation.service_environment_id == place, Recommendation.status == "dismissed",
            Recommendation.decided_at > now - timedelta(days=30))))  # fmt: skip
    for rule, one in found.items():
        values = {"evidence": one.evidence[:500], "suggestion": one.text, "changes": one.changes}
        if rule in items:
            session.execute(update(Recommendation).where(Recommendation.id == items[rule].id)
                            .values(**values))  # fmt: skip
        elif rule not in declined:
            session.add(Recommendation(id=uuid.uuid7(), service_environment_id=place, rule_id=rule,
                                       **values))  # fmt: skip
