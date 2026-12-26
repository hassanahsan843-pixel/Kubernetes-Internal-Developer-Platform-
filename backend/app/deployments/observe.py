"""Reads what the cluster has done with a release, and judges it by real requests.

Only facts that belong to this exact release count. What is left over from the one
before it is never mistaken for a result.
"""

import json
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal

import httpx

from app.core.config import get_settings
from app.environments.cluster import Cluster, Unreachable

PROMETHEUS = "/api/v1/namespaces/monitoring/services/prometheus-operated:9090/proxy/api/v1/query"
MIN_REQUESTS = 20
NOT_FETCHED = ("ErrImagePull", "ImagePullBackOff", "RegistryUnavailable")
AWAY = {"stage": "Monitoring", "name": "monitoring answers", "result": "unknown", "value": None}
NO_IMAGE = {"stage": "Start", "name": "image fetched", "result": "unknown", "value": None}
CONTROLLER_GRACE = 15  # it should act first, because it also names the cause
CLIENTS, REQUESTS_SECONDS, SCRAPE_SECONDS = 4, 30, 7


@dataclass
class Seen:
    phase: Literal["unseen", "syncing", "progressing", "held", "healthy", "failed"]
    message: str
    gates: list[dict] = field(default_factory=list)


def _text(item: dict, *path) -> str:
    for part in path:
        item = (item or {}).get(part) or {}
    return item if isinstance(item, str) else ""


def blind(gates: list[dict]) -> bool:
    """Whether data is missing because monitoring is away, and not because of the release."""
    return AWAY in gates


def _measured(api) -> bool:
    """Whether Prometheus answers and still sees the cluster."""
    try:
        return bool(api.get(PROMETHEUS, query="count(kube_pod_info)")["data"]["result"])
    except Unreachable, KeyError, TypeError:
        return False


def _fetched(pods: list[dict]) -> bool:
    waiting = [(c.get("state") or {}).get("waiting") or {}
               for p in pods for c in p.get("status", {}).get("containerStatuses", [])]  # fmt: skip
    return not any(item.get("reason") in NOT_FETCHED for item in waiting)


def look(service: str, namespace: str, release: str, since: datetime, cluster=Cluster) -> Seen:
    """What the cluster says about this release. What it noted before `since` is about another."""
    argo = "/apis/argoproj.io/v1alpha1"
    with cluster() as api:
        app = api.get(f"{argo}/namespaces/argocd/applications/{namespace}")
        if not app or release not in _text(app, "spec", "source", "helm", "values"):
            return Seen("unseen", "Waiting for Argo CD to read the change")
        workload = api.get(f"{argo}/namespaces/{namespace}/rollouts/{service}")
        rollout = bool(workload)
        workload = workload or api.get(
            f"/apis/apps/v1/namespaces/{namespace}/deployments/{service}"
        )
        labels = workload["spec"]["template"]["metadata"].get("labels", {}) if workload else {}
        if labels.get("idp/release") != release:
            return _syncing(app, release)
        seen = _rollout(workload) if rollout else _deployment(workload, since)
        if rollout:
            selector = {"labelSelector": f"rollouts-pod-template-hash="
                        f"{workload.get('status', {}).get('currentPodHash', 'none')}"}  # fmt: skip
            runs = api.get(f"{argo}/namespaces/{namespace}/analysisruns", **selector)
            seen.gates = analysis(runs["items"] if runs else [])
            if seen.phase == "progressing" and any(g["result"] == "unknown" for g in seen.gates):
                seen.message = "Held: too few numbers to judge the new version yet"
            missing = any(g["result"] == "unknown" for g in seen.gates) or seen.phase == "held"
            if missing and not _measured(api):
                seen.gates.append(AWAY)
        if seen.phase in ("progressing", "failed"):
            pods = api.get(f"/api/v1/namespaces/{namespace}/pods",
                           labelSelector=f"idp/release={release}")  # fmt: skip
            if not _fetched((pods or {}).get("items", [])):
                seen.gates.append(NO_IMAGE)
                if seen.phase == "progressing":
                    seen.message = "The registry does not hand out the image yet"
    if seen.phase == "healthy":
        status = app.get("status", {})
        state = _text(status, "sync", "status"), _text(status, "health", "status")
        if state != ("Synced", "Healthy"):
            return Seen("progressing", f"Argo CD reports {state[0]}, {state[1]}", seen.gates)
    return seen


