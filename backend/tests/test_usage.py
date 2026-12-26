import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from app.applications.models import Service
from app.audit.service import AuditLog
from app.core.config import get_settings
from app.creations.models import Creation
from app.deployments import settings as chart
from app.deployments.models import ServiceEnvironment
from app.environments import cluster
from app.environments.cluster import Unreachable
from app.infrastructure.models import InfrastructureResource
from app.templates.models import Template, TemplateVersion
from app.usage import forecast, rules, service
from app.usage.models import Recommendation, Usage, UsageHour
from app.usage.rules import Facts
from tests.test_deployments import world  # noqa: F401

NOW = datetime.now(UTC).replace(minute=10, second=0, microsecond=0)
THIS = NOW.replace(minute=0)
HOUR = timedelta(hours=1)


class Clock(datetime):
    """Stands still. Otherwise these tests fail when a full hour passes while they run."""

    @classmethod
    def now(cls, tz=None):
        return NOW


# --- Rules, with numbers worked out by hand ---


def judge(facts, worker=False, environment="production", **changed):
    settings = chart.ServiceSettings.model_validate(
        {"strategy": "rolling" if worker else "canary", "replicas": 1} | changed)  # fmt: skip
    found = rules.suggestions(facts, settings, environment=environment, worker=worker, tier=2)
    return {one.rule: one for one in found}


QUIET = {"hours": 168, "requests": [5.0] * 168}


@pytest.mark.parametrize(("facts", "settings", "rule", "changes"), [
    # 170 of 192 MB is 89%. 170 / 0.7 = 243, rounded up to 256.
    (Facts(memory_p95_mb=170), {}, "memory-risk", {"memory_mb": 256}),
    # Nothing above 1024 exists.
    (Facts(memory_p95_mb=1000), {"memory_mb": 1024}, "memory-risk", {}),
    # It reserves 256 and used 40, below 77. 40 * 1.3 * 2 = 104, rounded up to 128.
    (Facts(memory_p95_mb=40, **QUIET), {"memory_mb": 512}, "memory-unused", {"memory_mb": 128}),
    # 20 of 200 is 10%. 20 * 1.3 = 26, rounded up to 30.
    (Facts(cpu_p95_m=20, **QUIET), {"cpu_request_m": 200}, "cpu-unused", {"cpu_request_m": 30}),
    (Facts(throttled=0.2), {"cpu_request_m": 100}, "cpu-throttled", {"cpu_request_m": 150}),
    (Facts(hours=168, requests=[0.0] * 168), {}, "idle", {}),
])  # fmt: skip
def test_each_rule_applies(facts, settings, rule, changes):
    found = judge(facts, **settings)
    assert list(found) == [rule]
    assert found[rule].changes == changes


def test_varying_load():
    # Nights with 1 request each second, days with 9.
    facts = Facts(hours=168, requests=[1.0] * 84 + [9.0] * 84)
    one = judge(facts, replicas=3)["load-varies"]
    assert "1.0 and 9.0" in one.evidence
    assert one.changes["autoscaling"] == {
        "enabled": True, "min": 3, "max": 6, "cpu_percent": 70}  # fmt: skip
    enabled = {"autoscaling": {"enabled": True, "min": 2, "max": 4}}
    assert not judge(facts, **enabled)


@pytest.mark.parametrize(("facts", "settings"), [
    (Facts(), {}),  # nothing measured
    (Facts(memory_p95_mb=163), {}),  # 84.9%
    (Facts(memory_p95_mb=29, **QUIET), {}),  # 30.2% of 96
    (Facts(hours=159, memory_p95_mb=5, cpu_p95_m=1, requests=[0.0] * 159), {}),  # not a week yet
    (Facts(cpu_p95_m=15, **QUIET), {}),  # exactly 30% of 50
    (Facts(throttled=0.1), {}),
    (Facts(hours=168, requests=[3.0] * 84 + [9.0] * 84), {}),  # exactly three times
    (Facts(hours=168, requests=[1.0] * 160 + [50.0] * 8), {}),  # a few strange hours
    (Facts(hours=168, requests=[0.01] * 84 + [0.5] * 84), {}),  # hardly any visitors
])  # fmt: skip
def test_no_rule_applies(facts, settings):
    assert judge(facts, **settings) == {}


