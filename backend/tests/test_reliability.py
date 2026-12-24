import json
import uuid
from base64 import b64decode
from datetime import UTC, datetime, timedelta

import httpx
import psycopg
import pytest
from sqlalchemy import select, text

from app.core.config import get_settings
from app.deployments.models import Deployment, ServiceEnvironment
from app.environments import cluster
from app.environments.cluster import Unreachable
from app.reliability import dora, incidents, service, slo
from app.reliability.models import Incident, Slo, SloMeasurement
from tests.test_deployments import BAD, world  # noqa: F401

NOW = datetime.now(UTC)
HOUR = timedelta(hours=1)


def target(**changes):
    values = {"id": uuid.UUID(int=1), "kind": "availability", "objective": 99.9,
              "threshold_ms": None, "service": "shop", "environment": "production",
              "worker": False}  # fmt: skip
    return slo.Target(**values | changes)


# --- Calculations, checked against numbers worked out by hand ---


@pytest.mark.parametrize(
    ("objective", "bad", "total", "compliance", "remaining"),
    [
        (99.9, 0, 10_000, 1.0, 1.0),
        (99.9, 4, 10_000, 0.9996, 0.6),  # 10 may fail, 4 did
        (99.9, 10, 10_000, 0.999, 0.0),
        (99.9, 25, 10_000, 0.9975, -1.5),
        (99.0, 75, 10_000, 0.9925, 0.25),  # 100 may fail
        (50.0, 1, 1, 0.0, -1.0),
        # 43.2 of the 43,200 minutes in 30 days: a full outage that long uses exactly everything.
        (99.9, 43.2, 43_200, 0.999, 0.0),
    ],
)
def test_budget(objective, bad, total, compliance, remaining):
    seen = slo.budget(objective, bad, total)
    assert seen.compliance == pytest.approx(compliance)
    assert seen.remaining == pytest.approx(remaining, abs=1e-9)
    assert seen.good + bad == pytest.approx(total)


def test_no_traffic_is_no_verdict():
    seen = slo.budget(99.9, 0, 0)
    assert seen.compliance is seen.remaining is None
    assert slo.policy(None) == "unknown"


@pytest.mark.parametrize(("remaining", "state"), [
    (1, "open"), (0.25, "open"), (0.2499, "careful"), (0.0001, "careful"), (0, "blocked"),
    (-3, "blocked")])  # fmt: skip
def test_policy(remaining, state):
    assert slo.policy(remaining) == state


def test_rules_use_the_burn_rates_of_the_objective():
    group = slo.rules([target()])[0]
    alerts = {r["labels"]["burn"]: r["expr"] for r in group["rules"] if "alert" in r}
    assert "rate1h" in alerts["fast"] and "rate5m" in alerts["fast"]
    assert "> 0.0144 " in alerts["fast"]  # 14.4 times 0.1%
    assert "> 0.006 " in alerts["medium"] and "> 0.001 " in alerts["slow"]
    everything = json.dumps(group)
    assert "httproute/shop-production/.+" in everything
    assert slo.rules([target()]) == slo.rules([target()])


def test_workers_count_work_and_not_requests():
    expressions = json.dumps(slo.rules([target(worker=True)]))
    assert "worker_runs_total" in expressions and "envoy" not in expressions


def test_dora_by_hand():
    start = datetime(2026, 1, 1, tzinfo=UTC)

    def change(lead, *, ok=True, failed=False, seen=None, back=None):
        def after(minutes):
            return None if minutes is None else start + timedelta(minutes=minutes)

        return dora.Change(start, after(lead), ok, failed, after(seen), after(back))

    seen = dora.calculate([
        change(10), change(20), change(30), change(400),
        change(50, ok=False, failed=True, seen=40, back=50),
        change(60, failed=True, seen=100, back=130),
        change(70, ok=False, failed=True, seen=70),
    ], days=10)  # fmt: skip
    assert (seen.changes, seen.deployments, seen.per_day) == (7, 5, 0.5)
    assert (seen.lead_median, seen.lead_p90) == (30 * 60, 400 * 60)
    assert (seen.failures, seen.failure_rate) == (3, pytest.approx(3 / 7))
    assert (seen.recovery_median, seen.unrecovered) == (20 * 60, 1)
    empty = dora.calculate([], days=30)
    assert empty.failure_rate is empty.lead_median is empty.recovery_median is None


