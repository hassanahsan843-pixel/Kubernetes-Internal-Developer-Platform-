import json
import uuid
from base64 import b64decode, b64encode
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import psycopg
import pytest
from sqlalchemy import select, text

from app.core.config import get_settings
from app.creations.github import GitHub
from app.deployments import drift, gitops, observe
from app.deployments import service as engine
from app.deployments import settings as chart
from app.deployments.models import (
    Deployment,
    DeploymentEvent,
    DriftEvent,
    ServiceEnvironment,
)
from app.deployments.observe import Seen
from app.environments.cluster import Unreachable
from app.pipelines import evidence
from app.pipelines.models import Artifact, PipelineRun
from tests.conftest import key, unique
from tests.test_environments import FakeCluster

GOOD = [{"stage": "Final check", "name": "error rate", "result": "pass", "value": 0, "limit": 1}]
BAD = [GOOD[0] | {"result": "fail", "value": 5}]
NO_DATA = [GOOD[0] | {"result": "unknown", "value": None}]


class Crash(Exception):
    """The worker dies here."""


class FakeGit:
    """The GitOps repository, with the one rule that matters: no blind overwrites."""

    def __init__(self):
        self.files, self.commits, self.crash = {}, [], None

    def client(self):
        return GitHub(httpx.MockTransport(self.handle))

    def handle(self, request):
        path = request.url.path
        if path.startswith(("/orgs/", "/app/")):
            return httpx.Response(200, json={"id": 7, "token": "t"})
        if path.endswith("/commits"):
            wanted = request.url.params["path"]
            found = [c for c in reversed(self.commits) if c["path"] == wanted]
            return httpx.Response(
                200, json=[{"sha": c["sha"], "commit": {"message": c["message"]}} for c in found]
            )
        name = path.split("/contents/")[1]
        held = self.files.get(name)
        if request.method == "GET":
            if not held:
                return httpx.Response(404, json={})
            return httpx.Response(200, json={"content": held[0], "sha": held[1]})
        if self.crash == "before":
            self.crash = None
            raise Crash
        body = json.loads(request.content)
        assert body.get("sha") == (held[1] if held else None)
        sha = f"{len(self.commits) + 1:040x}"
        self.files[name] = (body["content"], sha)
        self.commits.append({"sha": sha, "path": name, "message": body["message"]})
        if self.crash == "after":
            self.crash = None
            raise Crash
        return httpx.Response(200, json={"commit": {"sha": sha}})

    def content(self, name):
        return json.loads(b64decode(self.files[name][0]))


@pytest.fixture
def world(db, register, signed_in, monkeypatch):
    """A registered service with a way to add verified builds and play the cluster."""
    made = register()
    http, slug = made.owner.http, unique("svc")
    url = f"/api/v1/applications/{made.app['id']}/services"
    reply = http.post(url, json={"slug": slug, "runtime": "python", "tier": 2}, headers=key())
    service = uuid.UUID(reply.json()["id"])
    git = FakeGit()
    monkeypatch.setattr(evidence, "find_digest", lambda *a, **k: "sha256:" + "d" * 64)

    def build(status="verified"):
        number = uuid.uuid4().int
        run = PipelineRun(
            service_id=service, github_run_id=number % 10**15, attempt=1, event="push",
            branch="main", commit_sha=f"{number:040x}"[-40:], title="Change", url="https://x",
            status="completed", conclusion="success", started_at=datetime.now(UTC), jobs=[],
        )  # fmt: skip
        db.add(run)
        db.flush()
        proof = {"image": "ghcr.io/example-org/idp-x", "digest": f"sha256:{number:064x}"[:71],
                 "signer": "s", "components": 1, "vulnerabilities": {},
                 "scanned_at": datetime.now(UTC), "verified_at": datetime.now(UTC)}  # fmt: skip
        artifact = Artifact(service_id=service, run_id=run.id, commit_sha=run.commit_sha,
                            status=status, **(proof if status == "verified" else {}))  # fmt: skip
        db.add(artifact)
        db.commit()
        return str(artifact.id)

    def deploy(artifact, environment="dev", client=None, **more):
        body = {"service_id": str(service), "environment": environment, "artifact_id": artifact}
        return (client or http).post("/api/v1/deployments", json=body | more, headers=key())

    visits = []

    def step(deployment, seen=None, gates=GOOD):
        def look(*_):
            if isinstance(seen, Exception):
                raise seen
            return seen or Seen("healthy", "ok")

        return engine.advance(uuid.UUID(deployment), git.client, look, lambda *a: gates,
                              visits.append)  # fmt: skip

    def finish(deployment, seen=None, gates=GOOD):
        for _ in range(12):
            if step(deployment, seen, gates) is None:
                break
        return state(deployment)

    def state(deployment):
        return http.get(f"/api/v1/deployments/{deployment}").json()

    def release(environment="dev", artifact=None, **more):
        reply = deploy(artifact or build(), environment, **more)
        assert reply.status_code == 202, reply.text
        return finish(reply.json()["id"])

    def config(values, environment="dev"):
        path = f"/api/v1/services/{service}/environments/{environment}/config"
        return http.post(path, json={"values": values})

    return SimpleNamespace(
        db=db, git=git, slug=slug, service=str(service), owner=made.owner, team=made.team,
        http=http, build=build, deploy=deploy, step=step, finish=finish, state=state,
        release=release, config=config, signed_in=signed_in, visits=visits,
    )  # fmt: skip


