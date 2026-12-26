"""Asks Prometheus, Loki and Tempo about one service, through the cluster's own API.

Nothing here decides who may see what: callers pass only namespaces that they checked.
What a caller typed never becomes part of a query without being escaped.
"""

import json
import re
import time
from base64 import b64decode
from datetime import UTC, datetime

from pydantic import BaseModel

from app.environments.cluster import Cluster, Unreachable

PROXY = "/api/v1/namespaces/monitoring/services"
PROMETHEUS = f"{PROXY}/prometheus-operated:9090/proxy/api/v1"
LOKI = f"{PROXY}/loki:3100/proxy/loki/api/v1/query_range"
TEMPO = f"{PROXY}/tempo:3200/proxy/api"
POINTS, MAX_LINE, MAX_SPANS = 120, 8000, 1000
LEVELS = {
    "error": "error|critical|fatal",
    "warning": "warn|warning|error|critical|fatal",
}


class Numbers(BaseModel):
    """Every list has one entry per time. An empty entry means that nothing was measured."""

    step: int
    window: int  # seconds that each value looks back
    times: list[int]
    rate: list[float | None]
    errors: list[float | None]  # share of requests, 0 to 1
    p95: list[float | None]  # seconds
    memory: list[float | None]  # share of the limit, 0 to 1


class Overview(BaseModel):
    rate: float | None = None
    errors: float | None = None
    p95: float | None = None


class Line(BaseModel):
    id: str
    at: datetime
    level: str
    message: str
    exception: str | None = None
    trace_id: str | None = None
    version: str | None = None
    pod: str | None = None


class TraceSummary(BaseModel):
    trace_id: str
    at: datetime
    name: str
    seconds: float
    failed: bool


class Span(BaseModel):
    id: str
    parent: str | None
    name: str
    service: str | None
    namespace: str | None
    offset: float  # seconds after the start of the trace
    seconds: float
    failed: bool
    message: str = ""
    attributes: dict[str, str] = {}
    hidden: bool = False


def _expressions(selector: str, by: str, window: int) -> dict[str, str]:
    """Web services count requests, workers count units of work. A service has one of the two."""
    web, work = "http_requests_total", "worker_runs_total"

    def rate(name: str, extra: str = "") -> str:
        return f"sum{by} (rate({name}{{{selector}{extra}}}[{window}s]))"

    total = f"({rate(web)} or {rate(work)})"
    bad = f"""({rate(web, ',code=~"5.."')} or {rate(work, ',result="error"')} or 0 * {total})"""
    groups = by.replace(")", ", le)") if by else " by (le)"
    buckets = " or ".join(
        f"sum{groups} (rate({name}_bucket{{{selector}}}[{window}s]))"
        for name in ("http_request_duration_seconds", "worker_run_duration_seconds")
    )
    return {"rate": total, "errors": f"{bad} / {total}",
            "p95": f"histogram_quantile(0.95, {buckets})"}  # fmt: skip


def _found(reply: dict | None) -> list[dict]:
    if reply is None:
        raise Unreachable("Monitoring is not running.")
    return reply["data"]["result"]


def _number(text: str) -> float | None:
    value = float(text)
    return value if abs(value) < float("inf") else None  # also refuses "not a number"