# --- Objectives ---


class Prometheus:
    def __init__(self):
        self.alerts, self.down, self.hourly, self.now = [], False, {}, {}

    def client(self):
        return cluster.Cluster(httpx.MockTransport(self.handle))

    def handle(self, request):
        if self.down:
            return httpx.Response(503)
        if request.url.path.endswith("/alerts"):
            return httpx.Response(200, json={"data": {"alerts": self.alerts}})
        kind = "bad" if '_class="5"' in request.url.params["query"] else "total"
        if request.url.path.endswith("query_range"):
            values = [[at.timestamp(), str(v)] for at, v in self.hourly.get(kind, {}).items()]
            result = [{"metric": {}, "values": values}] if values else []
        else:
            value = self.now.get(kind)
            result = [{"metric": {}, "value": [0, str(value)]}] if value is not None else []
        return httpx.Response(200, json={"data": {"result": result}})

    def fire(self, namespace, burn, kind="availability", since=None):
        labels = {"alertname": "x", "namespace": namespace, "burn": burn}
        self.alerts.append({
            "labels": labels | ({"kind": kind} if kind else {}), "state": "firing",
            "activeAt": (since or datetime.now(UTC)).isoformat().replace("+00:00", "Z"),
            "annotations": {"summary": f"{burn} burn"},
        })  # fmt: skip


@pytest.fixture
def prom(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "cluster_url", "https://cluster.test")
    return Prometheus()


@pytest.fixture
def live(world, db):  # noqa: F811
    """A service that runs in production, and ways to look at it."""
    artifact = world.build()
    for name in ("dev", "staging"):
        assert world.release(name, artifact)["state"] == "succeeded"
    world.artifact, world.sre = artifact, world.signed_in("sre").http
    world.first = produce(world, artifact)
    world.place = db.scalar(select(ServiceEnvironment).where(
        ServiceEnvironment.id == select(Deployment.service_environment_id)
        .where(Deployment.id == uuid.UUID(world.first)).scalar_subquery()))  # fmt: skip
    return world


def produce(world, artifact, seen=None, gates=None, **more):  # noqa: F811
    """Release to production, approved by another person."""
    reply = world.deploy(artifact, "production", **more)
    assert reply.status_code == 202, reply.text
    identifier = reply.json()["id"]
    world.step(identifier)
    waiting = world.sre.get("/api/v1/approvals").json()
    approval = next(a["id"] for a in waiting if a["deployment"]["id"] == identifier)
    url = f"/api/v1/approvals/{approval}/decision"
    assert world.sre.post(url, json={"decision": "approved"}).status_code == 200
    world.finish(identifier, seen, **({"gates": gates} if gates else {}))
    return identifier


def objective(world, client=None, **changes):  # noqa: F811
    body = {"service_id": str(world.service), "environment": "production",
            "kind": "availability", "objective": 99.0}  # fmt: skip
    return (client or world.http).post("/api/v1/slos", json=body | changes)


def spend(db, identifier, bad, total):
    hour = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    db.merge(SloMeasurement(slo_id=uuid.UUID(identifier), hour=hour, bad=bad, total=total))
    db.commit()


def test_an_objective_is_made_changed_and_removed(live, db):
    made = objective(live)
    assert made.status_code == 201, made.text
    item = made.json()
    assert item["remaining"] is None and item["policy"] == "unknown"
    assert objective(live).json()["code"] == "slo_exists"
    assert objective(live, kind="latency").status_code == 422
    assert objective(live, kind="latency", threshold_ms=300).status_code == 422
    assert objective(live, kind="latency", threshold_ms=250).status_code == 201
    assert objective(live, objective=100).status_code == 422
    url = f"/api/v1/slos/{item['id']}"
    changed = live.http.patch(url, json={"objective": 95, "window_days": 7})
    assert (changed.json()["objective"], changed.json()["window_days"]) == (95, 7)
    assert live.http.delete(url).status_code == 204
    assert live.http.get(f"{url}/budget").status_code == 404
    assert objective(live).status_code == 201  # a new one may take its place


