import hashlib
import json
import uuid
from types import SimpleNamespace

import psycopg
import pytest
from sqlalchemy import text

from app.audit.service import AuditLog
from app.core.config import get_settings
from app.infrastructure import service as engine
from app.infrastructure import terraform
from app.infrastructure.models import InfrastructureResource, TerraformRun
from tests.conftest import key, unique

CONNECTION = {"host": "x-rw.data-dev.svc", "port": 5432, "database": "app",
              "secret": {"namespace": "data-dev", "name": "x-app"}}  # fmt: skip
CREATE = [{"resource": "manifest cluster", "action": "create", "fields": []}]
DELETE = [{"resource": "manifest cluster", "action": "delete", "fields": []}]


class FakeTerraform:
    """Behaves like the workspace, including its refusal of plans made from another state."""

    def __init__(self):
        self.serials, self.applied, self.changes, self.error = {}, [], CREATE, None
        self.asked, self.adopted = None, 0

    def __call__(self, module, state_key, inputs):
        self.key, self.asked = state_key, (module, inputs)
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def serial(self):
        return f"line:{self.serials.get(self.key, 0)}"

    def adopt(self):
        self.adopted += 1

    def plan(self, *, destroy, file=None):
        if self.error:
            raise terraform.TerraformError(self.error)
        if file and self.changes:
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(self.serial().encode())
        digest = hashlib.sha256(self.serial().encode()).hexdigest()
        return self.changes, digest if self.changes else None

    def apply(self, file, digest, serial):
        if serial != self.serial() or not file.exists():
            raise terraform.Stale
        if self.error:
            raise self.error if isinstance(self.error, BaseException) else (
                terraform.TerraformError(self.error))  # fmt: skip
        assert hashlib.sha256(file.read_bytes()).hexdigest() == digest
        self.applied.append(self.key)
        self.serials[self.key] = self.serials.get(self.key, 0) + 1

    def connection(self):
        return CONNECTION


@pytest.fixture
def infra(db, register, signed_in, monkeypatch, tmp_path):
    settings = get_settings()
    monkeypatch.setattr(settings, "terraform_enabled", True)
    monkeypatch.setattr(settings, "terraform_plans", str(tmp_path))
    made = register()
    url = f"/api/v1/applications/{made.app['id']}/services"
    body = {"slug": unique("svc"), "runtime": "python", "tier": 2}
    service = made.owner.http.post(url, json=body, headers=key()).json()
    other = signed_in("devops_engineer")
    fake = FakeTerraform()
    name = unique("orders-db")

    def ask(client=None, **body):
        body = {"action": "create", "service_id": service["id"], "environment": "dev",
                "module": "postgres-database", "name": name} | body  # fmt: skip
        return (client or made.owner).http.post(
            "/api/v1/infrastructure/requests", json=body, headers=key()
        )

    def run(request):
        return engine.execute(uuid.UUID(request), fake)

    def see(request):
        return made.owner.http.get(f"/api/v1/infrastructure/requests/{request}").json()

    def decide(request, client=None, **body):
        return (client or other).http.post(
            f"/api/v1/infrastructure/requests/{request}/decision",
            json={"decision": "approved"} | body,
        )

    def resource(status_too=False):
        found = made.owner.http.get("/api/v1/infrastructure/resources").json()
        return found[0] if found else None

    def create(**body):
        request = ask(**body).json()["id"]
        run(request)
        assert decide(request).status_code == 200
        run(request)
        return resource()

    return SimpleNamespace(
        db=db, ask=ask, run=run, see=see, decide=decide, resource=resource, create=create,
        fake=fake, owner=made.owner, other=other, service=service, signed_in=signed_in,
        team=made.team, name=name,
    )  # fmt: skip


def test_a_database_goes_from_request_to_connection(infra):
    request = infra.ask(inputs={"size": "medium", "storage_gb": 2}, note="orders").json()["id"]
    assert infra.see(request)["status"] == "planning"
    infra.run(request)
    seen = infra.see(request)
    assert (seen["status"], seen["plan"], seen["destructive"]) == (
        "awaiting_approval", CREATE, False)  # fmt: skip
    assert not infra.fake.applied  # nothing happens before someone decides
    assert infra.decide(request).json()["status"] == "approved"
    infra.run(request)
    assert infra.see(request)["status"] == "applied"
    found = infra.resource()
    assert (found["status"], found["connection"]) == ("ready", CONNECTION)
    module, inputs = infra.fake.asked
    assert module == "postgres-database"
    assert inputs == {"size": "medium", "storage_gb": 2, "copies": 1, "name": infra.name,
                      "service": infra.service["slug"], "environment": "dev"}  # fmt: skip
    actions = infra.db.scalars(
        text("SELECT action FROM audit_logs WHERE target_id = :id ORDER BY seq"), {"id": request}
    ).all()
    assert actions == [f"infrastructure.{s}" for s in (
        "planning", "awaiting_approval", "approved", "applying", "applied")]  # fmt: skip


