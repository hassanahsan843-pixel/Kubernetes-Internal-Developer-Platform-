"""Reads what is running. The account used here cannot change the cluster.

An unreachable cluster says nothing about the health of a service, so every reader
must keep "unknown" apart from "broken".
"""

import ssl
from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import httpx
from pydantic import BaseModel

from app.core.config import get_settings

SECONDS = 5


class Unreachable(Exception):
    pass


class Workload(BaseModel):
    kind: str
    phase: str  # healthy, progressing or degraded
    message: str
    desired: int
    ready: int
    image: str


class Pod(BaseModel):
    name: str
    node: str | None
    phase: str
    ready: bool
    restarts: int
    problem: str | None
    started_at: datetime | None


class Autoscaler(BaseModel):
    minimum: int
    maximum: int
    current: int
    desired: int
    cpu_percent: int | None
    cpu_target: int | None


class Quota(BaseModel):
    resource: str
    used: str
    limit: str


class Event(BaseModel):
    at: datetime | None
    reason: str
    about: str
    message: str
    count: int


class Sync(BaseModel):
    status: str
    health: str
    revision: str


class Resources(BaseModel):
    state: str  # running, not_deployed or unknown
    observed_at: datetime
    namespace: str
    workload: Workload | None = None
    pods: list[Pod] = []
    autoscaler: Autoscaler | None = None
    quotas: list[Quota] = []
    warnings: list[Event] = []
    sync: Sync | None = None


class Cluster:
    def __init__(self, transport: httpx.BaseTransport | None = None, token: str | None = None):
        settings = get_settings()
        if not settings.cluster_url:
            raise Unreachable("The platform is not connected to a cluster.")
        verify = True
        if transport is None:
            verify = ssl.create_default_context(cadata=b64decode(settings.cluster_ca).decode())
        token = token or settings.cluster_token.get_secret_value()
        self.http = httpx.Client(
            base_url=settings.cluster_url, verify=verify, timeout=SECONDS, transport=transport,
            headers={"Authorization": f"Bearer {token}"},
        )  # fmt: skip

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.http.close()

    def get(self, path: str, **params) -> dict | None:
        try:
            # The certificate names localhost, not the address containers use.
            extra = {"sni_hostname": get_settings().cluster_name}
            reply = self.http.get(path, params=params, extensions=extra)
            if reply.status_code == 404:
                return None
            reply.raise_for_status()
            return reply.json()
        except (httpx.HTTPError, ValueError) as error:
            raise Unreachable("The cluster did not answer.") from error

    def delete(self, path: str) -> None:
        """Works only with the runner's token. The platform's own account is refused."""
        try:
            extra = {"sni_hostname": get_settings().cluster_name}
            reply = self.http.delete(path, extensions=extra)
            if reply.status_code != 404:
                reply.raise_for_status()
        except httpx.HTTPError as error:
            raise Unreachable("The cluster did not answer.") from error