def test_other_teams_neither_see_nor_change_objectives(live, signed_in):
    item = objective(live).json()
    stranger = signed_in("developer").http
    assert stranger.get("/api/v1/slos").json() == []
    assert objective(live, stranger, kind="latency", threshold_ms=250).status_code == 404
    for call in (lambda: stranger.get(f"/api/v1/slos/{item['id']}/budget"),
                 lambda: stranger.delete(f"/api/v1/slos/{item['id']}")):  # fmt: skip
        assert call().status_code == 404


def test_rules_reach_git_once(live, db):
    item = objective(live).json()
    name = f"rules/{live.place.namespace}.json"
    before = len(live.git.commits)
    service.publish(live.place.id, live.git.client)
    service.publish(live.place.id, live.git.client)
    assert len(live.git.commits) == before + 1  # the same rules are not written again
    held = json.loads(b64decode(live.git.files[name][0]))
    assert held["kind"] == "PrometheusRule" and item["id"] in json.dumps(held)
    assert live.http.get("/api/v1/slos").json()[0]["alerts_published"]
    live.http.delete(f"/api/v1/slos/{item['id']}")
    assert live.place.id in service.unpublished(db)
    service.publish(live.place.id, live.git.client)
    assert json.loads(b64decode(live.git.files[name][0]))["spec"]["groups"] == []
    db.rollback()
    assert live.place.id not in service.unpublished(db)


def test_an_updated_platform_renews_its_rules(live, db, monkeypatch):
    from app.workers import jobs

    asked = []
    monkeypatch.setattr(jobs, "enqueue_rules", lambda session, place: asked.append(place))
    objective(live)
    jobs.renew_rules()
    assert live.place.id in asked


def test_numbers_are_kept_by_the_hour_and_never_shrink(live, prom, db):
    identifier = objective(live).json()["id"]
    now = datetime.now(UTC).replace(minute=30, second=0, microsecond=0)
    hour = now.replace(minute=0)
    prom.hourly = {"total": {hour - HOUR: 1000, hour: 500}, "bad": {hour: 5}}
    prom.now = {"total": 100, "bad": 1}
    service.measure(prom.client, now)
    seen = live.http.get(f"/api/v1/slos/{identifier}/budget").json()
    assert seen["total"] == 1600 and seen["good"] == 1594
    assert seen["remaining"] == pytest.approx(1 - 6 / 16)
    assert seen["days"][-1]["remaining"] == pytest.approx(seen["remaining"])
    # The cluster was rebuilt, and Prometheus starts from nothing.
    prom.hourly, prom.now = {"total": {hour: 20}}, {"total": 10}
    service.measure(prom.client, now)
    assert live.http.get(f"/api/v1/slos/{identifier}/budget").json()["total"] == 1600
    prom.down = True
    with pytest.raises(Unreachable):
        service.measure(prom.client, now)
    assert db.scalar(select(Slo.measured_at).where(Slo.id == uuid.UUID(identifier))) == now


def test_the_budget_decides_what_may_go_to_production(live, db):
    identifier = objective(live).json()["id"]
    spend(db, identifier, 80, 10_000)  # 100 may fail, so a fifth is left
    place = f"/api/v1/services/{live.service}/environments/production"
    assert live.http.get(f"{place}/deployment").json()["budget"] == "careful"
    running = db.get(Deployment, uuid.UUID(live.first)).strategy
    refused = live.deploy(live.artifact, "production")
    if running == "canary":
        assert refused.status_code == 202
        live.http.post(f"/api/v1/deployments/{refused.json()['id']}/cancel")
    else:
        assert refused.json()["code"] == "error_budget_low"
    spend(db, identifier, 100, 10_000)
    assert live.deploy(live.artifact, "production").json()["code"] == "error_budget_used_up"
    # A reason alone is not enough. It takes an SRE.
    why = {"override_reason": "Fixes the outage"}
    assert live.deploy(live.artifact, "production", **why).status_code == 409
    assert live.deploy(live.artifact, "production", live.sre).status_code == 409
    assert live.deploy(live.artifact, "dev").status_code == 202  # only production is guarded
    assert live.deploy(live.artifact, "production", live.sre, **why).status_code == 202