def test_a_release_goes_through_git_once_and_becomes_known_good(world):
    done = world.release()
    assert (done["state"], done["known_good"]) == ("succeeded", True)
    assert [e["state"] for e in done["events"]] == [
        "validating", "committing", "syncing", "verifying", "succeeded"
    ]  # fmt: skip
    assert len(world.git.commits) == 1
    assert f"Deployment-Id: {done['id']}" in world.git.commits[0]["message"]
    file = world.git.content(f"services/{world.slug}/dev.json")
    assert file["values"]["image"] == done["image"]
    assert file["values"]["release"] == done["id"]
    assert done["git_commit"] == world.git.commits[0]["sha"]


@pytest.mark.parametrize("moment", ["before", "after"])
@pytest.mark.parametrize("action", ["deploy", "rollback"])
def test_a_worker_killed_around_the_commit_never_commits_twice(world, moment, action):
    world.release()
    second = world.deploy(world.build()).json()["id"]
    if action == "rollback":
        while world.state(second)["state"] != "rolling_back":
            world.step(second, gates=BAD)
    else:
        world.step(second)
    count = len(world.git.commits)
    world.git.crash = moment
    with pytest.raises(Crash):
        world.step(second)
    done = world.finish(second)
    assert done["state"] == ("rolled_back" if action == "rollback" else "succeeded")
    assert len(world.git.commits) == count + 1
    stored = done["rollback_git_commit" if action == "rollback" else "git_commit"]
    assert stored == world.git.commits[-1]["sha"]


def test_a_worker_killed_before_saving_any_step_repeats_it_safely(world, monkeypatch):
    world.release()
    second = world.deploy(world.build()).json()["id"]
    real, killed = engine._Step.move, set()

    def move(self, state, *args, **fields):
        if state not in killed:
            killed.add(state)
            raise Crash
        return real(self, state, *args, **fields)

    monkeypatch.setattr(engine._Step, "move", move)
    for _ in range(30):
        try:
            if world.step(second, gates=BAD if "rolling_back" not in killed else GOOD) is None:
                break
        except Crash:
            continue
    # The first try to give up was lost, so the next check decided again, with good data.
    assert world.state(second)["state"] == "succeeded"
    assert killed == {"committing", "syncing", "verifying", "rolling_back", "succeeded"}
    assert len(world.git.commits) == 2


def test_a_bad_release_returns_to_exactly_what_ran_before(world):
    world.config({"env": {"MODE": "old"}})
    first = world.release()
    world.config({"env": {"MODE": "new"}})
    second = world.deploy(world.build()).json()["id"]
    while world.state(second)["state"] != "rolling_back":
        world.step(second, gates=BAD)
    world.step(second)
    # The old version is back but still answers badly, so this is not yet a recovery.
    world.step(second, gates=BAD)
    assert world.state(second)["state"] == "rolling_back"
    assert world.finish(second)["state"] == "rolled_back"
    file = world.git.content(f"services/{world.slug}/dev.json")
    assert (file["action"], file["values"]["env"]) == ("rollback", {"MODE": "old"})
    assert file["values"]["release"] == first["id"]
    place = world.http.get(f"/api/v1/services/{world.service}/environments/dev/deployment").json()
    assert place["known_good"]["id"] == first["id"]


def test_an_old_restart_of_the_good_version_does_not_fail_the_rollback(world):
    world.release()
    second = world.deploy(world.build()).json()["id"]
    while world.state(second)["state"] != "rolling_back":
        world.step(second, gates=BAD)
    restarted = [*GOOD, {"stage": "Final check", "name": "restarts", "result": "fail"}]
    assert world.finish(second, gates=restarted)["state"] == "rolled_back"


def test_automation_stops_after_a_failed_rollback_until_a_person_acts(world):
    world.release()
    second = world.deploy(world.build()).json()["id"]
    while world.state(second)["state"] != "rolling_back":
        world.step(second, gates=BAD)
    world.step(second)
    _wait(world, second, engine.ROLLBACK_LIMIT + 1)
    assert world.finish(second, gates=BAD)["state"] == "rollback_failed"
    refused = world.deploy(world.build())
    assert (refused.status_code, refused.json()["code"]) == (409, "not_deployable")
    path = f"/api/v1/services/{world.service}/environments/dev/resume"
    assert world.http.post(path, json={"reason": "fixed by hand"}).status_code == 204
    assert world.release()["state"] == "succeeded"


def test_the_first_release_has_nothing_to_return_to(world):
    first = world.deploy(world.build()).json()["id"]
    done = world.finish(first, Seen("failed", "pods crash"))
    assert (done["state"], done["known_good"]) == ("failed", False)
    assert "no earlier version" in done["events"][-1]["message"]
    assert len(world.git.commits) == 1


def test_missing_data_never_passes_and_goes_back_after_the_limit(world):
    world.release()
    second = world.deploy(world.build()).json()["id"]
    for _ in range(8):
        world.step(second, gates=NO_DATA)
    assert world.state(second)["state"] == "verifying"
    _wait(world, second, engine.HELD_LIMIT + 1)
    world.step(second, gates=NO_DATA)
    assert world.state(second)["state"] == "rolling_back"
    # Missing metrics do not make a working rollback fail.
    done = world.finish(second, gates=NO_DATA)
    assert done["state"] == "rolled_back"
    # It was never judged, so it is not held against the image.
    assert not world.db.get(Deployment, uuid.UUID(second)).proven_bad