def _time(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def look(service: str, environment: str, cluster=Cluster) -> Resources:
    """Everything about one service in one environment, read at the same moment."""
    namespace = f"{service}-{environment}"
    now = datetime.now(UTC)
    empty = Resources(state="not_deployed", observed_at=now, namespace=namespace)
    apps, argo = "/apis/apps/v1", "/apis/argoproj.io/v1alpha1"
    inside = f"namespaces/{namespace}"
    try:
        with cluster() as api:
            found = api.get(f"/api/v1/{inside}")
            # The label proves the namespace belongs to this service and not to something else.
            labels = found["metadata"].get("labels", {}) if found else {}
            if labels.get("idp/service") != service:
                return empty
            scale = "/apis/autoscaling/v2"
            paths = {
                "rollout": (f"{argo}/{inside}/rollouts/{service}", {}),
                "deployment": (f"{apps}/{inside}/deployments/{service}", {}),
                "pods": (f"/api/v1/{inside}/pods", {"labelSelector": f"app={service}"}),
                "scaler": (f"{scale}/{inside}/horizontalpodautoscalers/{service}", {}),
                "quota": (f"/api/v1/{inside}/resourcequotas/environment", {}),
                "events": (f"/api/v1/{inside}/events", {"fieldSelector": "type=Warning"}),
                "sync": (f"{argo}/namespaces/argocd/applications/{namespace}", {}),
            }
            with ThreadPoolExecutor(4) as pool:
                jobs = {name: pool.submit(api.get, p, **q) for name, (p, q) in paths.items()}
                seen = {name: job.result() for name, job in jobs.items()}
    except Unreachable:
        return empty.model_copy(update={"state": "unknown"})
    workload = seen["rollout"] or seen["deployment"]
    if not workload:
        return empty.model_copy(update={"quotas": _quotas(seen["quota"])})
    return Resources(
        state="running", observed_at=now, namespace=namespace,
        workload=_workload(workload, "Rollout" if seen["rollout"] else "Deployment"),
        pods=[_pod(p) for p in seen["pods"]["items"]],
        autoscaler=_scaler(seen["scaler"]),
        quotas=_quotas(seen["quota"]),
        warnings=_events(seen["events"]["items"]),
        sync=_sync(seen["sync"]),
    )  # fmt: skip


def _workload(item: dict, kind: str) -> Workload:
    spec, status = item["spec"], item.get("status", {})
    if kind == "Rollout":
        phase = {"Healthy": "healthy", "Degraded": "degraded"}.get(status.get("phase"))
        message = status.get("message", "")
    else:
        conditions = {c["type"]: c for c in status.get("conditions", [])}
        failed = conditions.get("Progressing", {}).get("status") == "False"
        settled = (
            status.get("observedGeneration") == item["metadata"].get("generation")
            and status.get("updatedReplicas", 0) == spec.get("replicas", 1)
            and status.get("availableReplicas", 0) == spec.get("replicas", 1)
        )
        phase = "degraded" if failed else "healthy" if settled else None
        message = conditions.get("Progressing", {}).get("message", "") if failed else ""
    return Workload(
        kind=kind, phase=phase or "progressing", message=message, desired=spec.get("replicas", 1),
        ready=status.get("readyReplicas", 0),
        image=spec["template"]["spec"]["containers"][0]["image"],
    )  # fmt: skip


def _pod(item: dict) -> Pod:
    status = item.get("status", {})
    containers = status.get("containerStatuses", [])
    problems = []
    for container in containers:
        waiting = container.get("state", {}).get("waiting") or {}
        ended = container.get("lastState", {}).get("terminated") or {}
        if waiting.get("reason") not in (None, "ContainerCreating", "PodInitializing"):
            problems.append(waiting["reason"])
        elif ended:
            problems.append(f"Last stop: {ended.get('reason', 'unknown')}")
    for condition in status.get("conditions", []):
        if condition["type"] == "PodScheduled" and condition["status"] == "False":
            problems.append(condition.get("message", "Cannot be scheduled"))
    leaving = "deletionTimestamp" in item["metadata"]
    return Pod(
        name=item["metadata"]["name"], node=item["spec"].get("nodeName"),
        phase="Stopping" if leaving else status.get("phase", "Unknown"),
        ready=bool(containers) and all(c["ready"] for c in containers) and not leaving,
        restarts=sum(c["restartCount"] for c in containers),
        problem="; ".join(problems) or None, started_at=_time(status.get("startTime")),
    )  # fmt: skip


def _scaler(item: dict | None) -> Autoscaler | None:
    if not item:
        return None
    spec, status = item["spec"], item.get("status", {})

    def cpu(metrics, field):
        for metric in metrics or []:
            if (metric.get("resource") or {}).get("name") == "cpu":
                return metric["resource"][field].get("averageUtilization")
        return None

    return Autoscaler(
        minimum=spec.get("minReplicas", 1), maximum=spec["maxReplicas"],
        current=status.get("currentReplicas", 0), desired=status.get("desiredReplicas", 0),
        cpu_percent=cpu(status.get("currentMetrics"), "current"),
        cpu_target=cpu(spec.get("metrics"), "target"),
    )  # fmt: skip


def _quotas(item: dict | None) -> list[Quota]:
    status = (item or {}).get("status", {})
    used = status.get("used", {})
    return [
        Quota(resource=name, used=used.get(name, "0"), limit=limit)
        for name, limit in sorted(status.get("hard", {}).items())
    ]


def _events(items: list[dict]) -> list[Event]:
    events = [
        Event(
            at=_time(i.get("lastTimestamp") or i.get("eventTime")
                     or i["metadata"].get("creationTimestamp")),
            reason=i.get("reason") or "", message=(i.get("message") or "")[:500],
            about=f"{i['involvedObject'].get('kind')} {i['involvedObject'].get('name')}",
            count=(i.get("series") or {}).get("count") or i.get("count") or 1,
        )
        for i in items
    ]  # fmt: skip
    oldest = datetime.min.replace(tzinfo=UTC)
    return sorted(events, key=lambda e: e.at or oldest, reverse=True)[:20]


def _sync(item: dict | None) -> Sync | None:
    if not item:
        return None
    status = item.get("status", {})
    sync, health = status.get("sync", {}), status.get("health", {})
    return Sync(status=sync.get("status", "Unknown"), health=health.get("status", "Unknown"),
                revision=str(sync.get("revision", ""))[:40])  # fmt: skip
