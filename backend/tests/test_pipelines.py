import hashlib
import hmac
import json
import subprocess
import uuid
from base64 import b64encode
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.applications.models import Service
from app.core.config import get_settings
from app.creations.github import GitHub
from app.main import app
from app.pipelines import evidence
from app.pipelines import service as pipelines
from app.pipelines.models import Artifact, PipelineRun
from app.workers import jobs
from tests.test_creations import start, template, version  # noqa: F401

COMMIT, DIGEST = "c" * 40, "sha256:" + "d" * 64
IMAGE = f"ghcr.io/example-org/idp-shop@{DIGEST}"


class FakeActions:
    """GitHub's view of the runs in one repository."""

    def __init__(self):
        self.runs, self.old, self.calls, self.reruns, self.log = [], {}, [], [], b""
        self.base = uuid.uuid4().int % 10**12 * 1000  # run numbers are unique across GitHub

    def add(self, number, status="completed", conclusion="success", **more):
        run = {
            "id": self.base + number, "run_attempt": 1, "event": "push", "head_branch": "main",
            "head_sha": f"{number:040x}", "display_title": f"Change {number}",
            "html_url": f"https://github.com/x/y/actions/runs/{number}", "status": status,
            "conclusion": conclusion if status == "completed" else None,
            "run_started_at": f"2026-01-01T00:{number % 60:02}:00Z",
            "updated_at": "2026-01-01T01:00:00Z",
        } | more  # fmt: skip
        self.runs = [r for r in self.runs if r["id"] != run["id"]]
        self.runs.append(run)
        return run

    def client(self):
        return GitHub(httpx.MockTransport(self.handle))

    def handle(self, request):
        path = request.url.path
        self.calls.append(path)
        if path.startswith(("/orgs/", "/app/")):
            return httpx.Response(200, json={"id": 7, "token": "t"})
        rest = path.split("/actions/", 1)[1].split("/")
        if rest[0] == "jobs":
            return httpx.Response(200, content=self.log)
        if len(rest) == 1:
            page = int(request.url.params["page"])
            newest = sorted(self.runs, key=lambda r: -r["id"])
            return httpx.Response(
                200, json={"workflow_runs": newest[(page - 1) * 100 : page * 100]}
            )
        run = next(r for r in self.runs if r["id"] == int(rest[1]))
        if len(rest) == 2:
            return httpx.Response(200, json=run)
        if rest[2].startswith("rerun"):
            self.reruns.append(rest[2])
            return httpx.Response(201)
        if rest[-1] != "jobs":
            return httpx.Response(200, json=self.old[run["id"] - self.base, int(rest[3])])
        steps = [{"name": "Tests", "conclusion": run["conclusion"]}]
        job = {"id": (run["id"] - self.base) * 10, "name": "ci / verify", "status": run["status"],
               "conclusion": run["conclusion"], "started_at": run["run_started_at"],
               "completed_at": None, "steps": steps}  # fmt: skip
        return httpx.Response(200, json={"jobs": [job]})


@pytest.fixture
def case(start, db):  # noqa: F811
    made = start()
    service = db.scalar(select(Service).where(Service.slug == made.slug))
    service.repository_url = f"https://github.com/example-org/{made.slug}"
    db.commit()
    fake = FakeActions()

    def runs(**query):
        params = {"service_id": str(service.id), "limit": 100} | query
        reply = made.owner.http.get("/api/v1/pipelines", params=params)
        assert reply.status_code == 200, reply.text
        return reply.json()

    return SimpleNamespace(service=service, slug=made.slug, http=made.owner.http, fake=fake,
                           runs=runs,
                           sync=lambda: pipelines.sync(service.id, fake.client))  # fmt: skip


# --- Following GitHub ---


