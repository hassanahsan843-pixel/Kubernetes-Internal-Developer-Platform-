import json
import logging
import sys

import pytest
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.main import app
from app.telemetry import REQUEST_ID, JsonFormatter

client = TestClient(app, raise_server_exceptions=False)
PARENT = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
OPENMETRICS = {"Accept": "application/openmetrics-text; version=1.0.0"}


@pytest.fixture
def spans():
    exporter = InMemorySpanExporter()
    trace.get_tracer_provider().add_span_processor(SimpleSpanProcessor(exporter))
    return exporter.get_finished_spans


@app.get("/broken")
def broken():
    raise RuntimeError("on purpose")


@pytest.mark.parametrize("path", ["/livez", "/readyz", "/startupz"])
def test_health(path):
    assert client.get(path).json() == {"status": "ok"}


def test_hello():
    response = client.get("/hello/Ada")
    assert response.json() == {"message": "Hello, Ada"}
    assert response.headers["X-App-Version"] == "dev"


def test_metrics_use_route_template():
    client.get("/hello/Grace")
    body = client.get("/metrics").text
    assert 'route="/hello/{name}"' in body
    assert "Grace" not in body


def test_an_invented_method_makes_no_new_series():
    client.request("INVENTED", "/hello/Ada")
    assert "INVENTED" not in client.get("/metrics").text


def test_request_id_is_kept_when_valid_and_replaced_when_not():
    kept = client.get("/hello/Ada", headers={"X-Request-ID": "caller-12345678"})
    assert kept.headers["X-Request-ID"] == "caller-12345678"
    replaced = client.get("/hello/Ada", headers={"X-Request-ID": "bad id"})
    assert len(replaced.headers["X-Request-ID"]) == 32


def test_logs_carry_the_request_id():
    REQUEST_ID.set("log-12345678")
    record = logging.LogRecord("t", logging.INFO, "", 0, "hi", None, None)
    assert json.loads(JsonFormatter().format(record))["request_id"] == "log-12345678"


def test_a_trace_continues_and_never_holds_what_the_caller_typed(spans):
    client.get("/hello/Ada?token=abc", headers={"traceparent": PARENT})
    span = spans()[-1]
    assert (span.name, trace.format_trace_id(span.context.trace_id)) == (
        "GET /hello/{name}", PARENT[3:35])  # fmt: skip
    assert "abc" not in str(dict(span.attributes)) and "Ada" not in str(dict(span.attributes))


def test_probes_make_no_traces(spans):
    client.get("/livez")
    assert spans() == ()


def test_an_error_leads_from_the_metric_to_the_trace_and_the_log(spans, capsys):
    handler = logging.getLogger().handlers[0]
    stream = handler.setStream(sys.stdout)
    try:
        assert client.get("/broken").status_code == 500
    finally:
        handler.setStream(stream)
    span = spans()[-1]
    found = trace.format_trace_id(span.context.trace_id)
    assert not span.status.is_ok
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    failed = next(line for line in lines if "exception" in line)
    assert failed["trace_id"] == found and "on purpose" in failed["exception"]
    assert f'trace_id="{found}"' in client.get("/metrics", headers=OPENMETRICS).text