def _since(world, deployment, seconds):
    world.db.execute(text("UPDATE deployments SET waited_seconds = :s, state_since = now() - "
                          "make_interval(secs => :s) WHERE id = :d"),
                     {"s": seconds, "d": deployment})  # fmt: skip
    world.db.commit()


@pytest.mark.parametrize("where", ["progressing", "verifying"])
def test_a_release_waits_while_monitoring_is_away_and_then_goes_on(world, where):
    world.release()
    second = world.deploy(world.build()).json()["id"]
    blind = [*NO_DATA, observe.AWAY]
    seen = Seen("progressing", "25%", blind) if where == "progressing" else None
    for _ in range(4):
        world.step(second, seen, gates=blind)
    assert world.state(second)["state"] == where
    # Longer than any deadline for missing data. It is not the release that is late.
    world.db.execute(text("UPDATE deployments SET state_since = now() - interval '50 minutes' "
                          "WHERE id = :d"), {"d": second})  # fmt: skip
    world.db.commit()
    assert world.step(second, seen, gates=blind) == engine.LATER
    row = world.db.get(Deployment, uuid.UUID(second), populate_existing=True)
    assert (row.state, row.waited_seconds < 61) == (where, True)
    assert "Monitoring does not answer" in row.observation
    assert world.visits == []
    assert world.finish(second)["state"] == "succeeded"


def test_nobody_waits_for_monitoring_forever(world):
    world.release()
    second = world.deploy(world.build()).json()["id"]
    seen = Seen("held", "?", [*NO_DATA, observe.AWAY])
    for _ in range(4):
        world.step(second, seen)
    _since(world, second, engine.BLIND_LIMIT + 1)
    world.step(second, seen)
    row = world.db.get(Deployment, uuid.UUID(second), populate_existing=True)
    assert (row.state, row.proven_bad) == ("rolling_back", False)
    assert "Monitoring was away" in row.reason


def test_a_version_that_nobody_visits_gets_visitors(world):
    world.release()
    second = world.deploy(world.build()).json()["id"]
    for _ in range(4):
        world.step(second, Seen("progressing", "25%", NO_DATA))
    assert world.visits and world.visits[0]["hostname"]


def test_a_registry_that_is_away_is_not_held_against_the_image(world):
    world.release()
    build = world.build()
    second = world.deploy(build).json()["id"]
    for _ in range(4):
        world.step(second, Seen("progressing", "waiting", [observe.NO_IMAGE]))
    assert world.visits == []
    world.step(second, Seen("failed", "ProgressDeadlineExceeded", []))  # the pods are gone
    done = world.finish(second)
    assert done["state"] == "rolled_back" and "registry" in done["reason"]
    assert world.deploy(build).status_code == 202  # without a reason


def test_two_workers_on_one_release_do_it_once(world):
    world.release()
    second = world.deploy(world.build()).json()["id"]
    world.step(second)
    with ThreadPoolExecutor(8) as pool:
        for _ in range(4):
            list(pool.map(lambda _: world.step(second), range(8)))
    done = world.finish(second)
    assert done["state"] == "succeeded"
    assert len([c for c in world.git.commits if second in c["message"]]) == 1
    states = [e["state"] for e in done["events"] if e["message"] != "Waiting"]
    assert sorted(set(states), key=states.index) == [
        "validating", "committing", "syncing", "verifying", "succeeded"]  # fmt: skip
    assert states.count("succeeded") == 1


def _wait(world, deployment, seconds):
    world.db.execute(text("UPDATE deployments SET waited_seconds = :s WHERE id = :d"),
                     {"s": seconds, "d": deployment})  # fmt: skip
    world.db.commit()


@pytest.mark.parametrize("phase", ["progressing", "held"])
def test_a_release_that_never_settles_goes_back(world, phase):
    world.release()
    second = world.deploy(world.build()).json()["id"]
    for _ in range(5):
        world.step(second, Seen(phase, "waiting"))
    assert world.state(second)["state"] == "progressing"
    _wait(world, second, 5000)
    world.step(second, Seen(phase, "waiting"))
    assert world.state(second)["state"] == "rolling_back"


def test_an_unreachable_cluster_uses_up_no_time_and_decides_nothing(world):
    world.release()
    second = world.deploy(world.build()).json()["id"]
    for _ in range(3):
        world.step(second, Seen("progressing", "50%"))
    world.db.execute(
        text("UPDATE deployments SET observed_at = now() - interval '3 hours' WHERE id = :d"),
        {"d": second},
    )
    world.db.commit()
    for _ in range(3):
        assert world.step(second, Unreachable()) == engine.LATER
    world.step(second, Seen("progressing", "50%"))
    row = world.db.get(Deployment, uuid.UUID(second), populate_existing=True)
    assert (row.state, row.waited_seconds < 61) == ("progressing", True)
    assert "unknown" in [e["message"] for e in world.state(second)["events"]][-2]


