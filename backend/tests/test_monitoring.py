import base64
import json
import time
import uuid
from datetime import UTC, datetime, timedelta
from functools import partial

import httpx
import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy import select

from app.applications.models import Service
from app.core import telemetry
from app.core.config import get_settings
from app.deployments.models import ServiceEnvironment
from app.environments import cluster
from app.environments.models import Environment
from app.monitoring import router, sources
from tests.conftest import key, unique

TRACE = "0af7651916cd43dd8448eb211c80319c"
NOW = datetime.now(UTC)


class Monitoring:
    """Answers like Prometheus, Loki and Tempo behind the cluster's API."""

    def __init__(self):
        self.asked, self.down, self.streams, self.spans = [], set(), [], []
        self.series, self.found = {}, []

    def client(self):
        return cluster.Cluster(httpx.MockTransport(self.handle))

    def handle(self, request):
        path, query = request.url.path, dict(request.url.params)
        self.asked.append((path, query))
        if any(name in path for name in self.down):
            return httpx.Response(503)
        if path == sources.LOKI:
            return self._result(self.streams)
        if path.startswith(sources.PROMETHEUS):
            return self._result(self.series.get(path.rsplit("/", 1)[1], []))
        if path.endswith("/search"):
            return httpx.Response(200, json={"traces": self.found})
        if not self.spans:
            return httpx.Response(404)
        return httpx.Response(200, json={"trace": {"resourceSpans": self.spans}})

    @staticmethod
    def _result(items):
        return httpx.Response(200, json={"data": {"result": items}})


def attributes(**values):
    return [{"key": k.replace("__", "."), "value": {"stringValue": v}} for k, v in values.items()]


def span(namespace, name, number, *, parent=None, failed=False):
    def identifier(n):
        return base64.b64encode(n.to_bytes(8)).decode()

    start = int(NOW.timestamp() * 1e9) + number * 1_000_000
    item = {"spanId": identifier(number), "name": name, "startTimeUnixNano": str(start),
            "endTimeUnixNano": str(start + 5_000_000),
            "attributes": attributes(note=f"from {namespace}")}  # fmt: skip
    if parent:
        item["parentSpanId"] = identifier(parent)
    if failed:
        item["status"] = {"code": "STATUS_CODE_ERROR"}
        item["events"] = [{"name": "exception", "attributes": attributes(
            exception__type="ValueError", exception__message="no stock")}]  # fmt: skip
    resource = {"attributes": attributes(k8s__namespace__name=namespace, service__name=namespace)}
    return {"resource": resource, "scopeSpans": [{"spans": [item]}]}


@pytest.fixture
def fake(monkeypatch):
    settings, fake = get_settings(), Monitoring()
    monkeypatch.setattr(settings, "cluster_url", "https://cluster.invalid")
    for name in (
        "numbers",
        "overview",
        "not_measured",
        "platform_alerts",
        "logs",
        "traces",
        "trace",
    ):
        real = getattr(sources, name)
        monkeypatch.setattr(router.sources, name,
                            partial(real, cluster=fake.client))  # fmt: skip
    return fake


@pytest.fixture
def deployed(db, register):
    """A registered service that has a place in the development environment."""

    def make():
        mine = register()
        slug = unique("svc")
        url = f"/api/v1/applications/{mine.app['id']}/services"
        reply = mine.owner.http.post(url, json={"slug": slug, "runtime": "python"}, headers=key())
        assert reply.status_code == 201, reply.text
        service = db.scalar(select(Service).where(Service.slug == slug))
        environment = db.scalar(select(Environment).where(Environment.slug == "dev"))
        db.add(ServiceEnvironment(service_id=service.id, environment_id=environment.id,
                                  namespace=f"{slug}-dev"))  # fmt: skip
        db.commit()
        mine.slug, mine.url = slug, f"/api/v1/services/{service.id}/environments/dev"
        return mine

    return make


def test_the_list_shows_only_own_services_and_admits_missing_numbers(fake, deployed):
    mine, other = deployed(), deployed()
    fake.series["query"] = [
        {"metric": {"namespace": f"{other.slug}-dev"}, "value": [0, "3"]},
    ]
    listed = mine.owner.http.get("/api/v1/monitoring?environment=dev").json()
    assert [(row["service"], row["rate"], row["errors"]) for row in listed] == [
        (mine.slug, None, None)
    ]
    theirs = other.owner.http.get("/api/v1/monitoring?environment=dev").json()
    assert [(row["service"], row["rate"]) for row in theirs] == [(other.slug, 3)]


