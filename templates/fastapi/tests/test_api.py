import json
import logging

import pytest
from fastapi.testclient import TestClient

from app.main import REQUEST_ID, JsonFormatter, app

client = TestClient(app, raise_server_exceptions=False)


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


def test_request_id_is_kept_when_valid_and_replaced_when_not():
    kept = client.get("/hello/Ada", headers={"X-Request-ID": "caller-12345678"})
    assert kept.headers["X-Request-ID"] == "caller-12345678"
    replaced = client.get("/hello/Ada", headers={"X-Request-ID": "bad id"})
    assert len(replaced.headers["X-Request-ID"]) == 32


def test_logs_carry_the_request_id():
    REQUEST_ID.set("log-12345678")
    record = logging.LogRecord("t", logging.INFO, "", 0, "hi", None, None)
    assert json.loads(JsonFormatter().format(record))["request_id"] == "log-12345678"