def test_a_change_argo_cd_has_not_seen_is_never_undone(world):
    world.release()
    second = world.deploy(world.build()).json()["id"]
    for _ in range(3):
        world.step(second, Seen("unseen", "waiting"))
    _wait(world, second, 100_000)
    world.step(second, Seen("unseen", "waiting"))
    assert world.state(second)["state"] == "syncing"


def test_an_image_that_failed_needs_a_reason_or_new_settings(world):
    world.release()
    bad = world.build()
    stopped = Seen("failed", "error rate", [GOOD[0] | {"result": "fail"}])
    second = world.deploy(bad).json()["id"]
    while world.state(second)["state"] != "rolling_back":
        world.step(second, stopped)
    assert world.finish(second)["state"] == "rolled_back"
    assert "failed here" in world.deploy(bad).json()["detail"]
    third = world.deploy(bad, override_reason="the database was down").json()
    assert world.finish(third["id"])["state"] == "succeeded"


def test_new_settings_are_a_different_release(world):
    world.release()
    bad = world.build()
    second = world.deploy(bad).json()["id"]
    while world.state(second)["state"] != "rolling_back":
        world.step(second, Seen("failed", "crash"))
    world.finish(second)
    world.config({"env": {"FIXED": "1"}})
    assert world.deploy(bad).status_code == 202


# --- Rejections ---


def test_only_verified_builds_of_the_same_service_are_accepted(world):
    for status in ("pending", "rejected"):
        reply = world.deploy(world.build(status))
        assert (reply.status_code, reply.json()["code"]) == (409, "not_deployable")
    assert world.deploy(str(uuid.uuid4())).status_code == 404


def test_an_image_missing_from_the_registry_is_rejected_before_the_commit(world, monkeypatch):
    def gone(*_, **__):
        raise evidence.Rejected("gone")

    monkeypatch.setattr(evidence, "find_digest", gone)
    done = world.finish(world.deploy(world.build()).json()["id"])
    assert (done["state"], world.git.commits) == ("rejected", [])


def test_a_registry_outage_waits_instead_of_rejecting(world, monkeypatch):
    def down(*_, **__):
        raise evidence.Unavailable("The registry could not be reached.")

    monkeypatch.setattr(evidence, "find_digest", down)
    deployment = world.deploy(world.build()).json()["id"]
    assert world.step(deployment) == engine.LATER
    assert world.state(deployment)["state"] == "validating"


def test_one_deployment_at_a_time(world, superuser):
    first = world.deploy(world.build()).json()["id"]
    reply = world.deploy(world.build())
    assert (reply.status_code, reply.json()["code"]) == (409, "deployment_active")
    columns = "service_environment_id, artifact_id, strategy, release, state, requested_by"
    with pytest.raises(psycopg.errors.UniqueViolation):
        superuser.execute(
            f"INSERT INTO deployments (id, {columns}) SELECT gen_random_uuid(), {columns} "  # noqa: S608
            "FROM deployments WHERE id = %s", (first,)
        )  # fmt: skip


def test_strategy_rules(world):
    world.db.execute(text("UPDATE services SET tier = 1 WHERE id = :s"), {"s": world.service})
    world.db.commit()
    assert "downtime" in world.config({"strategy": "recreate"}).json()["detail"]
    world.release()  # with canary
    assert world.config({"strategy": "bluegreen"}).status_code == 201
    assert world.release()["strategy"] == "bluegreen"
    world.config({"strategy": "rolling"})
    assert "interrupt" in world.deploy(world.build()).json()["detail"]


# --- Production ---


def test_production_needs_staging_and_another_person(world, superuser):
    build = world.build()
    assert "staging" in world.deploy(build, "production").json()["detail"]
    staged = world.release("staging", build)
    asked = world.http.post(
        f"/api/v1/deployments/{staged['id']}/promote", json={}, headers=key()
    ).json()
    assert world.finish(asked["id"])["state"] == "awaiting_approval"
    assert len(world.git.commits) == 1
    approval = world.state(asked["id"])["approval"]["id"]
    path, yes = f"/api/v1/approvals/{approval}/decision", {"decision": "approved"}
    assert world.http.post(path, json=yes).status_code == 403  # a developer may not
    with pytest.raises(psycopg.errors.CheckViolation):
        superuser.execute(
            "UPDATE approvals SET decision = 'approved', decided_by = requested_by WHERE id = %s",
            (approval,),
        )
    sre = world.signed_in("sre")
    assert [w["mine"] for w in sre.http.get("/api/v1/approvals").json()
            if w["id"] == approval] == [False]  # fmt: skip
    assert "decide" in sre.http.get(f"/api/v1/deployments/{asked['id']}").json()["actions"]
    assert sre.http.post(path, json=yes).status_code == 200
    assert sre.http.post(path, json=yes).status_code == 409
    done = world.finish(asked["id"])
    assert (done["state"], done["image"]) == ("succeeded", staged["image"])
    assert done["approval"]["decided_by"] == sre.email


def test_an_approver_cannot_approve_their_own_request(world):
    build = world.build()
    world.release("staging", build)
    sre = world.signed_in("sre")
    asked = world.deploy(build, "production", sre.http).json()["id"]
    world.finish(asked)
    seen = sre.http.get(f"/api/v1/deployments/{asked}").json()
    assert "decide" not in seen["actions"]
    path = f"/api/v1/approvals/{seen['approval']['id']}/decision"
    reply = sre.http.post(path, json={"decision": "approved"})
    assert (reply.status_code, reply.json()["code"]) == (403, "own_request")
    assert world.finish(asked)["state"] == "awaiting_approval"