def test_what_is_not_measured_is_named_once(fake, deployed):
    fake.series["query"] = [
        {"metric": {"job": "kubelet", "instance": "a"}, "value": [0, "1"]},
        {"metric": {"job": "kubelet", "instance": "b"}, "value": [0, "1"]},
        {"metric": {"job": "x", "app": "idp-platform"}, "value": [0, "1"]},
    ]
    seen = deployed().owner.http.get("/api/v1/monitoring/missing").json()
    assert seen == ["idp-platform", "kubelet"]


def test_numbers_leave_gaps_where_nothing_was_measured(fake, deployed):
    mine = deployed()
    step = 30
    end = int(time.time()) // step * step
    values = [[end - step, "0.5"], [end, "NaN"]]
    fake.series["query_range"] = [{"metric": {}, "values": values}]
    seen = mine.owner.http.get(f"{mine.url}/metrics?minutes=60").json()
    assert seen["step"] == step and len(seen["times"]) == 121
    at = seen["times"].index(end - step)
    assert seen["errors"][at] == 0.5 and seen["errors"][at - 1] is None
    assert seen["errors"].count(None) == 120  # "not a number" is not a zero
    assert all(f'namespace="{mine.slug}-dev"' in q["query"] for _, q in fake.asked)


def namespace_of(selector):
    pattern = json.loads(selector.split("=~")[1].split(",")[0])
    return pattern.replace("\\", "")


def test_what_a_person_types_stays_text(fake, deployed):
    mine = deployed()
    nasty = '"} or {namespace=~".+"} | x `.*'
    reply = mine.owner.http.get(f"{mine.url}/logs", params={"search": nasty, "level": "error"})
    assert reply.status_code == 200
    query = fake.asked[-1][1]["query"]
    selector, text = query.split(" |~ ", 1)
    assert selector.startswith("{namespace=~") and namespace_of(selector) == f"{mine.slug}-dev"
    assert selector.endswith(',container="app",level=~"error|critical|fatal"}')
    assert json.loads(text).startswith("(?i)") and "\\.\\*" in json.loads(text)


def test_logs_are_newest_first_and_plain_text_is_accepted(fake, deployed):
    mine = deployed()
    at = int(NOW.timestamp() * 1e9)
    line = json.dumps({"level": "ERROR", "message": "failed", "exception": "Trace\nboom"})
    fake.streams = [
        {"stream": {"pod": "a", "trace_id": TRACE, "version": "v1"}, "values": [[str(at), line]]},
        {"stream": {"pod": "b"}, "values": [[str(at + 1000), "just text"], [str(at - 5), "[1]"]]},
    ]
    lines = mine.owner.http.get(f"{mine.url}/logs").json()
    assert [(x["message"], x["level"]) for x in lines] == [
        ("just text", ""), ("failed", "error"), ("[1]", "")
    ]  # fmt: skip
    assert (lines[1]["trace_id"], lines[1]["exception"]) == (TRACE, "Trace\nboom")


@pytest.mark.parametrize("days", [(-9, -8), (0, -1)])
def test_an_impossible_period_is_refused(fake, deployed, days):
    mine = deployed()
    start, end = (str((NOW + timedelta(days=d)).isoformat()) for d in days)
    reply = mine.owner.http.get(f"{mine.url}/logs", params={"start": start, "end": end})
    assert (reply.status_code, reply.json()["code"]) == (422, "invalid_period")


def test_a_trace_hides_what_belongs_to_other_teams(fake, deployed):
    mine, other = deployed(), deployed()
    fake.spans = [
        span(f"{other.slug}-dev", "GET /secret-plan", 1),
        span(f"{mine.slug}-dev", "GET /stock", 2, parent=1, failed=True),
    ]
    reply = mine.owner.http.get(f"{mine.url}/traces/{TRACE}")
    assert reply.status_code == 200, reply.text
    assert "secret-plan" not in reply.text and other.slug not in reply.text
    first, second = reply.json()["spans"]
    assert (first["hidden"], first["name"], first["attributes"]) == (True, "Hidden service", {})
    assert (second["name"], second["parent"], second["failed"]) == ("GET /stock", first["id"], True)
    assert second["message"] == "ValueError: no stock"
    # The log query names only the services this person may see.
    asked = next(q["query"] for p, q in fake.asked if p == sources.LOKI)
    assert other.slug.split("-")[1] not in asked and f'trace_id="{TRACE}"' in asked