def _syncing(app: dict, release: str) -> Seen:
    status = app.get("status", {})
    operation = status.get("operationState") or {}
    tried = json.dumps(operation.get("syncResult") or {})
    if operation.get("phase") in ("Failed", "Error") and release in tried:
        return Seen("failed", f"Argo CD could not apply it: {operation.get('message', '')}"[:500])
    compared = _text(status, "sync", "comparedTo", "source", "helm", "values")
    for condition in status.get("conditions") or []:
        if condition["type"] in ("ComparisonError", "InvalidSpecError") and release in compared:
            return Seen("failed", f"Argo CD could not read it: {condition['message']}"[:500])
    return Seen("syncing", "Argo CD is applying the change")


def _rollout(item: dict) -> Seen:
    status = item.get("status", {})
    if str(status.get("observedGeneration")) != str(item["metadata"].get("generation")):
        return Seen("syncing", "Waiting for the rollout controller")
    phase, message = status.get("phase", ""), str(status.get("message", ""))[:500]
    if status.get("abort") or phase == "Degraded":
        return Seen("failed", message or "The rollout stopped")
    reasons = [pause.get("reason", "") for pause in status.get("pauseConditions") or []]
    if "InconclusiveAnalysisRun" in reasons:
        return Seen("held", "Paused: too little data to judge the new version")
    current = status.get("currentPodHash")
    if phase == "Healthy" and current and status.get("stableRS") == current:
        return Seen("healthy", "All traffic is on this version")
    if _overdue(item):
        return Seen("failed", "The new pods did not become ready in time")
    weights = (status.get("canary") or {}).get("weights") or {}
    share = (weights.get("canary") or {}).get("weight")
    if share is not None:
        return Seen("progressing", f"{share}% of traffic is on the new version")
    return Seen("progressing", message or "Starting the new version")


def _overdue(item: dict) -> bool:
    """Whether a rollout passed its deadline and its controller did nothing about it.

    Argo Rollouts 1.11 stops enforcing the deadline while an earlier, stopped release still
    carries a scale-down mark, and those marks stay for good.
    """
    spec, status = item["spec"], item["status"]
    steps = (spec.get("strategy", {}).get("canary") or {}).get("steps") or []
    index = status.get("currentStepIndex") or 0
    if status.get("pauseConditions") or (index < len(steps) and "setWeight" not in steps[index]):
        return False  # waiting is part of these steps
    if status.get("availableReplicas", 0) >= status.get("replicas", 0):
        return False
    for condition in status.get("conditions") or []:
        if condition["type"] == "Progressing":
            limit = timedelta(seconds=spec.get("progressDeadlineSeconds", 600) + CONTROLLER_GRACE)
            return datetime.fromisoformat(condition["lastUpdateTime"]) + limit < datetime.now(UTC)
    return False


def _deployment(item: dict, since: datetime) -> Seen:
    spec, status = item["spec"], item.get("status", {})
    if status.get("observedGeneration", 0) < item["metadata"].get("generation", 0):
        return Seen("syncing", "Waiting for Kubernetes")
    for condition in status.get("conditions", []):
        if condition["type"] == "Progressing" and condition["status"] == "False":
            # Kubernetes keeps this mark of a failed version until the next one makes progress.
            if datetime.fromisoformat(condition["lastUpdateTime"]) >= since:
                return Seen("failed", "The new pods did not become ready in time")
    want = spec.get("replicas", 1)
    counts = [status.get(k, 0) for k in ("updatedReplicas", "availableReplicas", "replicas")]
    if counts == [want] * 3:
        return Seen("healthy", "All pods run this version")
    return Seen("progressing", f"{counts[0]} of {want} pods started, {counts[1]} available")


def analysis(runs: list[dict]) -> list[dict]:
    """The checks Argo Rollouts made, one entry per check and step."""
    gates = []
    for number, run in enumerate(
        sorted(runs, key=lambda r: r["metadata"].get("creationTimestamp", "")), start=1
    ):
        for metric in (run.get("status") or {}).get("metricResults") or []:
            measured = [m for m in metric.get("measurements") or [] if m.get("value")]
            result = {"Successful": "pass", "Failed": "fail", "Running": "running"}.get(
                metric.get("phase"), "unknown"
            )
            if result == "running" and metric.get("consecutiveError", 0) >= 3:
                result = "unknown"
            gates.append({"stage": f"Step {number}", "name": metric["name"], "result": result,
                          "value": measured[-1]["value"].strip("[]")[:12]
                          if measured else None})  # fmt: skip
    return gates


# --- The platform's own check, for every strategy ---


