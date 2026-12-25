import json
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import psycopg
import pytest
from sqlalchemy import func, select, text

from app.audit.service import AuditLog
from app.core.config import get_settings
from app.deployments.models import ServiceEnvironment
from app.pipelines import evidence
from app.pipelines.models import Artifact
from app.security import reports, scanner, service
from app.security.models import Finding, Scan
from app.workers.jobs import scan_running
from tests.test_deployments import world  # noqa: F401
from tests.test_environments import FakeCluster

TODAY = datetime.now(UTC)
REASON = "Moved to another registry next week"


def found(name="CVE-2026-1", severity="critical", fixed="2.0", package="openssl"):
    return scanner.Found(name, package, "1.0", fixed, severity, "Bad", "https://x")


def scan(artifact, *items, known=TODAY):
    service.scan(uuid.UUID(artifact), lambda *_: scanner.Report(known, items), lambda *_: {})


@pytest.fixture
def security(signed_in):
    return signed_in("security_engineer")


@pytest.fixture
def placed(world, db):  # noqa: F811
    """A build that runs in dev."""
    world.artifact = world.build()
    world.first = world.deploy(world.artifact).json()["id"]
    assert world.finish(world.first)["state"] == "succeeded"
    world.place = db.scalar(select(ServiceEnvironment).where(
        ServiceEnvironment.service_id == world.service))  # fmt: skip
    return world


# --- The scanner ---


def test_the_scanner_output_is_read():
    item = {"VulnerabilityID": "CVE-1", "PkgName": "p", "InstalledVersion": "1",
            "Severity": "CRITICAL", "FixedVersion": "2", "Title": "a\n b",
            "PrimaryURL": "u"}  # fmt: skip
    odd = item | {"VulnerabilityID": "CVE-2", "Severity": "NEW"}
    del odd["FixedVersion"]
    result = {"Results": [{"Vulnerabilities": [item, item, odd]}, {"Vulnerabilities": None}, {}]}
    version = {"VulnerabilityDB": {"UpdatedAt": "2026-12-20T00:00:00.123456789Z"}}
    report = scanner.read(result, version)
    assert report.counts == {"critical": 1, "high": 0, "medium": 0, "low": 0, "unknown": 1}
    assert report.findings[0].title == "a b" and report.findings[1].fixed == ""
    assert report.known_until.year == 2026


@pytest.mark.parametrize("answer", ['{"Results": [{"Vulnerabilities": [{}]}]}', "nonsense"])
def test_an_unreadable_answer_is_no_clean_bill(monkeypatch, answer):
    monkeypatch.setattr(scanner, "_trivy", lambda *a, **k: answer if a[0] == "sbom" else "{}")
    with pytest.raises(evidence.Unavailable):
        scanner.scan({}, "/tmp")  # noqa: S108


def test_a_missing_scanner_is_no_clean_bill(monkeypatch):
    monkeypatch.setenv("PATH", "")
    with pytest.raises(evidence.Unavailable):
        scanner.scan({}, "/tmp")  # noqa: S108


# --- Scans ---


def test_findings_appear_stay_and_go(placed, db):
    scan(placed.artifact, found(), found("CVE-2", "low", ""))
    first = {f.vulnerability: f for f in db.scalars(
        select(Finding).where(Finding.artifact_id == uuid.UUID(placed.artifact)))}  # fmt: skip
    assert set(first) == {"CVE-2026-1", "CVE-2"}
    scan(placed.artifact, found("CVE-2", "high", "3.0"))
    db.expire_all()
    gone, kept = first["CVE-2026-1"], first["CVE-2"]
    assert gone.gone_at and not kept.gone_at
    assert (kept.severity, kept.fixed) == ("high", "3.0")
    assert kept.first_seen_at < kept.last_seen_at
    scan(placed.artifact, found())
    db.expire_all()
    assert gone.gone_at is None  # it came back
    artifact = db.get(Artifact, uuid.UUID(placed.artifact))
    assert artifact.vulnerabilities["critical"] == 1
    logged = db.scalar(select(func.count()).select_from(AuditLog).where(
        AuditLog.action == "artifact.critical_found", AuditLog.target_id == str(artifact.id)
    ))  # fmt: skip
    assert logged == 2


def test_an_old_list_of_vulnerabilities_proves_nothing(placed, db):
    with pytest.raises(evidence.Unavailable):
        scan(placed.artifact, known=TODAY - timedelta(days=4))
    assert not db.scalar(select(Scan.id).where(Scan.artifact_id == uuid.UUID(placed.artifact)))