def test_what_the_platform_would_refuse_is_not_offered():
    # Ten pods of 512 MB, twice during a release, are more than production allows.
    one = judge(Facts(throttled=0.5), environment="dev", replicas=5, cpu_request_m=100)
    assert one["cpu-throttled"].changes == {}
    assert "not possible here" in one["cpu-throttled"].text


def test_a_worker_has_no_visitors():
    assert judge(Facts(hours=168, requests=[0.0] * 168), worker=True) == {}


# --- Counting ---


class Numbers:
    """Prometheus, answering by the name of the metric that a question is about."""

    def __init__(self):
        self.series, self.down, self.asked = {}, False, 0

    def set(self, word, labels, value):
        self.series.setdefault(word, []).append((labels, value))

    def handle(self, request):
        self.asked += 1
        if self.down:
            return httpx.Response(503)
        params = request.url.params
        query, result = params["query"], []
        word = next((w for w in self.series if w in query), None)
        start, end = float(params.get("start", 0)), float(params.get("end", 0))
        times = [start + n * 3600 for n in range(int((end - start) / 3600) + 1)]
        for labels, value in self.series.get(word, []):
            made = [(t, value(t) if callable(value) else value) for t in times]
            values = [[t, str(v)] for t, v in made if v is not None]
            result.append({"metric": labels, "values": values, "value": [end, str(made[-1][1])]})
        return httpx.Response(200, json={"status": "success", "data": {"result": result}})


@pytest.fixture
def numbers(db, superuser, monkeypatch):
    fake, settings, real = Numbers(), get_settings(), cluster.Cluster
    monkeypatch.setattr(settings, "cluster_url", "https://cluster.invalid")
    monkeypatch.setattr(settings, "cluster_token", type(settings.cluster_token)("reader"))
    fake.cluster = lambda: real(httpx.MockTransport(fake.handle))
    monkeypatch.setattr("app.usage.router.Cluster", fake.cluster)
    monkeypatch.setattr("app.usage.router.datetime", Clock)
    superuser.execute("TRUNCATE recommendations, resource_usage, usage_hours")
    db.commit()
    return fake


@pytest.fixture
def used(world, numbers):  # noqa: F811
    world.release()
    world.namespace = f"{world.slug}-dev"
    pod = {"namespace": world.namespace, "name": f"{world.slug}-1"}
    numbers.set("sum(count_over_time", {}, 1.0)
    numbers.set("container_cpu_usage", pod, 720.0)  # seconds in an hour: 0.2 cores
    numbers.set('resource="cpu"', pod, 0.05)
    numbers.set("working_set", pod, 0.5 * 2**30)
    numbers.set('resource="memory"', pod, 0.25 * 2**30)
    numbers.set("transmit", pod, 2 * 2**30)
    return world


def rows(db, slug):
    db.rollback()
    return list(db.execute(select(Usage).join(
        ServiceEnvironment, ServiceEnvironment.id == Usage.service_environment_id)
        .where(ServiceEnvironment.namespace == f"{slug}-dev")
        .order_by(Usage.hour)).scalars())  # fmt: skip


def test_every_hour_is_counted_once(used, numbers, db):
    assert service.roll_up(numbers.cluster, NOW) == 14 * 24
    found = rows(db, used.slug)
    assert len(found) == 14 * 24 and found[-1].hour == THIS - HOUR
    assert found[0].cpu_used == pytest.approx(0.2)
    assert found[0].memory_used == pytest.approx(0.5)
    assert found[0].storage == 0
    assert service.roll_up(numbers.cluster, NOW) == 0
    assert service.roll_up(numbers.cluster, NOW + HOUR) == 1
    assert len(rows(db, used.slug)) == 14 * 24 + 1


def test_silent_monitoring_is_not_no_use(used, numbers, db):
    numbers.down = True
    with pytest.raises(Unreachable):
        service.roll_up(numbers.cluster, NOW)
    assert rows(db, used.slug) == []
    assert used.http.get("/api/v1/analytics/resources").json()["measured"] is None
    numbers.down = False
    numbers.series["sum(count_over_time"] = [({}, 0.25)]
    service.roll_up(numbers.cluster, NOW)
    assert db.scalar(select(UsageHour.measured).limit(1)) == 0.25
    assert used.http.get("/api/v1/analytics/resources").json()["measured"] == pytest.approx(0.25)


