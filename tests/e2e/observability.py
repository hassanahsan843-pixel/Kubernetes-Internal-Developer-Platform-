"""Follow a failing release from the error spike to the log line, and look for leaked secrets.

Usage: python tests/e2e/observability.py SERVICE_ID spike|secrets|speed

  spike    releases a failing version in dev, then finds its trace and its log line
  secrets  makes the service and a visitor print made-up secrets, then reads everything stored
  speed    times how long new numbers and changes in the cluster take to show up

The service must run in dev and contain the FAULT switch, like the one for releases.py.
"""

import json
import re
import secrets
import statistics
import sys
import time
import urllib.parse
import urllib.request
import uuid
from datetime import UTC, datetime, timedelta

from control_plane import ROOT
from planted import leaks, made_up, print_lines, random, span_attributes
from releases import Lane, Traffic, kube, note, results

PROXY = "/api/v1/namespaces/monitoring/services"
GRAFANA = "http://127.0.0.1:28080/api/datasources/proxy/uid/prometheus/api/v1/query"


def raw(service, path, **query):
    address = f"{PROXY}/{service}/proxy{path}?{urllib.parse.urlencode(query)}"
    return json.loads(kube("get", "--raw", address, timeout=60))


def until(seconds, ask, every=0.5):
    """The first useful answer and how long it took."""
    started = time.monotonic()
    while time.monotonic() - started < seconds:
        if answer := ask():
            return answer, time.monotonic() - started
        time.sleep(every)
    return None, seconds


def iso(moment):
    return urllib.parse.quote(moment.isoformat())


def pod(lane):
    items = json.loads(kube("get", "pods", "-n", f"{lane.name}-{lane.environment}", "-l",
                            f"app={lane.name}", "-o", "json"))["items"]  # fmt: skip
    return next(p["metadata"]["name"] for p in items if p["status"]["phase"] == "Running"
                and "deletionTimestamp" not in p["metadata"])  # fmt: skip


def spike(lane):
    began = datetime.now(UTC)
    with Traffic(lane.host):
        seen = lane.finish(lane.start("errors"))
        note("a failing release goes back", seen["state"] == "rolled_back", seen["state"])
        time.sleep(20)
    # What the page does: the chart shows a spike, and a click asks for that moment.
    data = lane.expect(200, "GET", f"{lane.base}/metrics?minutes=15")
    worst = max(range(len(data["times"])), key=lambda i: data["errors"][i] or 0)
    note("the chart shows the spike", (data["errors"][worst] or 0) > 0.05, data["errors"][worst])
    start = datetime.fromtimestamp(data["times"][worst] - data["window"], UTC)
    end = datetime.fromtimestamp(data["times"][worst] + data["step"], UTC)
    period = f"start={iso(start)}&end={iso(end)}"
    traces = lane.expect(200, "GET", f"{lane.base}/traces?{period}&failed=true")
    note("click 1: the moment lists failed traces", bool(traces), len(traces))
    trace = lane.expect(200, "GET", f"{lane.base}/traces/{traces[0]['trace_id']}")
    bad = [s for s in trace["spans"] if s["failed"] and s["service"] == lane.name]
    note("click 2: the trace names the failed step", bool(bad), bad and bad[0]["name"])
    lines = [line for line in trace["logs"] or [] if line["level"] == "error"]
    note("and shows its log line", bool(lines), lines and lines[0]["message"])
    errors = lane.expect(200, "GET", f"{lane.base}/logs?start={iso(began)}&level=error")
    linked = [line for line in errors if line["trace_id"]]
    note("log lines name their trace", bool(errors) and len(linked) == len(errors),
         f"{len(linked)} of {len(errors)}")  # fmt: skip
    kept = sum(lane.person.call("GET", f"{lane.base}/traces/{line['trace_id']}")[0] == 200
               for line in linked[:20])  # fmt: skip
    note("every failed request was kept", kept == len(linked[:20]), f"{kept} of {len(linked[:20])}")
    if lane.finish(lane.start())["state"] != "succeeded":
        raise RuntimeError("the good version did not come back")