def numbers(namespace: str, service: str, minutes: int, cluster=Cluster) -> Numbers:
    step = max(15, minutes * 60 // POINTS)
    window = max(60, step)
    end = int(time.time()) // step * step
    times = [end - step * back for back in range(minutes * 60 // step, -1, -1)]
    place = {t: i for i, t in enumerate(times)}
    queries = _expressions(f'namespace="{namespace}",app="{service}"', "", window)
    pod = f'namespace="{namespace}",container="app"'
    queries["memory"] = (
        f"max(container_memory_working_set_bytes{{{pod}}} / on (namespace, pod) "
        f'kube_pod_container_resource_limits{{{pod},resource="memory"}})'
    )
    result = {}
    with cluster() as api:
        for name, query in queries.items():
            values: list[float | None] = [None] * len(times)
            reply = api.get(f"{PROMETHEUS}/query_range", query=query, start=times[0], end=end,
                            step=step)  # fmt: skip
            for series in _found(reply)[:1]:
                for at, value in series["values"]:
                    if (index := place.get(int(at))) is not None:
                        values[index] = _number(value)
            result[name] = values
    return Numbers(step=step, window=window, times=times, **result)


def overview(environment: str, cluster=Cluster) -> dict[str, Overview]:
    """One value per namespace for all services. The caller keeps only those it may show."""
    seen: dict[str, dict] = {}
    queries = _expressions(f'namespace=~".+-{environment}"', " by (namespace)", 120)
    with cluster() as api:
        for name, query in queries.items():
            for item in _found(api.get(f"{PROMETHEUS}/query", query=query)):
                seen.setdefault(item["metric"].get("namespace", ""), {})[name] = _number(
                    item["value"][1]
                )
    return {namespace: Overview(**values) for namespace, values in seen.items()}


def not_measured(cluster=Cluster) -> list[str]:
    """Parts of the platform and the cluster that have given no numbers for minutes."""
    query = 'ALERTS{alertname="NotMeasured",alertstate="firing"}'
    with cluster() as api:
        found = _found(api.get(f"{PROMETHEUS}/query", query=query))
    return sorted({item["metric"].get("app") or item["metric"].get("job", "?") for item in found})


def platform_alerts(cluster=Cluster) -> list[str]:
    """What is wrong with the platform itself, in the words of its alerts."""
    with cluster() as api:
        reply = api.get(f"{PROMETHEUS}/rules", type="alert")
    if reply is None:
        raise Unreachable("Monitoring is not running.")
    return sorted({
        alert["annotations"]["summary"]
        for group in reply["data"]["groups"] for rule in group["rules"]
        for alert in rule.get("alerts") or []
        if alert["state"] == "firing" and alert["labels"].get("scope") == "platform"
    })  # fmt: skip


# --- Logs ---


def logs(namespaces: list[str], start: datetime, end: datetime, *, search: str = "",
         level: str = "", trace_id: str = "", limit: int = 200, cluster=Cluster,
         ) -> list[Line]:  # fmt: skip
    """The newest lines of the services in these namespaces, newest first."""
    names = "|".join(re.escape(name) for name in namespaces)
    selector = f'namespace=~{json.dumps(names)},container="app"'
    if level:
        selector += f',level=~"{LEVELS[level]}"'
    query = f"{{{selector}}}"
    if search:
        query += " |~ " + json.dumps("(?i)" + re.escape(search), ensure_ascii=False)
    if trace_id:
        query += f" | trace_id={json.dumps(trace_id)}"
    with cluster() as api:
        reply = api.get(LOKI, query=query, start=_nanoseconds(start), end=_nanoseconds(end),
                        limit=limit, direction="backward")  # fmt: skip
    lines = [
        _line(int(value[0]), value[1], stream["stream"], number)
        for stream in _found(reply)
        for number, value in enumerate(stream["values"])
    ]
    return sorted(lines, key=lambda line: line.id, reverse=True)[:limit]


def _nanoseconds(moment: datetime) -> int:
    return int(moment.timestamp() * 1_000_000) * 1000


def _line(at: int, text: str, labels: dict[str, str], number: int) -> Line:
    try:
        entry = json.loads(text)
    except ValueError:
        entry = None
    if not isinstance(entry, dict) or "message" not in entry:
        entry = {"message": text}  # not every program writes JSON
    exception = entry.get("exception")
    return Line(
        id=f"{at}-{labels.get('pod', '')}-{number:04}", at=datetime.fromtimestamp(at / 1e9, UTC),
        level=str(entry.get("level") or labels.get("level") or "").lower(),
        message=str(entry["message"])[:MAX_LINE],
        exception=str(exception)[-MAX_LINE:] if exception else None,
        trace_id=labels.get("trace_id") or None, version=labels.get("version") or None,
        pod=labels.get("pod"),
    )  # fmt: skip


# --- Traces ---


def _plain(value: dict) -> str:
    """OTLP wraps each value in an object that names its type."""
    return str(next(iter(value.values()), "")) if value else ""


def _attributes(items: list[dict] | None) -> dict[str, str]:
    return {item["key"]: _plain(item.get("value") or {})[:1000] for item in items or []}


def _hex(identifier: str) -> str:
    """Tempo writes IDs as base64 or as hexadecimal, depending on the address asked."""
    if not identifier or re.fullmatch(r"[0-9a-f]{16}|[0-9a-f]{32}", identifier):
        return identifier
    return b64decode(identifier).hex()


def traces(namespace: str, start: datetime, end: datetime, *, failed: bool, limit: int = 50,
           cluster=Cluster) -> list[TraceSummary]:  # fmt: skip
    only = " && status = error" if failed else ""
    query = (f"{{ resource.k8s.namespace.name = {json.dumps(namespace)}{only} }}"
             " | select(name, status)")  # fmt: skip
    with cluster() as api:
        # Whole seconds, and never an empty period.
        reply = api.get(f"{TEMPO}/search", q=query, start=int(start.timestamp()),
                        end=int(end.timestamp()) + 1, limit=limit, spss=10)  # fmt: skip
    if reply is None:
        raise Unreachable("Tracing is not running.")
    found = []
    for item in reply.get("traces") or []:
        sets = item.get("spanSets") or [item.get("spanSet") or {}]
        spans = [span for group in sets for span in group.get("spans") or []]
        if not spans:
            continue
        # What this service did. The whole trace may begin in another team's service.
        first = min(spans, key=lambda s: int(s["startTimeUnixNano"]))
        states = [_attributes(span.get("attributes")).get("status") for span in spans]
        found.append(TraceSummary(
            trace_id=item["traceID"].zfill(32),
            at=datetime.fromtimestamp(int(first["startTimeUnixNano"]) / 1e9, UTC),
            name=first.get("name") or _attributes(first.get("attributes")).get("name") or "Work",
            seconds=int(first.get("durationNanos", 0)) / 1e9, failed=failed or "error" in states,
        ))  # fmt: skip
    return sorted(found, key=lambda t: t.at, reverse=True)


def trace(trace_id: str, visible: set[str], cluster=Cluster) -> tuple[datetime, list[Span]] | None:
    """All spans of a trace. Those of services outside `visible` keep only their timing."""
    with cluster() as api:
        reply = api.get(f"{TEMPO}/v2/traces/{trace_id}")
    groups = ((reply or {}).get("trace") or {}).get("resourceSpans") or []
    raw = []
    for group in groups:
        resource = _attributes((group.get("resource") or {}).get("attributes"))
        for scope in group.get("scopeSpans") or []:
            raw += [(resource, span) for span in scope.get("spans") or []]
    if not raw:
        return None
    raw.sort(key=lambda pair: int(pair[1]["startTimeUnixNano"]))
    zero = int(raw[0][1]["startTimeUnixNano"])
    return (datetime.fromtimestamp(zero / 1e9, UTC),
            [_span(r, s, zero, visible) for r, s in raw[:MAX_SPANS]])  # fmt: skip


def _span(resource: dict[str, str], item: dict, zero: int, visible: set[str]) -> Span:
    start, end = int(item["startTimeUnixNano"]), int(item["endTimeUnixNano"])
    status = item.get("status") or {}
    namespace = resource.get("k8s.namespace.name", "")
    span = Span(
        id=_hex(item["spanId"]), parent=_hex(item.get("parentSpanId", "")) or None,
        name="Hidden service", service=None, namespace=None, offset=(start - zero) / 1e9,
        seconds=(end - start) / 1e9, failed=status.get("code") in (2, "STATUS_CODE_ERROR"),
        hidden=True,
    )  # fmt: skip
    if namespace not in visible:
        return span
    message = status.get("message", "")
    for event in item.get("events") or []:
        details = _attributes(event.get("attributes"))
        if event.get("name") == "exception":
            message = f"{details.get('exception.type')}: {details.get('exception.message')}"
    return span.model_copy(update={
        "name": item.get("name", ""), "service": resource.get("service.name"),
        "namespace": namespace, "message": message[:1000], "hidden": False,
        "attributes": _attributes(item.get("attributes")),
    })  # fmt: skip
