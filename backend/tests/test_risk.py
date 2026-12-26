import io
import json
import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select, text

import app
from app.core.config import get_settings
from app.creations.github import GitHub
from app.deployments.models import Deployment, DeploymentEvent, ServiceEnvironment
from app.risk import model, quality, service
from app.risk.models import Prediction
from app.usage.models import Usage, UsageHour
from tests.test_deployments import BAD, world  # noqa: F401


def fail(world):  # noqa: F811
    """A release whose checks fail until the platform goes back, and works again then."""
    identifier = world.deploy(world.build()).json()["id"]
    while world.state(identifier)["state"] != "rolling_back":
        world.step(identifier, gates=BAD)
    return world.finish(identifier)


def test_the_platform_calculates_what_the_training_did():
    held, _ = model.held()
    assert held["trained_on"] == "synthetic"
    for example in held["examples"]:
        assert model.predict(example["features"]) == pytest.approx(example["expected"], abs=1e-4)
        assert sum(model.predict(example["features"])) == pytest.approx(1)


def test_releases_know_nothing_about_the_model():
    """An import would be the first step to a release that depends on a guess."""
    for file in (Path(app.__file__).parent / "deployments").glob("*.py"):
        assert not re.search(r"\brisk\b", file.read_text("utf-8")), file.name


def compared(status=200):
    files = [{"filename": "app/main.py", "changes": 30}, {"filename": "uv.lock", "changes": 12}]

    def handle(request):
        if "/compare/" in request.url.path:
            return httpx.Response(status, json={"files": files})
        return httpx.Response(200, json={"id": 7, "token": "t"})

    return lambda: GitHub(httpx.MockTransport(handle))


