import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("path", ["/livez", "/readyz", "/startupz"])
def test_health(path):
    assert client.get(path).json() == {"status": "ok"}


def test_item_price():
    response = client.get("/items/3")
    assert response.status_code == 200
    assert response.json() == {"id": 3, "price_cents": 875, "currency": "USD"}
    assert response.headers["X-App-Version"] == "dev"


def test_rejects_invalid_id():
    assert client.get("/items/-1").status_code == 422


def test_metrics_use_route_template():
    client.get("/items/7")
    body = client.get("/metrics").text
    assert 'route="/items/{item_id}"' in body
    assert "/items/7" not in body


def test_unhandled_errors_are_counted(monkeypatch):
    def broken(_):
        raise RuntimeError("boom")

    monkeypatch.setattr("app.main.price", broken)
    assert client.get("/items/1").status_code == 500
    assert 'code="500"' in client.get("/metrics").text