def test_only_what_runs_or_comes_next_is_scanned(placed, db):
    middle, newest = placed.build(), placed.build()
    placed.build("rejected")
    due = {str(i) for i in service.due(db)}
    assert {placed.artifact, newest} <= due and middle not in due
    scan(newest)
    db.rollback()
    due = {str(i) for i in service.due(db)}
    assert placed.artifact in due and newest not in due


def test_every_scan_waits_once_and_one_runs_at_a_time(placed, db):
    waiting = text("SELECT lock FROM procrastinate_jobs WHERE queueing_lock = :name "
                   "AND status = 'todo'")  # fmt: skip
    for _ in range(2):
        scan_running(0)
    locks = db.scalars(waiting, {"name": f"scan:{placed.artifact}"}).all()
    assert locks == ["scan"]


def test_a_person_can_ask_for_a_scan(placed, signed_in, security):
    path = f"/api/v1/security/scans/{placed.artifact}"
    assert placed.http.post(path).status_code == 202
    assert security.http.post(path).status_code == 202
    assert signed_in("developer").http.post(path).status_code == 404
    assert signed_in("sre").http.post(path).status_code == 403


# --- What a scan means for production ---


def reason(world, db):  # noqa: F811
    artifact = db.get(Artifact, uuid.UUID(world.artifact), populate_existing=True)
    return service.refusal(db, artifact, world.place.id)


def test_production_refuses_fixable_critical_and_old_scans(placed, db):
    assert reason(placed, db) is None
    scan(placed.artifact, found(fixed=""), found("CVE-3", "high"))
    assert reason(placed, db) is None  # nothing can be done about the first, and it is visible
    scan(placed.artifact, found())
    assert "CVE-2026-1" in reason(placed, db)
    scan(placed.artifact)
    assert reason(placed, db) is None
    db.execute(text("UPDATE artifacts SET scanned_at = now() - interval '31 days' WHERE id = :i"),
               {"i": placed.artifact})  # fmt: skip
    assert "too old" in reason(placed, db)


def test_only_production_asks_for_it(placed, db):
    """Dev is where a repair is tried out, and a rollback must always work."""
    scan(placed.artifact, found())
    again = placed.deploy(placed.artifact).json()["id"]
    assert placed.finish(again)["state"] == "succeeded"
    staging = placed.deploy(placed.artifact, "staging").json()["id"]
    assert placed.finish(staging)["state"] == "succeeded"
    refused = placed.deploy(placed.artifact, "production")
    assert refused.status_code in (409, 422) and "CVE-2026-1" in refused.text


# --- Exceptions ---


def ask(world, client=None, **changes):  # noqa: F811
    body = {"service_id": str(world.service), "environment": "dev", "policy": "verify-scan",
            "reason": REASON, "days": 7} | changes  # fmt: skip
    return (client or world.http).post("/api/v1/security/exceptions", json=body)


def decide(person, item, decision="approved"):
    return person.http.post(f"/api/v1/security/exceptions/{item['id']}/decision",
                            json={"decision": decision, "comment": "Seen"})  # fmt: skip


class Git:
    def __init__(self, world):  # noqa: F811
        self.git = world.git

    def handle(self, request):
        if request.method == "DELETE":
            name = request.url.path.split("/contents/")[1]
            assert json.loads(request.content)["sha"] == self.git.files.pop(name)[1]
            return httpx.Response(200, json={"commit": {}})
        return self.git.handle(request)

    def client(self):
        from app.creations.github import GitHub

        return GitHub(httpx.MockTransport(self.handle))


def test_an_exception_from_request_to_end(placed, db, security):
    git = Git(placed)
    item = ask(placed).json()
    assert item["state"] == "waiting" and not item["can_decide"] and item["can_end"]
    assert ask(placed).status_code == 409
    scan(placed.artifact, found())
    assert reason(placed, db)
    service.publish(uuid.UUID(item["id"]), git.client)
    assert not placed.git.files.keys() & {f"exceptions/{item['id']}.json"}  # not approved yet

    done = decide(security, item).json()
    assert done["state"] == "active" and not done["in_cluster"]
    assert reason(placed, db) is None
    for _ in range(2):
        service.publish(uuid.UUID(item["id"]), git.client)
    name = f"exceptions/{item['id']}.json"
    held = placed.git.content(name)
    assert held["spec"]["policyRefs"] == [{"name": "verify-scan", "kind": "ImageValidatingPolicy"}]
    assert placed.place.namespace in held["spec"]["matchConditions"][0]["expression"]
    assert datetime.fromisoformat(held["spec"]["expiresAt"]) < TODAY + timedelta(days=8)
    assert len([c for c in placed.git.commits if c["path"] == name]) == 1
    seen = placed.http.get("/api/v1/security/exceptions").json()
    assert [e["in_cluster"] for e in seen] == [True]

    over = placed.http.post(f"/api/v1/security/exceptions/{item['id']}/end").json()
    assert over["state"] == "ended" and not over["in_cluster"]
    assert reason(placed, db)
    assert uuid.UUID(item["id"]) in service.unpublished(db)
    db.rollback()
    for _ in range(2):
        service.publish(uuid.UUID(item["id"]), git.client)
    assert name not in placed.git.files
    assert uuid.UUID(item["id"]) not in service.unpublished(db)
    assert placed.http.get("/api/v1/security/exceptions").json() == []
    assert len(placed.http.get("/api/v1/security/exceptions?show=all").json()) == 1
    assert ask(placed).status_code == 201