def test_nobody_approves_their_own_request(infra, superuser):
    both = infra.signed_in("developer", "devops_engineer", teams=[infra.team])
    request = infra.ask(client=both).json()["id"]
    infra.run(request)
    refused = infra.decide(request, client=both)
    assert (refused.status_code, refused.json()["code"]) == (403, "own_request")
    with pytest.raises(psycopg.errors.CheckViolation):  # not even in the database
        superuser.execute(
            "UPDATE terraform_runs SET decided_by = requested_by WHERE id = %s", [request]
        )
    with pytest.raises(psycopg.errors.CheckViolation):  # and no decision means no change
        superuser.execute("UPDATE terraform_runs SET status = 'approved' WHERE id = %s", [request])


def test_developers_and_outsiders_cannot_decide(infra, signed_in, make_team):
    request = infra.ask().json()["id"]
    infra.run(request)
    mate = signed_in("developer", teams=[infra.team])
    assert infra.decide(request, client=mate).status_code == 403
    stranger = signed_in("developer", teams=[make_team()])
    path = f"/api/v1/infrastructure/requests/{request}"
    assert stranger.http.get(path).status_code == 404
    assert stranger.http.post(f"{path}/cancel").status_code == 404
    assert infra.ask(client=stranger, name="other-db").status_code == 404
    assert stranger.http.get("/api/v1/infrastructure/resources").json() == []


def test_a_stale_plan_is_never_applied(infra):
    resource = infra.create()
    infra.fake.changes = [CREATE[0] | {"action": "update", "fields": ["manifest"]}]
    changed = infra.ask(action="change", resource_id=resource["id"],
                        inputs={"storage_gb": 3}).json()["id"]  # fmt: skip
    infra.run(changed)
    infra.decide(changed)
    infra.fake.serials[infra.fake.key] += 1  # someone changed it after the plan
    again = infra.run(changed)
    assert infra.see(changed)["status"] == "stale"
    assert len(infra.fake.applied) == 1  # only the creation
    # A new plan exists, and it needs an approval of its own.
    infra.run(str(again))
    seen = infra.see(again)
    assert (seen["status"], seen["replaces_id"], seen["decided_by"]) == (
        "awaiting_approval", changed, None)  # fmt: skip
    assert seen["inputs"]["storage_gb"] == 3
    assert infra.resource()["status"] == "ready"
    infra.decide(again)
    infra.run(str(again))
    assert infra.resource()["inputs"]["storage_gb"] == 3


def test_a_runner_that_dies_during_the_change_plans_again(infra):
    request = infra.ask().json()["id"]
    infra.run(request)
    infra.decide(request)
    infra.fake.error = KeyboardInterrupt()  # the process is gone, nothing gets recorded
    with pytest.raises(KeyboardInterrupt):
        infra.run(request)
    assert infra.see(request)["status"] == "applying"
    infra.fake.error = None
    again = infra.run(request)
    assert again
    assert infra.see(request)["status"] == "stale"
    # Everything had been created after all, so there is nothing left to approve.
    infra.fake.changes = []
    assert infra.fake.adopted == 0
    infra.run(str(again))
    assert infra.fake.adopted == 1  # what was made in between is found first
    assert infra.see(again)["status"] == "applied"
    assert infra.resource()["status"] == "ready"


def test_a_failed_change_stays_visible_and_can_be_repaired(infra):
    request = infra.ask(inputs={"storage_gb": 4}).json()["id"]
    infra.run(request)
    infra.decide(request)
    infra.fake.error = "no space"
    infra.run(request)
    assert (infra.see(request)["status"], infra.see(request)["message"]) == ("failed", "no space")
    resource = infra.resource()
    assert (resource["status"], resource["actions"]) == ("failed", ["repair", "delete"])
    infra.fake.error = None
    repair = infra.ask(action="repair", resource_id=resource["id"]).json()
    assert repair["inputs"]["storage_gb"] == 4
    infra.run(repair["id"])
    infra.decide(repair["id"])
    infra.run(repair["id"])
    assert infra.resource()["status"] == "ready"


def test_a_failed_plan_gives_the_name_back(infra):
    infra.fake.error = "the cluster cannot be reached"
    request = infra.ask().json()["id"]
    infra.run(request)
    assert infra.see(request)["status"] == "failed"
    assert infra.resource() is None
    assert infra.ask().status_code == 202