def verify(namespace: str, service: str, release: str, values: dict, cluster=Cluster,
           send=None) -> list[dict]:  # fmt: skip
    """Send real requests through the gateway, then ask Prometheus about this release."""
    gates = []
    if values["workload"] == "web":
        gates += (send or request)(values)
        time.sleep(SCRAPE_SECONDS if send is None else 0)
    labels = f'namespace="{namespace}",app="{service}",idp_release="{release}"'
    with cluster() as api:
        pods = api.get(f"/api/v1/namespaces/{namespace}/pods",
                       labelSelector=f"idp/release={release}")["items"]  # fmt: skip
        alive = [p for p in pods if "deletionTimestamp" not in p["metadata"]]
        containers = [c for p in alive for c in p["status"].get("containerStatuses", [])]
        ready = sum(c["ready"] for c in containers)
        gates.append(_gate("pods ready", ready, len(alive), ready == len(alive) > 0))
        restarts = sum(c["restartCount"] for c in containers)
        gates.append(_gate("restarts", restarts, 0, restarts == 0))

        def ask(query: str) -> float | None:
            try:
                found = api.get(PROMETHEUS, query=query)["data"]["result"]
                value = float(found[0]["value"][1]) if found else None
            except Unreachable, KeyError, TypeError, ValueError:
                return None  # monitoring being down says nothing about the release
            return None if value is None or value != value else value  # noqa: PLR0124

        if values["workload"] == "web":
            count = f"sum(increase(http_requests_total{{{labels}}}[1m]))"
            enough = f"and on() ({count} >= {MIN_REQUESTS})"
            errors = f'sum(rate(http_requests_total{{{labels},code=~"5.."}}[1m]))'
            rate = f"sum(rate(http_requests_total{{{labels}}}[1m]))"
            buckets = f"rate(http_request_duration_seconds_bucket{{{labels}}}[1m])"
            most, slowest = values["gate"]["maxErrorRate"], values["gate"]["maxP95Seconds"]
            found = ask(f"({errors} or vector(0)) / {rate} {enough}")
            gates.append(_gate("error rate", found, most, found is not None and found < most))
            found = ask(f"histogram_quantile(0.95, sum by (le) ({buckets})) {enough}")
            gates.append(_gate("p95 seconds", found, slowest,
                               found is not None and found < slowest))  # fmt: skip
        names = "|".join(p["metadata"]["name"] for p in alive)
        pod = f'namespace="{namespace}",container="app",pod=~"{names}"'
        limit = f'kube_pod_container_resource_limits{{{pod},resource="memory"}}'
        used = f"container_memory_working_set_bytes{{{pod}}}"
        found = ask(f"max(max by (pod) ({used}) / on (pod) max by (pod) ({limit}))")
        gates.append(_gate("memory used", found, 0.9, found is not None and found < 0.9))
        if any(gate["result"] == "unknown" for gate in gates) and not _measured(api):
            gates.append(AWAY)
    return gates


def _gate(name: str, value: float | None, limit: float, passed: bool) -> dict:
    result = "unknown" if value is None else "pass" if passed else "fail"
    return {"stage": "Final check", "name": name, "result": result, "limit": limit,
            "value": None if value is None else round(value, 4)}  # fmt: skip


def request(values: dict, seconds: float = REQUESTS_SECONDS) -> list[dict]:
    """The same path a visitor takes, so a fault between gateway and service shows too."""
    settings = get_settings()
    expect, path = values["check"]["expect"], values["check"]["path"]
    gateway = settings.gateway_url.replace("{host}", values["hostname"])
    answers: list[tuple[float, bool, str]] = []
    end = time.monotonic() + seconds

    def client() -> None:
        with httpx.Client(base_url=gateway, timeout=10) as http:
            while time.monotonic() < end:
                try:
                    reply = http.get(path, headers={"Host": values["hostname"]})
                    code = reply.status_code
                    good = str(code) == expect if expect else code < 500
                    version = reply.headers.get("x-app-version", "")
                except httpx.HTTPError:
                    good, version = False, ""
                answers.append((time.monotonic(), good, version))
                time.sleep(0.4)

    threads = [threading.Thread(target=client, daemon=True) for _ in range(CLIENTS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    bad = sum(not good for _, good, _ in answers) / len(answers)
    # The last answers show where traffic ended up. Services may leave the header out.
    last = [version for _, _, version in sorted(answers)[-10:] if version]
    current = all(version == values["version"] for version in last)
    return [_gate("failed requests", bad, 0.05, bad <= 0.05),
            _gate("answers from another version", 0 if current else 1, 0, current)]  # fmt: skip