def test_a_refused_or_cancelled_request_never_reaches_git(world):
    build = world.build()
    world.release("staging", build)
    count = len(world.git.commits)
    sre = world.signed_in("sre")
    first = world.deploy(build, "production").json()["id"]
    waiting = world.finish(first)
    path = f"/api/v1/approvals/{waiting['approval']['id']}/decision"
    sre.http.post(path, json={"decision": "rejected", "comment": "not today"})
    assert world.finish(first)["state"] == "rejected"
    second = world.deploy(build, "production").json()["id"]
    world.finish(second)
    assert world.http.post(f"/api/v1/deployments/{second}/cancel").status_code == 202
    assert world.finish(second)["state"] == "cancelled"
    assert len(world.git.commits) == count


# --- Rollback by a person ---


def test_a_person_can_return_to_the_version_before(world):
    first, second, third = world.release(), world.release(), world.release()
    path = "/api/v1/deployments/{}/rollback"
    body = {"reason": "customers complain"}
    assert world.http.post(path.format(first["id"]), json=body, headers=key()).status_code == 409
    back = world.http.post(path.format(third["id"]), json=body, headers=key()).json()
    done = world.finish(back["id"])
    assert (done["state"], done["is_rollback"], done["image"]) == (
        "succeeded", True, second["image"]
    )  # fmt: skip
    # Going back once more continues to the one before, instead of returning to the bad one.
    again = world.http.post(path.format(back["id"]), json=body, headers=key()).json()
    assert world.finish(again["id"])["image"] == first["image"]


def test_a_person_can_stop_a_release_in_progress(world):
    first = world.release()
    second = world.deploy(world.build()).json()["id"]
    for _ in range(3):
        world.step(second, Seen("progressing", "25%"))
    path = f"/api/v1/deployments/{second}/rollback"
    assert world.http.post(path, json={"reason": "wrong one"}, headers=key()).status_code == 202
    done = world.finish(second)
    assert done["state"] == "rolled_back"
    file = world.git.content(f"services/{world.slug}/dev.json")
    assert file["values"]["release"] == first["id"]


def test_other_teams_see_nothing(world, make_team):
    done = world.release()
    other = world.signed_in("developer", teams=[make_team()]).http
    base = f"/api/v1/services/{world.service}/environments/dev"
    for path in (f"/api/v1/deployments/{done['id']}", f"{base}/deployment", f"{base}/config"):
        assert other.get(path).status_code == 404
    assert world.deploy(world.build(), client=other).status_code == 404
    assert other.get("/api/v1/deployments").json()["items"] == []
    assert (
        world.deploy(world.build(), client=world.signed_in("administrator").http).status_code == 403
    )


def test_history_cannot_be_rewritten(world):
    world.release()
    for table in ("deployment_events", "config_versions"):
        with pytest.raises(Exception, match=r"append-only|permission denied"):
            world.db.execute(text(f"DELETE FROM {table}"))  # noqa: S608
        world.db.rollback()


# --- Settings ---


@pytest.mark.parametrize(
    "values",
    [{"env": {"DB_PASSWORD": "x"}}, {"env": {"URL": "postgres://me:pw@host/db"}},
     {"env": {"lower": "x"}}, {"replicas": 0}, {"unknown": 1}, {"canary_steps": [50, 25]},
     {"check": {"path": "http://169.254.169.254/"}}, {"replicas": 9},
     {"autoscaling": {"enabled": True, "min": 5, "max": 2}}],
)  # fmt: skip
def test_unsafe_or_impossible_settings_are_refused(world, values):
    reply = world.config(values)
    assert (reply.status_code, reply.json()["code"]) == (422, "invalid_settings"), reply.text


def test_settings_merge_over_the_defaults_of_each_environment(world):
    assert world.config({"env": {"A": "1"}}, "production").status_code == 201
    path = f"/api/v1/services/{world.service}/environments/production/config"
    found = world.http.get(path).json()["current"]
    assert found["version"] == 1
    assert found["effective"]["autoscaling"]["max"] == 10
    assert found["effective"]["env"] == {"A": "1"}


def test_the_defaults_fit_every_environment():
    for name in chart.QUOTAS:
        for worker in (False, True):
            merged = chart.merged(name, worker, {})
            assert chart.problem(merged, name, worker=worker, tier=1) is None


# --- Drift ---


def test_a_change_by_hand_is_recorded_once_and_our_own_is_not(world, monkeypatch):
    monkeypatch.setattr(get_settings(), "cluster_url", "https://cluster.invalid")
    monkeypatch.setattr(get_settings(), "cluster_token",
                        type(get_settings().cluster_token)("reader"))  # fmt: skip
    world.release()
    place = world.db.scalar(
        select(ServiceEnvironment).where(ServiceEnvironment.namespace == f"{world.slug}-dev")
    )

    def item(at, message=drift.CHANGED):
        return {"metadata": {"uid": uuid.uuid4().hex}, "message": message,
                "lastTimestamp": at.isoformat(),
                "involvedObject": {"name": f"{world.slug}-dev"}}  # fmt: skip

    fake, now = FakeCluster(), datetime.now(UTC)
    by_hand = item(now + timedelta(minutes=5))
    fake.objects["/api/v1/namespaces/argocd/events"] = {"items": [
        item(now), by_hand, item(now + timedelta(minutes=5), "Updated health status")]}  # fmt: skip
    drift.scan(fake.client)
    drift.scan(fake.client)
    found = world.db.scalars(
        select(DriftEvent).where(DriftEvent.service_environment_id == place.id)
    ).all()
    assert [d.source for d in found] == [by_hand["metadata"]["uid"]]