@pytest.fixture
def judged(world, db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(get_settings(), "risk_estimates", True)
    world.release()
    place = db.scalar(select(ServiceEnvironment).where(
        ServiceEnvironment.namespace == f"{world.slug}-dev"))  # fmt: skip
    hour = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    if not db.get(UsageHour, hour):
        db.add(UsageHour(hour=hour, measured=1))
        db.flush()
    db.add(Usage(service_environment_id=place.id, hour=hour, cpu_used=0, cpu_requested=0, storage=0,
                 memory_used=0.05, memory_requested=0.1, received=0, sent=0))  # fmt: skip
    db.commit()
    plain = world.build

    def build():
        made = plain()
        db.execute(text("UPDATE pipeline_runs SET finished_at = started_at + interval '90 seconds' "
                        "WHERE service_id = :s"), {"s": world.service})  # fmt: skip
        db.commit()
        return made

    world.build = build
    return world


def newest(world, db):  # noqa: F811
    db.rollback()
    db.expire_all()  # a rollback without a transaction keeps old copies
    return db.execute(
        select(Prediction, Deployment).join(Deployment, Deployment.id == Prediction.deployment_id)
        .join(ServiceEnvironment, ServiceEnvironment.id == Deployment.service_environment_id)
        .where(ServiceEnvironment.service_id == world.service)
        .order_by(Deployment.id.desc()).limit(1)).one()  # fmt: skip


def test_an_estimate_uses_only_what_was_known_before(judged, db):
    seen = fail(judged)  # nobody knew that before
    assert seen["state"] == "rolled_back"
    service.estimate(compared())
    prediction, deployment = newest(judged, db)
    assert str(deployment.id) == seen["id"]
    assert prediction.features == {
        "changed_files": 2, "modified_services": 1, "failure_rate": 0, "test_failures": 0,
        "changed_lines": 42, "dependency_changes": 1, "rollback_rate": 0, "build_seconds": 90,
        "memory_share": 0.25, "incidents": 0}  # fmt: skip
    advice = judged.http.get(f"/api/v1/deployments/{seen['id']}/risk").json()
    assert advice["level"] == max(prediction.probabilities, key=prediction.probabilities.get)
    assert advice["shadow"] and advice["trained_on"] == "synthetic"
    # A day later the truth is written next to it.
    db.execute(text("UPDATE deployments SET finished_at = now() - interval '2 days' WHERE id = :i"),
               {"i": seen["id"]})  # fmt: skip
    db.commit()
    service.compare()
    assert newest(judged, db)[0].actual_outcome == "high"


def test_what_is_not_known_is_not_guessed(judged, db):
    seen = judged.release("dev", judged.build())
    service.estimate(compared(status=500))
    advice = judged.http.get(f"/api/v1/deployments/{seen['id']}/risk").json()
    assert advice["level"] is None
    assert set(advice["missing"]) >= {"changed_files", "changed_lines"}


def test_switching_it_off_or_breaking_it_changes_no_release(judged, db, monkeypatch):
    def way(seen):
        db.rollback()
        events = db.execute(select(DeploymentEvent.state, DeploymentEvent.message).where(
            DeploymentEvent.deployment_id == seen["id"]).order_by(DeploymentEvent.seq))  # fmt: skip
        clean = [(s, re.sub(r"[0-9a-f-]{7,}", "x", m)) for s, m in events]
        return seen["state"], seen["reason"], seen["actions"], clean

    def with_model(switched_on, broken=False):
        monkeypatch.setattr(get_settings(), "risk_estimates", switched_on)
        if broken:
            monkeypatch.setattr(model, "predict", lambda _: 1 / 0)
        found = []
        for release in (lambda: judged.release("dev", judged.build()), lambda: fail(judged)):
            seen = release()
            found.append(way(seen))
            if switched_on:
                service.estimate(compared())
                known = {str(i) for i in db.scalars(select(Prediction.deployment_id))}
                assert (seen["id"] in known) != broken
        return found

    off = with_model(False)
    assert [state for state, *_ in off] == ["succeeded", "rolled_back"]
    assert with_model(True) == off
    assert with_model(True, broken=True) == off


def test_other_teams_do_not_see_it(judged, signed_in):
    seen = judged.release("dev", judged.build())
    url = f"/api/v1/deployments/{seen['id']}/risk"
    assert signed_in("developer").http.get(url).status_code == 404


def test_it_is_off_by_default(world, monkeypatch):  # noqa: F811
    assert type(get_settings()).model_fields["risk_estimates"].default is False
    seen = world.release()
    answer = world.http.get(f"/api/v1/deployments/{seen['id']}/risk").json()
    assert answer["enabled"] is False and answer["level"] is None


def test_one_strange_release_does_not_hold_up_the_others(judged, db, monkeypatch):
    strange, fine = judged.release("dev", judged.build()), judged.release("dev", judged.build())
    plain = service.features

    def sometimes(session, deployment, api):
        if str(deployment.id) == strange["id"]:
            raise ValueError("strange")
        return plain(session, deployment, api)

    monkeypatch.setattr(service, "features", sometimes)
    service.estimate(compared())
    known = {str(i) for i in db.scalars(select(Prediction.deployment_id))}
    assert fine["id"] in known and strange["id"] not in known


# --- Was it right? ---


def test_the_measures_by_hand():
    usual = {"edges": [1, 5], "share": [0.5, 0.3, 0.2]}
    same = [1] * 5 + [2] * 3 + [9] * 2
    assert quality.drift(usual, same) == pytest.approx(0)
    assert quality.drift(usual, [9] * 10) > quality.CHANGED
    # Two were 90% sure and one was right: 0.4 away. Two were 50% sure and one was right: exact.
    seen = quality.calibration([(0.9, True), (0.9, False), (0.5, True), (0.5, False)])
    assert seen == pytest.approx(0.2)
    assert quality.calibration([]) is None
    assert not quality.enough(Counter(low=290, medium=50, high=49))
    assert quality.enough(Counter(low=200, medium=50, high=50))


def test_estimates_are_judged_by_what_happened(judged, db, signed_in):
    url = "/api/v1/analytics/risk-model"
    good, bad = judged.release("dev", judged.build()), fail(judged)
    trial = judged.release("dev", judged.build(), test=True)
    service.estimate(compared())
    assert judged.http.get(url).json()["outcomes"] == {}  # nobody knows yet
    ids = [good["id"], bad["id"], trial["id"]]
    db.execute(text("UPDATE deployments SET finished_at = now() - interval '2 days' "
                    "WHERE id = ANY(CAST(:i AS uuid[]))"), {"i": ids})  # fmt: skip
    db.execute(text("UPDATE deployments SET override_reason = 'it had to go out' WHERE id = :i"),
               {"i": bad["id"]})  # fmt: skip
    db.commit()
    service.compare()
    seen = judged.http.get(url).json()
    assert seen["outcomes"] == {"low": 1, "high": 1} and not seen["enough"]
    assert (seen["judged"], seen["right_without_model"], seen["high"]) == (2, 1, 1)
    assert seen["overrides"] == {"releases": 1, "went_wrong": 1}
    assert seen["drift"] == []  # two releases say nothing about a change
    assert signed_in("developer").http.get(url).json()["outcomes"] == {}

    out = io.StringIO()
    db.rollback()
    assert "releases, version" in quality.export(db, out)
    lines = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [line["at"] for line in lines] == sorted(line["at"] for line in lines)
    assert set(lines[0]) == {"at", "ended", "features", "outcome", "guess", "model"}
    assert judged.slug not in out.getvalue() and judged.owner.email not in out.getvalue()


def test_a_change_of_the_inputs_is_noticed(judged, db, monkeypatch):
    monkeypatch.setattr(quality, "RECENT", 2)
    judged.release("dev", judged.build())
    judged.release("dev", judged.build())
    service.estimate(compared())
    seen = judged.http.get("/api/v1/analytics/risk-model").json()["drift"]
    assert {one["input"] for one in seen} == set(model.held()[0]["features"])
    assert any(one["changed"] for one in seen)


def test_nothing_to_judge_when_it_is_off(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(get_settings(), "risk_estimates", False)
    assert world.http.get("/api/v1/analytics/risk-model").json()["enabled"] is False