def test_rejected_and_cancelled_requests_change_nothing(infra):
    first = infra.ask().json()["id"]
    infra.run(first)
    assert infra.decide(first, decision="rejected", comment="use the old one").status_code == 200
    second = infra.ask().json()["id"]
    path = f"/api/v1/infrastructure/requests/{second}/cancel"
    assert infra.owner.http.post(path).json()["status"] == "cancelled"
    infra.run(first)
    infra.run(second)
    assert infra.owner.http.post(path).status_code == 409
    assert infra.fake.applied == []
    assert infra.resource() is None


def test_deleting_needs_the_name_as_a_second_confirmation(infra):
    resource = infra.create()
    infra.fake.changes = DELETE
    request = infra.ask(action="delete", resource_id=resource["id"]).json()["id"]
    infra.run(request)
    assert infra.see(request)["destructive"]
    for confirm in ({}, {"confirm": "orders"}):
        refused = infra.decide(request, **confirm)
        assert (refused.status_code, refused.json()["code"]) == (422, "confirmation_needed")
    assert infra.decide(request, confirm=infra.name).status_code == 200
    infra.run(request)
    assert infra.resource() is None
    assert infra.ask().status_code == 202  # the name is free again


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"inputs": {"storage_gb": 21}}, "invalid_inputs"),
        ({"inputs": {"storage_gb": "2"}}, "invalid_inputs"),
        ({"inputs": {"size": "huge"}}, "invalid_inputs"),
        ({"inputs": {"source": "https://evil.test/module"}}, "invalid_inputs"),
        ({"inputs": {"storage_gb": 11, "copies": 2}}, "quota_exceeded"),
        ({"module": "../../live/cluster"}, "module_not_found"),
        ({"environment": "qa"}, "environment_not_found"),
        ({"name": None}, "incomplete"),
    ],
)
def test_bad_requests_are_refused_before_anything_starts(infra, body, code):
    reply = infra.ask(**body)
    assert reply.json()["code"] == code
    assert infra.resource() is None


def test_a_name_that_could_be_code_is_refused(infra):
    assert infra.ask(name="${file(1)}").status_code == 422


def test_quota_name_and_one_request_at_a_time(infra):
    infra.create(inputs={"storage_gb": 10})
    assert infra.ask().json()["code"] == "name_taken"
    assert infra.ask(name="big-db", inputs={"storage_gb": 11}).json()["code"] == "quota_exceeded"
    for name in ("cache-one", "cache-two"):
        assert infra.ask(name=name, module="redis-cache").status_code == 202
    assert infra.ask(name="cache-three", module="redis-cache").json()["code"] == "quota_exceeded"
    found = infra.db.query(InfrastructureResource).filter_by(name=infra.name).order_by(
        InfrastructureResource.id.desc()).first()  # fmt: skip
    resource = str(found.id)
    shrink = infra.ask(action="change", resource_id=resource, inputs={"storage_gb": 5})
    assert shrink.json()["code"] == "disk_cannot_shrink"
    same = infra.ask(action="change", resource_id=resource, inputs={"storage_gb": 10})
    assert same.json()["code"] == "unchanged"
    assert infra.ask(action="delete", resource_id=resource).status_code == 202
    assert infra.ask(action="delete", resource_id=resource).json()["code"] == "busy"


def test_drift_is_found_recorded_once_and_repaired(infra):
    resource = infra.create()
    infra.fake.changes = [{"resource": "service this", "action": "update", "fields": ["spec"]}]
    for _ in range(2):
        engine.check(uuid.UUID(resource["id"]), infra.fake)
    seen = infra.resource()
    assert (seen["drift"], seen["actions"][0]) == (infra.fake.changes, "repair")
    logged = infra.db.query(AuditLog).filter_by(action="infrastructure.drift",
                                                target_id=resource["id"]).count()  # fmt: skip
    assert (logged, len(infra.fake.applied)) == (1, 1)  # looking changes nothing
    repair = infra.ask(action="repair", resource_id=resource["id"]).json()["id"]
    infra.run(repair)
    infra.decide(repair)
    infra.run(repair)
    assert infra.resource()["drift"] is None


def test_a_check_that_fails_does_not_look_like_good_news(infra):
    resource = infra.create()
    before = infra.resource()["checked_at"]
    infra.fake.error = "no answer"
    engine.check(uuid.UUID(resource["id"]), infra.fake)
    assert infra.resource()["checked_at"] == before


def test_switched_off_without_a_runner(infra, monkeypatch):
    monkeypatch.setattr(get_settings(), "terraform_enabled", False)
    assert infra.ask().json()["code"] == "infrastructure_unavailable"
    assert not infra.owner.http.get("/api/v1/infrastructure/modules").json()["available"]