# --- Reading the cluster ---

NEW = "11111111-1111-1111-1111-111111111111"
BEGAN = datetime(2026, 12, 1, 12, 0, 30, 500, tzinfo=UTC)


def _timed_out(at):
    return {"conditions": [{"type": "Progressing", "status": "False", "lastUpdateTime": at}]}


def _cluster(monkeypatch, workload=None, kind="rollouts", *, app=None, runs=()):
    monkeypatch.setattr(get_settings(), "cluster_url", "https://cluster.invalid")
    monkeypatch.setattr(get_settings(), "cluster_token",
                        type(get_settings().cluster_token)("reader"))  # fmt: skip
    fake = FakeCluster()
    argo, inside = "/apis/argoproj.io/v1alpha1/namespaces", "shop-dev"
    healthy = {"sync": {"status": "Synced"}, "health": {"status": "Healthy"}}
    source = {"source": {"helm": {"values": json.dumps({"release": NEW})}}}
    fake.objects[f"{argo}/argocd/applications/shop-dev"] = {"spec": source, "status": healthy} | (
        app or {}
    )
    group = argo if kind == "rollouts" else "/apis/apps/v1/namespaces"
    if workload:
        template = {"metadata": {"labels": {"idp/release": workload.pop("release", NEW)}}}
        fake.objects[f"{group}/{inside}/{kind}/shop"] = {
            "metadata": {"generation": 2}, "spec": {"replicas": 2, "template": template},
            "status": {"observedGeneration": 2} | workload,
        }  # fmt: skip
    fake.objects[f"{argo}/{inside}/analysisruns"] = {"items": list(runs)}
    return observe.look("shop", inside, NEW, BEGAN, fake.client)


@pytest.mark.parametrize(
    ("status", "phase"),
    [({"phase": "Healthy", "currentPodHash": "b", "stableRS": "b"}, "healthy"),
     ({"phase": "Healthy", "currentPodHash": "b", "stableRS": "a"}, "progressing"),
     ({"phase": "Progressing", "currentPodHash": "b", "stableRS": "a"}, "progressing"),
     ({"phase": "Degraded", "message": "x"}, "failed"),
     ({"phase": "Progressing", "abort": True}, "failed"),
     ({"phase": "Healthy", "observedGeneration": 1}, "syncing"),
     ({"phase": "Degraded", "release": "older"}, "syncing"),
     ({"phase": "Paused", "pauseConditions": [{"reason": "InconclusiveAnalysisRun"}]}, "held"),
     ({"phase": "Paused", "pauseConditions": [{"reason": "CanaryPauseStep"}]}, "progressing")],
)  # fmt: skip
def test_rollout_states(monkeypatch, status, phase):
    assert _cluster(monkeypatch, status).phase == phase