def test_runs_that_nobody_told_us_about_are_found(case):
    for number in range(1, 251):  # more than two pages, all missed
        case.fake.add(number)
    waiting = case.sync()
    assert len(waiting) == 250
    first = case.runs()
    assert [r["title"] for r in first["items"]][0] and first["next_cursor"]
    seen, cursor = [], None
    while True:
        page = case.runs(**({"cursor": cursor} if cursor else {}))
        seen += [r["id"] for r in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert len(seen) == len(set(seen)) == 250
    # The next look asks for one page and changes nothing.
    before = len(case.fake.calls)
    assert len(case.sync()) == 250
    assert len(case.fake.calls) - before == 3


def test_an_interrupted_look_leaves_nothing_half_saved(case, monkeypatch):
    for number in range(1, 6):
        case.fake.add(number)
    real, count = pipelines._save, []

    def save(*arguments):
        count.append(1)
        if len(count) == 3:
            raise RuntimeError("killed")
        real(*arguments)

    monkeypatch.setattr(pipelines, "_save", save)
    with pytest.raises(RuntimeError):
        case.sync()
    assert case.runs()["items"] == []
    monkeypatch.setattr(pipelines, "_save", real)
    case.sync()
    assert len(case.runs()["items"]) == 5


def test_a_run_moves_forward_and_a_finished_one_never_reopens(case):
    case.fake.add(5, "in_progress")
    assert case.sync() == []
    assert case.runs()["items"][0]["status"] == "in_progress"
    case.fake.add(5, conclusion="failure")
    assert case.sync() == []  # a failure publishes nothing
    (run,) = case.runs(failed=True)["items"]
    assert (run["conclusion"], run["artifact_status"]) == ("failure", None)
    detail = case.http.get(f"/api/v1/pipelines/{run['id']}").json()
    assert detail["jobs"][0]["failed_step"] == "Tests"
    case.fake.add(5, "in_progress")
    case.sync()
    assert case.runs()["items"][0]["status"] == "completed"


def test_an_attempt_hidden_by_a_rerun_is_still_finished(case):
    case.fake.add(5, "in_progress")
    case.sync()
    case.fake.old[5, 1] = case.fake.add(5, conclusion="failure")
    case.fake.add(5, run_attempt=2)
    case.sync()
    seen = {r["attempt"]: r["conclusion"] for r in case.runs()["items"]}
    assert seen == {1: "failure", 2: "success"}


@pytest.mark.parametrize(
    "more", [{"event": "pull_request"}, {"head_branch": "feature"}, {"conclusion": "cancelled"}]
)
def test_only_a_successful_push_to_main_has_an_image(case, more):
    case.fake.add(5, **more)
    assert case.sync() == []


# --- Verification of artifacts ---


@pytest.fixture
def waiting(case):
    case.fake.add(5)
    (artifact,) = case.sync()

    def see():
        (run,) = case.runs()["items"]
        return case.http.get(f"/api/v1/pipelines/{run['id']}").json()["artifact"]

    case.verify = lambda: pipelines.verify(artifact)
    case.see, case.artifact = see, artifact
    return case


PROOF = evidence.Evidence(
    "https://github.com/x@y",
    122,
    {"critical": 0},
    evidence.datetime.fromisoformat("2026-01-01T00:00Z"),
)


def test_a_verified_image_records_what_was_proven(waiting, monkeypatch):
    asked = []
    monkeypatch.setattr(get_settings(), "registry_token", secret("registry-test"))
    monkeypatch.setattr(evidence, "find_digest", lambda *a: DIGEST)
    monkeypatch.setattr(evidence, "check", lambda *a: asked.append(a) or PROOF)
    waiting.verify()
    waiting.verify()  # the second time there is nothing to do
    ((image, expected, token),) = asked
    assert token == "registry-test"
    assert image == f"ghcr.io/example-org/idp-{waiting.slug}@{DIGEST}"
    assert expected.repository == f"example-org/{waiting.slug}"
    assert expected.commit == f"{5:040x}"
    assert expected.signers
    source = get_settings().template_source.removesuffix(".git")
    assert all(
        s.startswith(f"{source}/.github/workflows/service-ci.yml@") for s in expected.signers
    )
    shown = waiting.see()
    assert (shown["status"], shown["digest"], shown["components"]) == ("verified", DIGEST, 122)


def test_a_rejected_image_stays_rejected_until_a_new_attempt(waiting, monkeypatch):
    def refuse(*_):
        raise evidence.Rejected("The image has no valid signature.")

    monkeypatch.setattr(evidence, "find_digest", lambda *a: DIGEST)
    monkeypatch.setattr(evidence, "check", refuse)
    waiting.verify()
    assert waiting.see()["status"] == "rejected"
    assert waiting.sync() == []
    waiting.fake.add(5, run_attempt=2)
    assert waiting.sync() == [waiting.artifact]


def test_an_outage_neither_passes_nor_rejects(waiting, monkeypatch, db):
    def down(*_):
        raise evidence.Unavailable("The registry could not be reached.")

    monkeypatch.setattr(evidence, "find_digest", down)
    with pytest.raises(evidence.Unavailable):
        waiting.verify()
    shown = waiting.see()
    assert (shown["status"], shown["reason"]) == ("pending", "The registry could not be reached.")
    assert waiting.sync() == []  # not again at once
    db.execute(text("UPDATE artifacts SET updated_at = now() - interval '3 minutes' WHERE id=:i"),
               {"i": waiting.artifact})  # fmt: skip
    db.commit()
    assert waiting.sync() == [waiting.artifact]


def test_the_database_refuses_a_verified_artifact_without_proof(waiting, db):
    with pytest.raises(Exception, match="violates check constraint"):
        db.execute(text("UPDATE artifacts SET status='verified' WHERE id=:i"),
                   {"i": waiting.artifact})  # fmt: skip


SIGNER = "https://github.com/p/r.git/.github/workflows/service-ci.yml@" + "a" * 40
EXPECTED = evidence.Expected((SIGNER,), "example-org/shop", COMMIT)


def _good():
    return {
        "slsaprovenance1": {"buildDefinition": {"resolvedDependencies": [
            {"uri": "git+https://github.com/example-org/shop", "digest": {"gitCommit": COMMIT}}]}},
        "cyclonedx": {"components": [1, 2]},
        "vuln": {"metadata": {"scanFinishedOn": "2026-01-01T00:00:00.123456789Z"},
                 "scanner": {"result": {"Results": [
                     {"Vulnerabilities": [{"Severity": "CRITICAL"}, {"Severity": "LOW"}]}, {}]}}},
    }  # fmt: skip


@pytest.fixture
def cosign(monkeypatch):
    """Replaces the program, and answers the way the real one does."""
    state = SimpleNamespace(found=_good(), signer=SIGNER, digest="d" * 64, error="", calls=[])

    def run(command, **options):
        state.calls.append((command, options["env"]))
        at = command.index("--certificate-identity")
        error, out = state.error, ""
        if not error and command[at + 1] != state.signer:
            error = "Error: no matching CertificateIdentity found, last error: x"
        if not error and command[1] == "verify-attestation":
            kind = command[command.index("--type") + 1]
            if kind in state.found:
                statement = {"subject": [{"digest": {"sha256": state.digest}}],
                             "predicate": state.found[kind]}  # fmt: skip
                payload = b64encode(json.dumps(statement).encode()).decode()
                out = json.dumps({"payload": payload})
            else:
                error = "Error: no matching attestations: x"
        return subprocess.CompletedProcess(command, 1 if error else 0, out, error)

    monkeypatch.setattr(evidence.subprocess, "run", run)
    return state


def test_complete_evidence_is_accepted(cosign):
    other = SIGNER[:-1] + "b"
    expected = evidence.Expected((other, SIGNER), "example-org/shop", COMMIT)
    proof = evidence.check(IMAGE, expected, "secret-token")
    assert (proof.signer, proof.components) == (SIGNER, 2)
    assert proof.vulnerabilities["critical"] == proof.vulnerabilities["low"] == 1
    for command, environment in cosign.calls:
        assert "secret-token" not in " ".join(command) + str(environment)
        assert command[command.index("--certificate-github-workflow-sha") + 1] == COMMIT
        assert command[command.index("--certificate-github-workflow-ref") + 1] == "refs/heads/main"


def _without(kind):
    return lambda state: state.found.pop(kind)


def _vulnerable(state):
    bad = {"Severity": "CRITICAL", "FixedVersion": "2"}
    state.found["vuln"]["scanner"]["result"]["Results"][0]["Vulnerabilities"].append(bad)


def _source(state, **change):
    build = state.found["slsaprovenance1"]["buildDefinition"]
    build["resolvedDependencies"][0].update(change)


@pytest.mark.parametrize(
    ("spoil", "reason"),
    [
        (lambda s: setattr(s, "signer", "https://github.com/evil/ci.yml@x"), "signature"),
        (lambda s: setattr(s, "error", "Error: no signatures found"), "signature"),
        (_without("cyclonedx"), "contents list"),
        (_without("vuln"), "vulnerability scan"),
        (_without("slsaprovenance1"), "build record"),
        (lambda s: setattr(s, "digest", "e" * 64), "build record"),
        (lambda s: s.found.update(vuln={}), "incomplete"),
        (lambda s: s.found["cyclonedx"].pop("components"), "incomplete"),
        (_vulnerable, "critical"),
        (lambda s: _source(s, digest={"gitCommit": "f" * 40}), "different commit"),
        (lambda s: _source(s, uri="git+https://github.com/evil/example-org/shop2"), "different"),
    ],
)
def test_any_missing_or_wrong_evidence_is_rejected(cosign, spoil, reason):
    spoil(cosign)
    with pytest.raises(evidence.Rejected, match=reason):
        evidence.check(IMAGE, EXPECTED)


def test_without_an_allowed_pipeline_nothing_is_accepted(cosign):
    with pytest.raises(evidence.Rejected):
        evidence.check(IMAGE, evidence.Expected((), "example-org/shop", COMMIT))
    with pytest.raises(evidence.Rejected):
        evidence.check(IMAGE.split("@")[0] + ":latest", EXPECTED)
    assert cosign.calls == []


def test_a_broken_network_is_not_a_verdict(cosign):
    cosign.error = "Error: error updating to TUF remote mirror: dial tcp: lookup failed"
    with pytest.raises(evidence.Unavailable):
        evidence.check(IMAGE, EXPECTED)


@pytest.mark.parametrize(
    ("status", "headers", "result"),
    [
        (200, {"docker-content-digest": DIGEST}, DIGEST),
        (200, {}, evidence.Unavailable),
        (404, {}, evidence.Rejected),
        (403, {}, evidence.Unavailable),
        (500, {}, evidence.Unavailable),
    ],
)
def test_finding_a_digest(status, headers, result):
    def handle(request):
        if request.url.path == "/token":
            return httpx.Response(200, json={"token": "t"})
        return httpx.Response(status, headers=headers)

    find = lambda: evidence.find_digest("o/n", "t", transport=httpx.MockTransport(handle))  # noqa: E731
    if isinstance(result, str):
        assert find() == result
    else:
        with pytest.raises(result):
            find()


# --- Notifications ---


def _send(body, *, secret="test-only", delivery=None, event="workflow_run", tamper=b""):  # noqa: S107
    signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    headers = {"x-hub-signature-256": f"sha256={signature}", "x-github-event": event,
               "x-github-delivery": delivery or uuid.uuid4().hex}  # fmt: skip
    http = TestClient(app, raise_server_exceptions=False)
    return http.post("/api/v1/webhooks/github", content=body + tamper, headers=headers)


def _queued(db, service):
    db.rollback()
    query = "SELECT count(*) FROM procrastinate_jobs WHERE queueing_lock=:l AND status='todo'"
    return db.scalar(text(query), {"l": f"sync:{service.id}"})


def test_a_notification_starts_one_look(case, db):
    body = json.dumps({"repository": {"full_name": f"example-org/{case.slug}"}}).encode()
    assert _send(body, delivery="same-" + case.slug).json() == {"status": "accepted"}
    assert _queued(db, case.service) == 1
    assert _send(body, delivery="same-" + case.slug).json() == {"status": "duplicate"}
    assert _send(body).json() == {"status": "accepted"}  # replayed under a new name
    assert _queued(db, case.service) == 1


def test_forged_notifications_are_refused(case, db, monkeypatch):
    body = json.dumps({"repository": {"full_name": f"example-org/{case.slug}"}}).encode()
    assert _send(body, secret="guess").status_code == 401
    assert _send(body, tamper=b" ").status_code == 401
    assert _send(b"x" * (1024 * 1024 + 1)).status_code == 413
    assert _send(b"[]").status_code == 400
    monkeypatch.setattr(get_settings(), "github_webhook_secret", secret(""))
    assert _send(body, secret="").status_code == 401  # switched off means refused
    assert _queued(db, case.service) == 0


def secret(value):
    return type(get_settings().github_webhook_secret)(value)


def test_another_organization_cannot_trigger_anything(case, db):
    body = json.dumps({"repository": {"full_name": f"other/{case.slug}"}}).encode()
    assert _send(body).status_code == 202
    assert _queued(db, case.service) == 0


# --- Access, logs and running again ---


def test_other_teams_see_nothing(case, signed_in, make_team):
    case.fake.add(5)
    case.sync()
    (run,) = case.runs()["items"]
    outsider = signed_in("developer", teams=[make_team()]).http
    assert outsider.get("/api/v1/pipelines").json()["items"] == []
    for path in (f"pipelines/{run['id']}", f"pipelines/{run['id']}/logs?job=50"):
        assert outsider.get(f"/api/v1/{path}").status_code == 404
    reply = outsider.post(
        f"/api/v1/pipelines/{run['id']}/rerun", headers={"Idempotency-Key": "k" * 20}
    )
    assert reply.status_code == 404


def test_a_log_is_cleaned_and_limited(case, monkeypatch):
    case.fake.add(5)
    case.sync()
    (run,) = case.runs()["items"]
    monkeypatch.setattr("app.pipelines.router.GitHub", case.fake.client)
    url = f"/api/v1/pipelines/{run['id']}/logs"
    case.fake.log = b"2026-01-01T00:00:00.1Z \x1b[31mred\x1b[0m\n2026-01-01T00:00:01.1Z done"
    assert case.http.get(url, params={"job": 50}).json() == {
        "text": "red\ndone",
        "truncated": False,
    }
    assert case.http.get(url, params={"job": 51}).status_code == 404  # another run's job
    case.fake.log = b"start" + b"x" * 600_000 + b"the error"
    reply = case.http.get(url, params={"job": 50}).json()
    assert (
        reply["truncated"] and reply["text"].endswith("the error") and "start" not in reply["text"]
    )


def test_running_again_happens_once(case, db):
    case.fake.add(5, conclusion="failure")
    case.sync()
    (run,) = case.runs()["items"]
    url = f"/api/v1/pipelines/{run['id']}/rerun"
    assert case.http.post(url, headers={"Idempotency-Key": "k" * 20}).status_code == 202
    pipelines.rerun(uuid.UUID(run["id"]), case.fake.client)
    assert case.fake.reruns == ["rerun-failed-jobs"]
    case.fake.old[5, 1] = case.fake.runs[0]
    case.fake.add(5, "queued", run_attempt=2)
    pipelines.rerun(uuid.UUID(run["id"]), case.fake.client)  # after a crash
    assert case.fake.reruns == ["rerun-failed-jobs"]
    case.sync()
    reply = case.http.post(url, headers={"Idempotency-Key": "j" * 20})
    assert reply.json()["code"] == "not_finished"


def test_the_poll_asks_about_busy_services_more_often(case, db, monkeypatch):
    asked = []
    monkeypatch.setattr(jobs, "enqueue_once", lambda s, t, name, **k: asked.append(name))
    mine = f"sync:{case.service.id}"
    db.execute(text("UPDATE creations SET status='succeeded' WHERE service_id=:s"),
               {"s": case.service.id})  # fmt: skip
    db.commit()
    jobs.poll_pipelines.func(120)
    assert mine in asked
    asked.clear()
    jobs.poll_pipelines.func(150)
    assert mine not in asked
    case.fake.add(5, "in_progress")
    case.sync()
    jobs.poll_pipelines.func(150)
    assert mine in asked


def test_models_match_the_tables(db):
    db.scalars(select(PipelineRun).limit(1)).all()
    db.scalars(select(Artifact).limit(1)).all()