# --- Incidents ---


def the_incident(world, state="open"):  # noqa: F811
    found = world.http.get(f"/api/v1/incidents?state={state}&service_id={world.service}").json()
    assert len(found["items"]) == 1, found
    return world.http.get(f"/api/v1/incidents/{found['items'][0]['id']}").json()


def test_one_outage_is_one_incident_with_the_release_behind_it(live, prom):
    namespace = live.place.namespace
    prom.fire(namespace, "fast")
    prom.fire(namespace, "fast", "latency")
    prom.fire(namespace, "down", None)
    prom.fire("someone-elses-namespace", "fast")
    for _ in range(3):
        service.detect(prom.client)
    seen = the_incident(live)
    assert seen["deployment_id"] == live.first
    assert (seen["severity"], seen["state"]) == (2, "detected")  # a tier 2 service
    assert seen["firing"] == ["down", "fast availability", "fast latency"]
    kinds = [e["kind"] for e in seen["events"]]
    assert kinds.count("alert") == 3 and kinds.count("deployment") == 1


@pytest.mark.parametrize("together", [False, True])
def test_an_incident_recovers_when_the_alerts_stay_away(live, prom, db, together):
    prom.fire(live.place.namespace, "fast")
    if together:  # a short total outage also spoils the last three days
        prom.fire(live.place.namespace, "slow")
    service.detect(prom.client)
    prom.down = True
    service.detect(prom.client)  # silence of the monitoring is not recovery
    assert the_incident(live)["firing"] == ["fast availability"]
    prom.down, prom.alerts = False, []
    prom.fire(live.place.namespace, "slow")  # keeps firing for hours
    service.detect(prom.client)
    assert the_incident(live)["recovered_at"] is None
    item = db.scalar(select(Incident).where(Incident.service_environment_id == live.place.id))
    item.quiet_since -= incidents.QUIET
    db.commit()
    service.detect(prom.client)
    service.detect(prom.client)
    seen = the_incident(live)
    assert seen["recovered_at"] and seen["firing"] == [] and seen["state"] == "detected"


def test_a_slow_leak_lasts_as_long_as_its_own_alert(live, prom):
    prom.fire(live.place.namespace, "slow")
    for _ in range(2):
        service.detect(prom.client)
        assert the_incident(live)["firing"] == ["slow availability"]
    prom.fire(live.place.namespace, "fast")  # it became worse
    service.detect(prom.client)
    seen = the_incident(live)
    assert seen["firing"] == ["fast availability"]
    assert "No longer firing" not in str(seen["events"])


def move(client, seen, state, **more):
    return client.post(f"/api/v1/incidents/{seen['id']}/transition", json={"state": state} | more)


def test_the_way_through_an_incident(live, prom, db, signed_in):
    prom.fire(live.place.namespace, "fast")
    service.detect(prom.client)
    seen = the_incident(live)
    assert move(live.http, seen, "resolved").json()["code"] == "not_possible"
    assert move(signed_in("developer").http, seen, "acknowledged").status_code == 404
    acknowledged = move(live.sre, seen, "acknowledged").json()
    assert acknowledged["lead"] and acknowledged["acknowledged_at"]
    assert move(live.http, seen, "investigating").status_code == 200
    url = f"/api/v1/incidents/{seen['id']}"
    assert live.http.post(f"{url}/notes", json={"message": "It is the disk"}).status_code == 201
    assert move(live.http, seen, "resolved").json()["code"] == "still_firing"
    prom.alerts = []
    service.detect(prom.client)
    db.scalar(select(Incident).where(Incident.id == uuid.UUID(seen["id"]))
              ).quiet_since -= incidents.QUIET  # fmt: skip
    db.commit()
    service.detect(prom.client)
    assert move(live.http, seen, "resolved", message="Disk replaced").status_code == 200
    # The same trouble a little later is the same incident.
    prom.fire(live.place.namespace, "fast")
    service.detect(prom.client)
    again = the_incident(live)
    assert (again["id"], again["state"]) == (seen["id"], "investigating")
    prom.alerts = []
    service.detect(prom.client)
    db.expire_all()
    db.scalar(select(Incident).where(Incident.id == uuid.UUID(seen["id"]))
              ).quiet_since -= incidents.QUIET  # fmt: skip
    db.commit()
    service.detect(prom.client)
    assert move(live.http, seen, "resolved").status_code == 200
    # A serious incident is closed with a finished report, and not before.
    assert move(live.http, seen, "closed").json()["code"] == "report_needed"
    draft = live.http.get(f"{url}/report").json()
    assert not draft["saved"] and "It is the disk" in draft["text"]
    refused = live.http.put(f"{url}/report", json={"text": draft["text"]})
    assert refused.json()["code"] == "report_unfinished"
    done = draft["text"].replace("\nTODO\n", "\nWritten.\n")
    assert live.http.put(f"{url}/report", json={"text": done}).json()["saved"]
    assert move(live.http, seen, "closed").json()["next_states"] == []
    assert live.http.put(f"{url}/report", json={"text": done}).status_code == 409