def planted(values, mark):
    """Runs inside the service. It prints and traces every value the way careless code would."""
    lines, attributes = print_lines(values, mark), span_attributes(values)
    return f"""
import json, os
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
with open("/proc/1/fd/1", "w") as out:
    out.write({chr(10).join(lines)!r} + chr(10))
other = Resource.create({{"service.name": "somebody-else", "k8s.namespace.name": "kube-system"}})
provider = TracerProvider(resource=other)
provider.add_span_processor(SimpleSpanProcessor(OTLPSpanExporter()))
with provider.get_tracer("t").start_as_current_span("planted") as span:
    span.set_attributes(json.loads({json.dumps(attributes)!r}))
    span.set_status(trace.StatusCode.ERROR, {lines[0]!r})
    span.record_exception(ValueError({lines[4]!r}))
    print(trace.format_trace_id(span.get_span_context().trace_id))
"""


def everything(start):
    """All log lines stored since then, as text, without naming any secret in a question."""
    texts, end = [], time.time_ns()
    begin = int(start.timestamp() * 1e9)
    while True:
        reply = raw("loki:3100", "/loki/api/v1/query_range", query='{namespace=~".+"}', limit=5000,
                    start=begin, end=end, direction="backward")  # fmt: skip
        found = [(int(at), json.dumps(item["stream"]) + text)
                 for item in reply["data"]["result"] for at, text in item["values"]]  # fmt: skip
        texts += [text for _, text in found]
        if len(found) < 5000:
            return texts
        end = min(at for at, _ in found) + 1  # the oldest moment may hold more lines


def leaked(lane):
    start, mark, values = datetime.now(UTC) - timedelta(seconds=5), random(12), made_up()
    namespace = f"{lane.name}-{lane.environment}"
    trace_id = kube("exec", "-n", namespace, pod(lane), "-c", "app", "--", "/srv/.venv/bin/python", "-c",
                    planted(values, mark)).strip()  # fmt: skip
    # A visitor who puts a secret into an address of the platform.
    visitor = f"ghp_{random(36)}"
    lane.person.call("GET", f"/applications?q={visitor}")
    lane.person.call("GET", f"{lane.base}/logs?search={visitor}")
    values["platform address"] = visitor

    def stored():
        lines = [text for text in everything(start) if mark in text]
        return lines if len(lines) >= 5 else None

    lines, _ = until(60, stored, 2)
    note("the planted lines arrived", bool(lines), len(lines or []))
    trace, _ = until(40, lambda: lane.person.call("GET", f"{lane.base}/traces/{trace_id}")[1]
                     .get("spans"), 2)  # fmt: skip
    note("the planted trace arrived", bool(trace), trace_id)
    note("a service cannot claim to be another one", trace and trace[0]["service"] == lane.name,
         trace and trace[0]["service"])  # fmt: skip
    text = json.dumps(raw("tempo:3200", f"/api/v2/traces/{trace_id}"))
    note("no secret in the trace", not leaks(text, values), leaks(text, values))
    time.sleep(10)  # the platform sends its own lines every few seconds
    lines = everything(start)
    found = sorted({name for line in lines for name in leaks(line, values)})
    note("no planted secret in any log line", not found, f"{found or ''} {len(lines)} lines read")
    own = [line for line in lines if '"idp-api"' in line]
    note("the platform's own lines are stored", bool(own), len(own))

    # The platform's real secrets, compared here. They are never sent anywhere or shown.
    text = (ROOT / ".env").read_text("utf-8")
    settings = dict(re.findall(r"^(\w+)=(\S{8,})$", text, re.MULTILINE))
    kinds = re.compile("PASSWORD|SECRET|KEY|TOKEN")
    real = {name: value for name, value in settings.items() if kinds.search(name)}
    lines = everything(datetime.now(UTC) - timedelta(hours=2))
    found = sorted({name for line in lines for name in leaks(line, real)})
    note("none of the platform's own secrets in 2 hours of logs", not found,
         f"{found or ''} {len(real)} secrets, {len(lines)} lines")  # fmt: skip