def test_data_counts_for_the_service_that_asked_for_it(used, numbers, db):
    place = db.scalar(
        select(ServiceEnvironment).where(ServiceEnvironment.namespace == used.namespace)
    )
    short = f"d{uuid.uuid4().hex[:6]}"
    long = f"{short}-cache"
    for name in (short, long):
        db.add(
            InfrastructureResource(
                service_id=place.service_id,
                module="postgres-database",
                environment_id=place.environment_id,
                name=name,
                inputs={},
            )
        )
    db.commit()
    find = service.owners(db)
    assert find("data-dev", f"{short}-1") == place.id
    assert find("data-dev", f"data-{long}-0") == place.id
    assert find("data-dev", "somebody-else-1") is None
    assert find("data-staging", f"{short}-1") is None
    assert find("kube-system", "x") is None


# --- Cost ---


def test_cost_is_the_larger_of_reserved_and_used(used, numbers, signed_in):
    service.roll_up(numbers.cluster, NOW)
    seen = used.http.get("/api/v1/analytics/resources?days=1").json()
    (item,) = [i for i in seen["items"] if i["service"] == used.slug]
    # Used more than reserved, for both: 24 h * (0.2 * 0.03 + 0.5 * 0.004) + 48 GiB * 0.09
    assert item["cost"] == pytest.approx(24 * (0.006 + 0.002) + 48 * 0.09)
    assert item["cpu_used"] == pytest.approx(4.8) and item["cpu_requested"] == pytest.approx(1.2)
    assert sum(d["cost"] for d in seen["by_day"]) == pytest.approx(item["cost"])
    assert seen["rates"]["currency"] == "USD" and not seen["mixed_currencies"]
    other = signed_in("developer").http.get("/api/v1/analytics/resources").json()
    assert other["items"] == [] and all(d["cost"] == 0 for d in other["by_day"])


def test_new_prices_leave_the_past_alone(used, numbers, signed_in, superuser):
    service.roll_up(numbers.cluster, NOW)
    before = used.http.get("/api/v1/analytics/resources?days=1").json()["items"]
    body = {"currency": "EUR", "cpu_core_hour": "1", "memory_gib_hour": "1",
            "storage_gib_month": "1", "sent_gib": "1"}  # fmt: skip
    assert used.http.post("/api/v1/analytics/rates", json=body).status_code == 403
    engineer = signed_in("platform_engineer").http
    try:
        made = engineer.post("/api/v1/analytics/rates", json=body)
        assert made.status_code == 201
        assert datetime.fromisoformat(made.json()["valid_from"]) > NOW
        assert engineer.post("/api/v1/analytics/rates", json=body).status_code == 409
        assert (
            engineer.post(
                "/api/v1/analytics/rates", json=body | {"cpu_core_hour": "-1"}
            ).status_code
            == 422
        )
        after = used.http.get("/api/v1/analytics/resources?days=1").json()["items"]
        assert after == before
        assert used.http.get("/api/v1/analytics/rates").json()["currency"] == "USD"
    finally:
        superuser.execute("DELETE FROM rate_cards WHERE valid_from > %s", [NOW])


def test_quotas(used, numbers):
    for kind, value in (("used", 0.1), ("hard", 1)):
        numbers.set("resourcequota", {"namespace": used.namespace, "resource": "requests.cpu",
                                      "type": kind}, value)  # fmt: skip
        numbers.set("resourcequota", {"namespace": "stranger-dev", "resource": "requests.cpu",
                                      "type": kind}, value)  # fmt: skip
    seen = used.http.get("/api/v1/analytics/quotas").json()
    assert seen["known"] is True
    assert [(i["service"], i["used"], i["limit"]) for i in seen["items"]] == [(used.slug, 0.1, 1)]
    numbers.down = True
    assert used.http.get("/api/v1/analytics/quotas").json() == {"known": False, "items": []}


# --- Suggestions ---