def test_a_trace_of_another_service_looks_missing(fake, deployed):
    mine, other = deployed(), deployed()
    fake.spans = [span(f"{other.slug}-dev", "GET /x", 1)]
    assert mine.owner.http.get(f"{mine.url}/traces/{TRACE}").status_code == 404
    assert other.owner.http.get(f"{mine.url}/traces/{TRACE}").status_code == 404
    assert other.owner.http.get(f"{mine.url}/logs").status_code == 404


def test_the_list_of_traces_describes_this_services_own_work(fake, deployed):
    mine = deployed()
    fake.found = [{"traceID": TRACE[1:], "rootServiceName": "someone-else", "spanSets": [{
        "spans": [{"startTimeUnixNano": str(int(NOW.timestamp() * 1e9)), "name": "GET /stock",
                   "durationNanos": "7000000",
                   "attributes": attributes(status="error")}]}]}]  # fmt: skip
    seen = mine.owner.http.get(f"{mine.url}/traces").json()
    assert [(t["trace_id"], t["name"], t["seconds"], t["failed"]) for t in seen] == [
        (TRACE, "GET /stock", 0.007, True)
    ]
    mine.owner.http.get(f"{mine.url}/traces?failed=true")
    assert "status = error" in fake.asked[-1][1]["q"]


@pytest.mark.parametrize("path", ["metrics", "logs", "traces"])
def test_silence_is_reported_and_never_shown_as_healthy(fake, deployed, path):
    mine = deployed()
    fake.down = {"monitoring"}
    reply = mine.owner.http.get(f"{mine.url}/{path}")
    assert (reply.status_code, reply.json()["code"]) == (503, "monitoring_unavailable")


def test_a_trace_is_shown_without_logs_when_only_those_are_missing(fake, deployed):
    mine = deployed()
    fake.spans, fake.down = [span(f"{mine.slug}-dev", "GET /x", 1)], {"loki"}
    seen = mine.owner.http.get(f"{mine.url}/traces/{TRACE}").json()
    assert len(seen["spans"]) == 1 and seen["logs"] is None


# --- The platform's own traces ---


@pytest.fixture
def spans():
    exporter = InMemorySpanExporter()
    trace.get_tracer_provider().add_span_processor(SimpleSpanProcessor(exporter))
    return exporter.get_finished_spans


def test_requests_are_traced_by_route_and_without_query(signed_in, spans):
    http = signed_in("sre").http
    http.get(f"/api/v1/services/{uuid.UUID(int=0)}/environments/dev/logs?search=hidden-word")
    http.get("/healthz")
    (seen,) = spans()
    assert seen.name == "GET /api/v1/services/{service_id}/environments/{environment}/logs"
    assert "hidden-word" not in seen.to_json()


def test_a_job_continues_the_trace_of_its_request_and_the_next_job_links_back(spans):
    with telemetry.tracer.start_as_current_span("request"):
        first = telemetry.origin()
    with telemetry.job_span("one", first):
        second = telemetry.origin()
    telemetry._in_job.set(False)
    with telemetry.job_span("two", second):
        pass
    with telemetry.job_span("old job without origin", None):
        pass
    telemetry._in_job.set(False)
    request, one, two, old = spans()
    assert one.context.trace_id == request.context.trace_id
    assert two.context.trace_id != one.context.trace_id
    assert two.links[0].context.span_id == one.context.span_id
    assert old.parent is None


def test_metrics_describe_the_queue_and_need_no_login(signed_in):
    http = signed_in().http
    http.request("INVENTED", "/api/v1/me")
    text = http.get("/metrics").text
    assert "INVENTED" not in text
    assert 'idp_jobs_waiting{queue="default"}' in text
    assert "idp_workers_alive" in text and "idp_http_request_duration_seconds" in text


def test_trouble_of_the_platform_is_told_in_words(monkeypatch):
    def one(state, scope, summary):
        return {"state": state, "labels": {"scope": scope}, "annotations": {"summary": summary}}

    alerts = [one("firing", "platform", "b"), one("pending", "platform", "c"),
              one("firing", "", "a service"), one("firing", "platform", "a")]  # fmt: skip
    rules = {"data": {"groups": [{"rules": [{"alerts": alerts}, {"name": "a record"}]}]}}

    class Api:
        __enter__ = lambda self: self  # noqa: E731
        __exit__ = lambda *_: None  # noqa: E731

        def get(self, path, **_):
            return rules if path.endswith("/rules") else None

    assert sources.platform_alerts(Api) == ["a", "b"]