def test_a_failed_release_opens_and_ends_its_own_incident(live):
    bad = live.build()
    for name in ("dev", "staging"):
        live.release(name, bad)
    identifier = produce(live, bad, gates=BAD)
    assert live.state(identifier)["state"] in ("rolling_back", "rolled_back", "rollback_failed")
    seen = the_incident(live)
    assert (seen["source"], seen["deployment_id"]) == ("release", identifier)


def test_a_person_can_open_an_incident(live, prom, signed_in):
    body = {"service_id": str(live.service), "environment": "production",
            "title": "Checkout is slow", "severity": 3}  # fmt: skip
    future = (datetime.now(UTC) + HOUR).isoformat()
    url = "/api/v1/incidents"
    assert signed_in("developer").http.post(url, json=body).status_code == 404
    assert live.http.post(url, json=body | {"started_at": future}).status_code == 422
    started = (datetime.now(UTC) - HOUR).isoformat()
    made = live.http.post(url, json=body | {"started_at": started})
    assert made.status_code == 201, made.text
    assert live.http.post(url, json=body).json()["code"] == "incident_open"
    prom.fire(live.place.namespace, "fast")
    service.detect(prom.client)
    seen = the_incident(live)
    assert seen["id"] == made.json()["id"] and seen["severity"] == 2  # it became worse
    lower = live.http.post(f"{url}/{seen['id']}/severity",
                           json={"severity": 4, "reason": "Only the test user"})  # fmt: skip
    assert lower.json()["severity"] == 4


def test_the_database_protects_the_timeline_and_the_report_rule(live, prom, db):
    prom.fire(live.place.namespace, "fast")
    service.detect(prom.client)
    seen = the_incident(live)
    close = f"UPDATE incidents SET state = 'closed' WHERE id = '{seen['id']}'"
    for statement in ("UPDATE incident_events SET message = 'x'", "DELETE FROM incident_events",
                      close):  # fmt: skip
        with pytest.raises(Exception) as caught:
            db.execute(text(statement))
        assert isinstance(caught.value.orig, psycopg.Error)
        db.rollback()


def test_dora_counts_production_without_tests(live, prom):
    url = f"/api/v1/analytics/dora?service_id={live.service}"
    assert live.http.get(url).json()["changes"] == 1
    live.deploy(live.artifact, "dev", test=True)
    again = produce(live, live.artifact, test=True, override_reason="again")
    assert live.state(again)["state"] == "succeeded"
    seen = live.http.get(url).json()
    assert (seen["changes"], seen["failures"]) == (1, 0)
    # The outage that a test caused is no more real than the test.
    prom.fire(live.place.namespace, "fast")
    service.detect(prom.client)
    assert the_incident(live)["deployment_id"] == again
    assert live.http.get(url).json()["incidents"] == 0
    seen = live.http.get(f"{url}&include_tests=true").json()
    assert (seen["changes"], seen["incidents"]) == (2, 1)


def test_dora_counts_incidents_that_no_release_caused(live):
    body = {"service_id": str(live.service), "environment": "production",
            "title": "A disk is full", "severity": 3}  # fmt: skip
    assert live.http.post("/api/v1/incidents", json=body).status_code == 201
    url = f"/api/v1/analytics/dora?service_id={live.service}"
    assert live.http.get(url).json()["incidents"] == 1