def risky(world, numbers, used_mb=180):  # noqa: F811
    numbers.series = {"quantile_over_time(0.95, container_memory":
                      [({"namespace": f"{world.slug}-dev"}, float(used_mb))]}  # fmt: skip
    service.advise(numbers.cluster, NOW)
    found = world.http.get("/api/v1/analytics/recommendations").json()
    return [item for item in found if item["service"] == world.slug]


def test_accepting_makes_an_ordinary_change(used, numbers, db, signed_in):
    (item,) = risky(used, numbers)
    assert item["rule"] == "memory-risk" and item["can_accept"]
    assert risky(used, numbers)[0]["id"] == item["id"]  # renewed, not repeated
    path = f"/api/v1/analytics/recommendations/{item['id']}"
    assert signed_in("developer").http.post(f"{path}/accept").status_code == 404
    assert signed_in("security_engineer").http.post(f"{path}/accept").status_code == 403

    settings = f"/api/v1/services/{used.service}/environments/dev/config"
    used.http.post(settings, json={"values": {"replicas": 2}, "note": "mine"})
    done = used.http.post(f"{path}/accept").json()
    assert done["status"] == "accepted" and done["config_version"]
    current = used.http.get(settings).json()["current"]
    assert current["values"] == {"replicas": 2, "memory_mb": 288}  # the team's own change stays
    assert current["version"] == done["config_version"]
    assert current["note"].startswith("Suggested: Raise the memory limit to 288 MB")
    assert used.http.post(f"{path}/accept").status_code == 409
    actions = db.scalars(select(AuditLog.action).order_by(AuditLog.seq.desc()).limit(2)).all()
    assert set(actions) == {"recommendation.accepted", "config.changed"}

    # Until it is released the old settings still run. Nobody is asked twice.
    assert risky(used, numbers) == []
    used.release()
    file = used.git.content(f"services/{used.slug}/dev.json")
    assert file["values"]["resources"]["limits"]["memory"] == "288Mi"
    assert risky(used, numbers) == []


def test_turning_one_down(used, numbers):
    (item,) = risky(used, numbers)
    path = f"/api/v1/analytics/recommendations/{item['id']}/dismiss"
    assert used.http.post(path, json={"comment": "no"}).status_code == 422
    done = used.http.post(path, json={"comment": "The peak was a test"}).json()
    assert (done["status"], done["comment"]) == ("dismissed", "The peak was a test")
    assert risky(used, numbers) == []
    service.advise(numbers.cluster, NOW + timedelta(days=31))
    found = used.http.get("/api/v1/analytics/recommendations").json()
    assert [i["service"] for i in found] == [used.slug]


def test_one_that_no_longer_applies_goes_away(used, numbers, db):
    (item,) = risky(used, numbers)
    numbers.series = {}  # nothing measured: that proves nothing
    service.advise(numbers.cluster, NOW)
    assert db.get(Recommendation, uuid.UUID(item["id"])).status == "open"
    assert risky(used, numbers, used_mb=100) == []
    db.rollback()
    assert db.get(Recommendation, uuid.UUID(item["id"])).status == "outdated"


def test_a_week_is_counted_from_measured_hours(used, numbers, db):
    service.roll_up(numbers.cluster, NOW)
    numbers.set("quantile_over_time(0.95, container_memory", {"namespace": used.namespace}, 100.0)
    numbers.set("envoy_cluster", {"namespace": used.namespace},
                lambda at: 2.0 if at > (THIS - 24 * HOUR).timestamp() else None)  # fmt: skip
    numbers.series = {k: v for k, v in numbers.series.items() if "quantile" in k or "envoy" in k}
    with numbers.cluster() as api:
        seen = service.facts(api, db, NOW)[used.namespace]
    assert seen.hours == 168 and len(seen.requests) == 168
    assert sum(seen.requests) == 2.0 * 24


# --- Teams, waste and the next month ---


