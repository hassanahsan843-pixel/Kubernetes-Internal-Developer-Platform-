import json
import uuid

import httpx
import pytest
from sqlalchemy import text

from app.audit.service import AuditLog
from app.core.config import get_settings
from app.environments import cluster
from app.secrets import vault
from tests.test_deployments import world  # noqa: F401

VALUE = "correct-horse-battery-staple"


class FakeVault:
    def __init__(self):
        self.held, self.sealed, self.broken, self.asked = {}, False, False, []

    def client(self):
        return cluster.Cluster(httpx.MockTransport(self.handle))

    def handle(self, request):
        path = request.url.path.removeprefix(vault.BASE)
        self.asked.append((request.method, path))
        if self.sealed:
            return httpx.Response(503, json={"errors": ["Vault is sealed"]})
        if self.broken:
            return httpx.Response(500, text=f"echo {request.content.decode()}")
        body = json.loads(request.content)
        if path == "/auth/kubernetes/login":
            assert body == {"role": "platform", "jwt": "reader"}
            return httpx.Response(200, json={"auth": {"client_token": "short"}})
        assert request.method == "POST" and request.headers["x-vault-token"] == "short"
        self.held.setdefault(path, []).append(body["data"]["value"])
        return httpx.Response(200, json={"data": {"version": len(self.held[path])}})


@pytest.fixture
def safe(monkeypatch):
    fake, settings, real = FakeVault(), get_settings(), vault.store
    monkeypatch.setattr(settings, "cluster_url", "https://cluster.invalid")
    monkeypatch.setattr(settings, "cluster_token", type(settings.cluster_token)("reader"))
    monkeypatch.setattr(vault, "store", lambda *a: real(*a, fake.client))
    return fake


@pytest.fixture
def placed(world, safe):  # noqa: F811
    world.release()
    world.path = f"/api/v1/services/{world.service}/environments/dev/secrets"
    world.put = lambda value, name="API_KEY", http=None: (http or world.http).put(
        f"{world.path}/{name}", json={"value": value})  # fmt: skip
    return world


def test_a_new_value_arrives_with_the_next_release(placed, safe):
    assert placed.http.get(placed.path).json()["items"] == []
    assert placed.put(VALUE).status_code == 200
    first = placed.release()
    file = placed.git.content(f"services/{placed.slug}/dev.json")
    assert file["values"]["secrets"] == {"API_KEY": 1}
    assert file["values"]["previousSecrets"] == {}

    seen = placed.put(VALUE + "2").json()["items"]
    assert (seen[0]["version"], seen[0]["in_use"]) == (2, 1)  # nothing changes by surprise
    placed.release()
    file = placed.git.content(f"services/{placed.slug}/dev.json")
    assert file["values"]["secrets"] == {"API_KEY": 2}
    assert file["values"]["previousSecrets"] == {"API_KEY": 1}  # for pods that still run
    assert placed.http.get(placed.path).json()["items"][0]["in_use"] == 2
    assert first["state"] == "succeeded"
    assert safe.held == {f"/services/data/{placed.slug}-dev/API_KEY": [VALUE, VALUE + "2"]}


def test_the_value_is_kept_nowhere_else(placed, db, superuser):
    reply = placed.put(VALUE)
    assert VALUE not in reply.text and VALUE not in placed.http.get(placed.path).text
    placed.release()
    assert VALUE not in json.dumps([c["message"] for c in placed.git.commits])
    assert VALUE not in json.dumps(placed.git.content(f"services/{placed.slug}/dev.json"))
    tables = superuser.execute(
        "SELECT schemaname || '.' || quote_ident(tablename) FROM pg_tables "
        "WHERE schemaname NOT IN ('pg_catalog', 'information_schema')").fetchall()  # fmt: skip
    assert len(tables) > 20
    for (table,) in tables:
        query = f"SELECT count(*) FROM {table} t WHERE t::text LIKE %s"  # noqa: S608
        assert superuser.execute(query, [f"%{VALUE}%"]).fetchone()[0] == 0, table
    logged = db.query(AuditLog).filter(AuditLog.action == "secret.changed").all()
    assert logged[-1].after == {"name": "API_KEY", "version": 1}


@pytest.mark.parametrize(("state", "code"), [
    ("sealed", "vault_sealed"), ("broken", "vault_unavailable")])  # fmt: skip
def test_nothing_changes_when_vault_does_not_take_it(placed, safe, state, code):
    setattr(safe, state, True)
    reply = placed.put(VALUE)
    assert (reply.status_code, reply.json()["code"]) == (503, code)
    assert VALUE not in reply.text
    assert placed.http.get(placed.path).json()["items"] == []


def test_removing_one_keeps_it_for_a_rollback(placed, safe):
    placed.put(VALUE)
    placed.release()
    assert placed.http.delete(f"{placed.path}/API_KEY").json()["items"] == []
    assert placed.http.delete(f"{placed.path}/API_KEY").status_code == 404
    placed.release()
    values = placed.git.content(f"services/{placed.slug}/dev.json")["values"]
    assert values["secrets"] == {} and values["previousSecrets"] == {"API_KEY": 1}
    assert not [a for a in safe.asked if a[0] == "DELETE"]
    assert placed.put(VALUE).json()["items"][0]["version"] == 2  # versions never start again


def test_who_may_see_and_change(placed, signed_in, safe):
    outsider = signed_in("developer")
    assert outsider.http.get(placed.path).status_code == 404
    assert placed.put(VALUE, http=outsider.http).status_code == 404
    for role in ("security_engineer", "administrator"):
        assert placed.put(VALUE, http=signed_in(role).http).status_code == 403, role
    assert placed.put(VALUE, http=signed_in("devops_engineer").http).status_code == 200
    assert signed_in("security_engineer").http.get(placed.path).json()["can_change"] is False
    assert placed.http.get(placed.path).json()["can_change"] is True


@pytest.mark.parametrize(("name", "value"), [
    ("PATH", "x"), ("LD_PRELOAD", "x"), ("PYTHONPATH", "x"), ("api_key", "x"), ("A", "x"),
    ("API_KEY", ""), ("API_KEY", "x" * 16_385), ("API_KEY", "a\0b")])  # fmt: skip
def test_bad_names_and_values(placed, safe, name, value):
    reply = placed.put(value, name)
    assert reply.status_code == 422
    assert not safe.held
    assert len(value) < 2 or value not in reply.text


def test_there_is_a_limit(placed, db):
    db.execute(text("INSERT INTO secret_references (id, service_environment_id, name, version, "
                    "changed_by, changed_at) SELECT gen_random_uuid(), e.id, 'KEY_' || n, 1, :u, "
                    "now() FROM service_environments e, generate_series(1, 30) n "
                    "WHERE e.service_id = :s"),
               {"u": uuid.UUID(placed.owner.id), "s": placed.service})  # fmt: skip
    db.commit()
    assert placed.put(VALUE).status_code == 409
    assert placed.put(VALUE, "KEY_3").status_code == 200