def test_it_ends_by_itself(placed, db, security, superuser):
    item = ask(placed).json()
    decide(security, item)
    superuser.execute("UPDATE policy_exceptions SET created_at = now() - interval '9 days', "
                      "expires_at = now() - interval '1 second', published_at = now() "
                      "WHERE id = %s", [item["id"]])  # fmt: skip
    scan(placed.artifact, found())
    assert reason(placed, db)
    db.rollback()
    service.end_expired(db)
    db.commit()
    assert uuid.UUID(item["id"]) in service.unpublished(db)


def test_nobody_decides_on_their_own_request(placed, db, signed_in, make_team):
    both = signed_in("developer", "security_engineer", teams=[placed.team])
    item = ask(placed, both.http).json()
    assert not item["can_decide"]
    assert decide(both, item).status_code == 403
    with pytest.raises(psycopg.errors.CheckViolation):
        db.connection().connection.driver_connection.execute(
            "UPDATE policy_exceptions SET decision = 'approved', decided_by = requested_by, "
            "decided_at = now() WHERE id = %s", [item["id"]])  # fmt: skip


def test_who_may_ask_and_decide(placed, signed_in, security):
    assert ask(placed, signed_in("developer").http).status_code == 404
    assert ask(placed, security.http).status_code == 403
    item = ask(placed).json()
    for role in ("developer", "sre", "devops_engineer", "platform_engineer", "administrator"):
        assert decide(signed_in(role), item).status_code == 403, role
    assert decide(security, item, "rejected").json()["state"] == "rejected"
    assert decide(security, item).status_code == 409


@pytest.mark.parametrize("change", [
    {"policy": "verify-signature"}, {"policy": "deny-privileged"}, {"policy": "require-non-root"},
    {"policy": "x"}, {"days": 91}, {"days": 0}, {"reason": "because"}])  # fmt: skip
def test_some_things_are_never_allowed(placed, change):
    assert ask(placed, **change).status_code == 422


# --- What the cluster says ---


@pytest.fixture
def cluster(monkeypatch):
    fake = FakeCluster()
    monkeypatch.setattr(get_settings(), "cluster_url", "https://cluster.invalid")
    monkeypatch.setattr(
        get_settings(), "cluster_token", type(get_settings().cluster_token)("reader")
    )
    real = reports.violations
    monkeypatch.setattr(reports, "violations", lambda: real(fake.client))
    return fake


def test_the_page_shows_what_is_broken_and_hides_other_teams(placed, cluster, signed_in):
    def look(client=placed.http):
        return client.get("/api/v1/security/overview").json()

    assert look()["policies"] == "not_installed"
    result = {"policy": "require-probes", "result": "fail", "message": "No probe"}
    cluster.objects[reports.PATH] = {"metadata": {}, "items": [{
        "metadata": {"namespace": placed.place.namespace}, "scope": {"kind": "Pod", "name": "p"},
        "results": [result, result | {"result": "pass"}, result | {"result": "skip"}],
    }]}  # fmt: skip
    seen = look()
    assert seen["policies"] == "checked"
    assert seen["places"][0]["violations"] == [
        {"policy": "require-probes", "about": "Pod p", "message": "No probe"}]  # fmt: skip
    assert look(signed_in("developer").http)["places"] == []
    cluster.fail = "policyreports"
    seen = look()
    assert seen["policies"] == "unknown" and seen["places"][0]["violations"] is None


def test_findings_are_listed_worst_first(placed, signed_in):
    scan(placed.artifact, found("CVE-9", "low", ""), found("CVE-8"), found("CVE-7", "high", ""))
    path = f"/api/v1/security/findings?service_id={placed.service}"
    seen = placed.http.get(path).json()
    assert [i["vulnerability"] for i in seen["items"]] == ["CVE-8", "CVE-7", "CVE-9"]
    assert seen["total"] == 3 and seen["items"][0]["environments"] == ["dev"]
    assert placed.http.get(f"{path}&fixable=true").json()["total"] == 1
    assert placed.http.get(f"{path}&severity=high").json()["total"] == 1
    assert signed_in("developer").http.get(path).json() == {"items": [], "total": 0}