def test_the_same_key_makes_one_request(infra):
    body = {"action": "create", "service_id": infra.service["id"], "environment": "dev",
            "module": "redis-cache", "name": "one-cache"}  # fmt: skip
    once = key()
    path = "/api/v1/infrastructure/requests"
    replies = [infra.owner.http.post(path, json=body, headers=once).json()["id"] for _ in range(2)]
    assert replies[0] == replies[1]
    assert infra.db.query(TerraformRun).filter_by(id=uuid.UUID(replies[0])).count() == 1


# --- Terraform itself ---


def _leftovers(monkeypatch, labels):
    """A plan that wants to create three things, two of which already exist."""
    commands, deleted = [], []

    def item(kind, name, after):
        return {"type": kind, "address": f"module.this.{kind}.{name}",
                "change": {"actions": ["create"], "after": after}}  # fmt: skip

    place = {"namespace": "data-dev", "name": "orders"}
    manifest = {"apiVersion": "postgresql.cnpg.io/v1", "kind": "Cluster", "metadata": place}
    plan = {"resource_changes": [
        item("kubernetes_manifest", "cluster", {"manifest": manifest}),
        item("kubernetes_secret_v1", "this", {"metadata": [place | {"name": "orders-app"}]}),
        item("kubernetes_service_v1", "this", {"metadata": [place]}),
    ]}  # fmt: skip

    def run(command, **_):
        commands.append(command[1:])
        shown = json.dumps(plan) if command[1] == "show" else ""
        return SimpleNamespace(returncode=0, stdout=shown, stderr="")

    class FakeCluster:
        def __init__(self, token):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def get(self, path):
            return None if "/services/" in path else {"metadata": {"labels": labels}}

        def delete(self, path):
            deleted.append(path)

    monkeypatch.setattr(terraform.subprocess, "run", run)
    monkeypatch.setattr(terraform, "Cluster", FakeCluster)
    inputs = {"name": "orders", "service": "shop"}
    with terraform.Workspace("postgres-database", "request_1", inputs) as work:
        work.adopt()
    return [c for c in commands if c[0] == "import"], deleted


def test_leftovers_of_an_interrupted_change_are_taken_over(monkeypatch):
    imported, deleted = _leftovers(monkeypatch, {"idp/resource": "orders", "idp/service": "shop"})
    assert [c[2:4] for c in imported] == [[
        "module.this.kubernetes_manifest.cluster",
        "apiVersion=postgresql.cnpg.io/v1,kind=Cluster,namespace=data-dev,name=orders",
    ]]  # fmt: skip
    # A password must not reach the state, so a secret is made again.
    assert deleted == ["/api/v1/namespaces/data-dev/secrets/orders-app"]


def test_things_of_others_are_never_taken_over(monkeypatch):
    with pytest.raises(terraform.TerraformError, match="belongs to something else"):
        _leftovers(monkeypatch, {"idp/resource": "orders", "idp/service": "other"})


def test_a_summary_names_changes_and_never_shows_values():
    def change(name, actions, before, after):
        return {"type": "kubernetes_secret_v1", "name": name,
                "change": {"actions": actions, "before": before, "after": after}}  # fmt: skip

    plan = {"resource_changes": [
        change("same", ["no-op"], {}, {}),
        change("edit", ["update"], {"data": "hunter2", "x": 1}, {"data": "hunter3", "x": 1}),
        change("new", ["delete", "create"], {"data": "hunter2"}, {"data": "hunter3"}),
    ]}  # fmt: skip
    found = terraform.summarize(plan)
    assert found == [
        {"resource": "secret_v1 edit", "action": "update", "fields": ["data"]},
        {"resource": "secret_v1 new", "action": "replace", "fields": []},
    ]
    assert "hunter" not in json.dumps(found)


def test_only_what_terraform_needs_reaches_it(monkeypatch, tmp_path):
    seen = {}

    def run(command, **options):
        seen.update(options["env"])
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(terraform.subprocess, "run", run)
    monkeypatch.setenv("IDP_COOKIE_KEY_COPY", "secret")
    with terraform.Workspace("redis-cache", "request_1", {"name": "x"}) as work:
        assert json.loads((work.path / "main.tf.json").read_text())["module"]["this"]["name"] == "x"
    assert not [name for name in seen if name.startswith("IDP_")]
    assert set(seen) >= {"PG_CONN_STR", "KUBE_TOKEN", "TF_IN_AUTOMATION"}


def test_an_error_is_short_and_a_stale_plan_is_recognised(monkeypatch):
    output = "╷\n│ Error: Quota exceeded\n│ \n│   with module.this.x,\n│   on main.tf line 1\n╵"
    assert terraform.reason(output) == "Quota exceeded"

    def run(*_, **__):
        return SimpleNamespace(returncode=1, stdout="", stderr="Error: Saved plan is stale\n")

    monkeypatch.setattr(terraform.subprocess, "run", run)
    with pytest.raises(terraform.Stale), terraform.Workspace("redis-cache", "request_1", {}):
        pass