@pytest.mark.parametrize(
    ("seconds", "step", "available", "phase"),
    [(60, 0, 1, "failed"),  # nobody enforced the deadline, so the platform does
     (40, 0, 1, "progressing"),  # the controller may still act
     (60, 2, 1, "progressing"),  # checks are allowed to take their time
     (60, 0, 2, "progressing")],  # nothing is missing
)  # fmt: skip
def test_an_ignored_deadline_is_enforced(seconds, step, available, phase):
    since = (datetime.now(UTC) - timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")
    steps = [{"setWeight": 50}, {"pause": {}}, {"analysis": {}}]
    item = {
        "metadata": {"generation": 2},
        "spec": {"progressDeadlineSeconds": 30, "strategy": {"canary": {"steps": steps}}},
        "status": {
            "observedGeneration": "2", "phase": "Progressing", "currentStepIndex": step,
            "replicas": 2, "availableReplicas": available,
            "conditions": [{"type": "Progressing", "status": "True", "lastUpdateTime": since}],
        },
    }  # fmt: skip
    assert observe._rollout(item).phase == phase


@pytest.mark.parametrize(
    ("status", "phase"),
    [({"updatedReplicas": 2, "availableReplicas": 2, "replicas": 2}, "healthy"),
     ({"updatedReplicas": 2, "availableReplicas": 2, "replicas": 3}, "progressing"),
     (_timed_out("2026-12-01T12:01:30Z"), "failed"),
     (_timed_out("2026-12-01T12:00:29Z"), "progressing"),  # said about the version before
     ({"observedGeneration": 1}, "syncing")],
)  # fmt: skip
def test_deployment_states(monkeypatch, status, phase):
    assert _cluster(monkeypatch, status, "deployments").phase == phase


def test_argo_cd_states(monkeypatch):
    old = {"spec": {"source": {"helm": {"values": "older"}}}}
    assert _cluster(monkeypatch, app=old).phase == "unseen"
    tried = {"source": {"helm": {"values": json.dumps({"release": NEW})}}}
    failed = {"operationState": {"phase": "Failed", "message": "quota", "syncResult": tried}}
    assert _cluster(monkeypatch, app={"status": failed}).phase == "failed"
    failed["operationState"]["syncResult"] = {"source": {"helm": {"values": "older"}}}
    assert _cluster(monkeypatch, app={"status": failed}).phase == "syncing"
    late = {"status": {"sync": {"status": "OutOfSync"}, "health": {"status": "Healthy"}}}
    ready = {"phase": "Healthy", "currentPodHash": "b", "stableRS": "b"}
    assert _cluster(monkeypatch, ready, app=late).phase == "progressing"


def test_a_silent_prometheus_is_shown_as_held(monkeypatch):
    metric = {"name": "error-rate", "phase": "Running", "consecutiveError": 5}
    run = {"metadata": {}, "status": {"metricResults": [metric]}}
    seen = _cluster(monkeypatch, {"phase": "Progressing", "currentPodHash": "b"}, runs=[run])
    assert "Held" in seen.message
    assert [g["name"] for g in seen.gates] == ["error-rate", "monitoring answers"]
    assert observe.blind(seen.gates)


def test_an_image_that_cannot_be_fetched_is_recognized(monkeypatch):
    def seen(reason, status):
        waiting = [{"state": {"waiting": {"reason": reason}}}]
        pods = {"items": [{"metadata": {"name": "p"}, "status": {"containerStatuses": waiting}}]}
        monkeypatch.setattr(FakeCluster, "handle", _with_pods(pods))
        return _cluster(monkeypatch, status)

    starting = {"phase": "Progressing", "currentPodHash": "b"}
    assert observe.NO_IMAGE in seen("ImagePullBackOff", dict(starting)).gates
    assert observe.NO_IMAGE in seen("ErrImagePull", {"phase": "Degraded", "message": "x"}).gates
    assert observe.NO_IMAGE not in seen("CrashLoopBackOff", dict(starting)).gates


def _with_pods(pods, real=FakeCluster.handle):
    def handle(self, request):
        self.objects["/api/v1/namespaces/shop-dev/pods"] = pods
        return real(self, request)

    return handle


def _check(monkeypatch, answers, restarts=0):
    monkeypatch.setattr(get_settings(), "cluster_url", "https://cluster.invalid")
    state = {"containerStatuses": [{"ready": True, "restartCount": restarts}]}
    pod = {"metadata": {"name": "p"}, "status": state}

    class Api:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def get(self, path, **params):
            if path.endswith("/pods"):
                return {"items": [pod]}
            if answers is None:
                raise Unreachable
            query = params["query"]
            if "kube_pod_info" in query:
                return {"data": {"result": [{"value": [0, "9"]}]}}
            value = next(v for k, v in answers.items() if k in query)
            return {"data": {"result": [{"value": [0, value]}] if value else []}}

    values = {"workload": "web", "gate": {"maxErrorRate": 0.01, "maxP95Seconds": 0.5}}
    gates = observe.verify("n", "s", NEW, values, Api, send=lambda _: [])
    assert observe.blind(gates) == (answers is None)
    return engine._verdict(gates)[0]


def test_the_final_check(monkeypatch):
    fine = {"histogram": "0.02", "memory": "0.4", "5..": "0"}
    assert _check(monkeypatch, fine) == "pass"
    assert _check(monkeypatch, fine | {"5..": "0.2"}) == "fail"
    assert _check(monkeypatch, fine | {"histogram": "2"}) == "fail"
    assert _check(monkeypatch, fine, restarts=1) == "fail"
    assert _check(monkeypatch, fine | {"5..": None}) == "unknown"
    assert _check(monkeypatch, fine | {"histogram": "NaN"}) == "unknown"
    assert _check(monkeypatch, None) == "unknown"


def test_the_gitops_file_is_not_overwritten_blindly(world):
    """A stale read must be refused by GitHub, not win."""
    git = world.git
    values = {"version": "c" * 40, "image": "i"}
    write = lambda number: gitops.write(  # noqa: E731
        git.client(), deployment=uuid.UUID(int=number), service="x", environment="dev",
        release={"chart": "c", "values": values}, rollback=False,
    )  # fmt: skip
    assert write(1) == write(1)
    assert len(git.commits) == 1
    write(2)
    assert git.content("services/x/dev.json")["deployment"] == str(uuid.UUID(int=2))


def test_events_are_only_added_when_something_changed(world):
    world.release()
    second = world.deploy(world.build()).json()["id"]
    for _ in range(6):
        world.step(second, Seen("progressing", "same"))
    found = world.db.scalars(
        select(DeploymentEvent.message).where(DeploymentEvent.deployment_id == uuid.UUID(second))
    ).all()
    assert found.count("same") == 2  # entering the state, then the first look at it


def test_an_image_that_vanished_during_the_approval_is_not_released(world, monkeypatch):
    waiting = world.deploy(world.build()).json()["id"]
    world.step(waiting)

    def gone(*_, **__):
        raise evidence.Rejected("gone")

    monkeypatch.setattr(evidence, "find_digest", gone)
    done = world.finish(waiting)
    assert (done["state"], world.git.commits) == ("rejected", [])
    assert "no longer exists" in done["reason"]


def test_drift_is_not_guessed(monkeypatch):
    monkeypatch.setattr(get_settings(), "cluster_url", "https://cluster.invalid")
    monkeypatch.setattr(get_settings(), "cluster_token",
                        type(get_settings().cluster_token)("reader"))  # fmt: skip
    event = {"message": drift.CHANGED, "lastTimestamp": "2026-01-01T00:00:00Z",
             "involvedObject": {"name": "environment-of-somebody-else"}}  # fmt: skip

    def scan(answer):
        fake = FakeCluster()
        fake.objects["/api/v1/namespaces/argocd/events"] = answer
        return drift.scan(fake.client)

    class Away:
        def __enter__(self):
            raise Unreachable

        def __exit__(self, *_):
            pass

    assert drift.scan(Away) == 0
    assert scan({"items": []}) == 0
    assert scan({"items": [event]}) == 0


def test_visitor_requests_are_judged(monkeypatch):
    """What the platform sends itself: right status, few failures, the new version at the end."""
    values = {"check": {"expect": "200", "path": "/x"}, "hostname": "a.test", "version": "new"}
    real = httpx.Client

    def judge(code, version):
        def answer(request):
            assert request.headers["host"] == "a.test"
            if code is None:
                raise httpx.ConnectError("away")
            return httpx.Response(code, headers={"x-app-version": version} if version else {})

        monkeypatch.setattr(observe.httpx, "Client", lambda **_: real(
            transport=httpx.MockTransport(answer), base_url="http://gateway.test"))  # fmt: skip
        return [gate["result"] for gate in observe.request(values, seconds=0.1)]

    assert judge(200, "new") == ["pass", "pass"]
    assert judge(200, None) == ["pass", "pass"]
    assert judge(200, "old") == ["pass", "fail"]
    assert judge(404, "new") == ["fail", "pass"]
    assert judge(None, None) == ["fail", "pass"]


@pytest.mark.parametrize("path", ["//169.254.169.254/latest", "/ok", "/a/../../b"])
def test_a_check_cannot_be_steered_to_another_address(monkeypatch, path):
    """Neither a path that looks like an address nor a redirect leads away from the gateway."""
    assert chart.Check(path=path).path == path  # it is allowed, so it has to be harmless
    asked, real = set(), httpx.Client

    def answer(request):
        asked.add(request.url.host)
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest"})

    monkeypatch.setattr(observe.httpx, "Client", lambda **_: real(
        transport=httpx.MockTransport(answer), base_url="http://gateway.test"))  # fmt: skip
    values = {"check": {"expect": "", "path": path}, "hostname": "a.test", "version": "v"}
    observe.request(values, seconds=0.1)
    assert asked == {"gateway.test"}


@pytest.mark.parametrize(
    "path", ["http://evil.test/", "evil.test", "/x?y=http://evil.test", "/x@evil.test", "/x\ny"]
)
def test_a_check_is_only_a_path(path):
    with pytest.raises(ValueError, match="path"):
        chart.Check(path=path)


def test_the_gitops_repository_is_prepared_once(monkeypatch):
    files, rules = {"README.md": "Something else"}, []

    class Api:
        owner = "example-org"

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def ensure_repository(self, name, _):
            return f"https://x/{name}"

        def _call(self, method, url, *, missing_ok=False, json=None):
            if url.endswith("/rulesets"):
                if method == "POST":
                    rules.append([rule["type"] for rule in json["rules"]])
                return rules
            name = url.split("/contents/")[1]
            if method == "PUT":
                files[name] = b64decode(json["content"]).decode()
            if name not in files:
                assert missing_ok
                return None
            return {"content": b64encode(files[name].encode()), "sha": "s"}

    monkeypatch.setattr(gitops, "GitHub", Api)
    assert gitops.prepare().endswith(gitops.REPOSITORY)
    first = dict(files)
    gitops.prepare()
    assert files == first and files["README.md"] == gitops.README
    assert set(files) == {"README.md", "rules/README.md", "exceptions/README.md"}
    assert rules == [["deletion", "non_fast_forward"]]


def test_in_a_cloud_services_have_real_names_and_a_key_for_images(world, monkeypatch):
    here = world.release()
    monkeypatch.setattr(get_settings(), "services_domain", "example.com")
    monkeypatch.setattr(get_settings(), "pull_secret_name", "registry")
    row = world.db.get(Deployment, uuid.UUID(world.deploy(world.build()).json()["id"]))
    values = row.release["values"]
    assert values["hostname"] == f"{world.slug}.dev.example.com"
    assert values["pullSecret"] == "registry"
    before = world.db.get(Deployment, uuid.UUID(here["id"])).release["values"]
    assert "pullSecret" not in before  # older charts would refuse it


def test_visits_go_to_the_real_name_where_there_is_one(monkeypatch):
    seen = []

    class Client:
        def __init__(self, base_url, timeout):
            seen.append(base_url)

        __enter__ = lambda self: self  # noqa: E731
        __exit__ = lambda *_: None  # noqa: E731

        def get(self, path, headers):
            return httpx.Response(200)

    monkeypatch.setattr(observe.httpx, "Client", Client)
    monkeypatch.setattr(get_settings(), "gateway_url", "https://{host}")
    observe.request({"check": {"expect": "", "path": "/"}, "hostname": "a.example.com"}, 0.1)
    assert set(seen) == {"https://a.example.com"}