def speed(lane):
    query = f'sum(http_requests_total{{namespace="{lane.name}-dev",code="404"}})'

    def value():
        request = urllib.request.Request(f"{GRAFANA}?{urllib.parse.urlencode({'query': query})}",
                                         headers={"Host": "grafana.idp.localhost"})  # fmt: skip
        with urllib.request.urlopen(request, timeout=10) as reply:
            found = json.load(reply)["data"]["result"]
        return float(found[0]["value"][1]) if found else 0

    def visit():
        request = urllib.request.Request(f"http://127.0.0.1:28080/{uuid.uuid4().hex}",
                                         headers={"Host": lane.host})  # fmt: skip
        try:
            urllib.request.urlopen(request, timeout=5)
        except urllib.error.HTTPError as error:
            return error.code

    took = []
    for _ in range(5):
        before = value()
        visit()
        took.append(until(60, lambda before=before: value() > before, 0.25)[1])
        time.sleep(secrets.randbelow(3))
    note("N4: a new number is in Grafana in less than 30 s", max(took) < 30,
         f"median {statistics.median(took):.1f} s, slowest {max(took):.1f} s")  # fmt: skip

    # The page asks every 5 seconds, so its delay comes on top of the platform's.
    namespace, page, took = f"{lane.name}-dev", 5, []
    for _ in range(3):
        name = pod(lane)
        kube("delete", "pod", "-n", namespace, name, "--wait=false")

        def changed(name=name):
            seen = lane.expect(200, "GET", f"{lane.base}/resources")
            # "Unknown" shows no pods either, and it is not the answer.
            return seen["state"] == "running" and all(
                p["name"] != name or not p["ready"] for p in seen["pods"])  # fmt: skip

        took.append(until(60, changed, 0.25)[1] + page)

        def ready():
            seen = lane.expect(200, "GET", f"{lane.base}/resources")
            return (
                seen["state"] == "running"
                and seen["workload"]["phase"] == "healthy"
                and any(p["ready"] for p in seen["pods"])
            )

        until(90, ready, 1)
    note("N5: a stopped pod shows in less than 10 s", max(took) < 10,
         f"slowest {max(took):.1f} s, with the page's own delay")  # fmt: skip
    release(lane, namespace)


def release(lane, namespace):
    """How long after the cluster stops a bad release the platform says so."""
    page = 3
    with Traffic(lane.host):
        deployment, stopped = lane.start("errors"), None
        while True:
            if not stopped:
                text = kube("get", "rollout", "-n", namespace, lane.name, "-o", "json")
                if json.loads(text)["status"].get("abort"):
                    stopped = time.monotonic()
            seen = lane.get(deployment)
            if stopped and seen["state"] in ("failed", "rolling_back", "rolled_back"):
                took = time.monotonic() - stopped + page
                break
            if seen["finished_at"]:
                took = float("inf")
                break
            time.sleep(0.2)
        lane.finish(deployment)
    note("N5: a stopped release shows in less than 10 s", took < 10,
         f"{took:.1f} s, with the page's own delay")  # fmt: skip
    lane.finish(lane.start())


def main():
    parts = {"spike": spike, "secrets": leaked, "speed": speed}
    if len(sys.argv) != 3 or sys.argv[2] not in parts:
        sys.exit(__doc__)
    parts[sys.argv[2]](Lane(sys.argv[1], "dev", "canary"))
    good = all(all(passed) for passed in results.values())
    print("PASS" if good else "FAIL")
    sys.exit(not good)


if __name__ == "__main__":
    main()