def test_what_was_reserved_and_never_used(used, numbers):
    numbers.series["working_set"] = [({"namespace": used.namespace, "name": "x"}, 0.05 * 2**30)]
    service.roll_up(numbers.cluster, NOW)
    seen = used.http.get("/api/v1/analytics/resources?days=1").json()
    (item,) = seen["items"]
    assert item["namespace"] == used.namespace
    # Memory: 0.25 reserved, 0.05 used. Processor: 0.05 reserved, 0.2 used.
    assert item["unused"] == pytest.approx(24 * 0.2 * 0.004)
    assert item["beyond"] == pytest.approx(24 * 0.15 * 0.03)
    assert seen["teams"] == [{"team": "Team", "cost": item["cost"], "unused": item["unused"]}]


def test_the_next_month_by_hand():
    assert forecast.month([(1.0, 1.0)] * 6 + [(9.0, 0.5)] * 5) is None  # six good days
    week = forecast.month([(2.0, 1.0)] * 7)
    assert (week.expected, week.low, week.high, week.days) == (60, None, None, 7)
    assert forecast.month([(0.9, 0.9)] * 7).expected == pytest.approx(30)  # the gap counts too
    grown = forecast.month([(1.0, 1.0)] * 7 + [(3.0, 1.0)] * 7)
    assert (grown.expected, grown.low, grown.high) == (90, 30, 90)


def test_the_next_month_needs_measured_days(used, numbers):
    url = "/api/v1/analytics/resources?days=1"
    assert used.http.get(url).json()["forecast"] is None
    service.roll_up(numbers.cluster, NOW)
    seen = used.http.get(url).json()
    assert seen["forecast"]["days"] == 13  # fourteen days back begins in the middle of a day
    assert seen["forecast"]["expected"] == pytest.approx(30 * seen["items"][0]["cost"])


# --- From a template to production ---


def test_the_way_from_a_template(world, db, signed_in):  # noqa: F811
    url = "/api/v1/analytics/golden-path"
    seen = world.http.get(url).json()
    assert (seen["started"], seen["without_template"]) == (0, 1)
    template = Template(slug=uuid.uuid4().hex[:20], name="Way", description="", runtime="python")
    db.add(template)
    db.flush()
    old, new = (TemplateVersion(template_id=template.id, version=v, commit_sha="a" * 40)
                for v in ("1.9.0", "1.10.0"))  # fmt: skip
    db.add_all([old, new])
    db.flush()
    here = db.get(Service, uuid.UUID(world.service))
    here.template_version_id = old.id
    begun = datetime.now(UTC) - 2 * HOUR
    db.add(Creation(service_id=here.id, template_version_id=old.id, status="succeeded",
                    requested_by=uuid.UUID(world.owner.id), description="",
                    created_at=begun))  # fmt: skip
    db.commit()
    world.release(test=True)  # a trial is no first release
    assert world.http.get(url).json()["released"] == 0
    world.release()
    seen = world.http.get(url).json()
    assert (seen["started"], seen["created"], seen["released"], seen["production"]) == (1, 1, 1, 0)
    assert seen["first_release_median"] == pytest.approx(7200, abs=120)
    assert seen["first_production_median"] is None
    assert {"template": "Way", "services": 1, "newest": 0} in seen["templates"]
    here.template_version_id = new.id
    db.commit()
    seen = world.http.get(url).json()
    assert {"template": "Way", "services": 1, "newest": 1} in seen["templates"]
    other = signed_in("developer").http.get(url).json()
    assert other["started"] == 0 and all(t["services"] == 0 for t in other["templates"])


def test_what_of_the_interface_is_used(used, numbers, monkeypatch):
    monkeypatch.setattr("app.usage.path.Cluster", numbers.cluster)
    url = "/api/v1/analytics/api-usage"
    numbers.set('code=~"5.."', {"method": "GET", "route": "/a"}, 2.2)
    numbers.set("idp_http_request_duration", {"method": "GET", "route": "/a"}, 40.4)
    numbers.set("idp_http_request_duration", {"method": "POST", "route": "/b"}, 90)
    numbers.set("idp_http_request_duration", {"method": "GET", "route": "/c"}, 0.2)
    seen = used.http.get(url).json()
    assert [(i["route"], i["requests"], i["failed"]) for i in seen["items"]] == [
        ("/b", 90, 0), ("/a", 40, 2)]  # fmt: skip
    numbers.down = True
    assert used.http.get(url).json() == {"known": False, "days": 7, "items": []}
