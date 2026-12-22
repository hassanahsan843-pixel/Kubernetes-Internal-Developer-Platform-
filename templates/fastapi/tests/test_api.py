import pytest
from fastapi.testclient import TestClient

from app.main import app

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
