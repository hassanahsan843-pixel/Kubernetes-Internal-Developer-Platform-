import asyncio
import os
import re
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import httpx
import psycopg
import pytest
from pydantic import SecretStr
from sqlalchemy import func, select, text

from app import notifications
from app.applications.models import Application
from app.audit.service import AuditLog, record, verify
from app.core.config import get_settings
from app.core.db import SPARE, get_engine
from app.main import app
from app.workers.jobs import activate_application, clean_expired, enqueue
from tests.conftest import key, unique

# --- Requests that arrive twice or at the same time ---


def test_the_same_request_sent_ten_times_at_once_creates_one_application(signed_in, make_team, db):
    team = make_team()
    owner = signed_in("developer", teams=[team]).http
    body = {"slug": unique("app"), "name": "Shop", "owner_team_id": team}
    headers = key()
    with ThreadPoolExecutor(10) as pool:
        send = lambda _: owner.post("/api/v1/applications", json=body, headers=headers)  # noqa: E731
        replies = list(pool.map(send, range(10)))
    assert {r.status_code for r in replies} == {202}
    assert len({r.json()["id"] for r in replies}) == 1
    app_id = replies[0].json()["id"]
    entries = select(func.count()).where(AuditLog.target_id == app_id)
    assert db.scalar(entries.where(AuditLog.action == "application.registered")) == 1
    count = text("SELECT count(*) FROM procrastinate_jobs WHERE args->>'application_id' = :id")
    assert db.scalar(count, {"id": app_id}) == 1

    changed = owner.post("/api/v1/applications", json=body | {"name": "Other"}, headers=headers)
    assert (changed.status_code, changed.json()["code"]) == (409, "idempotency_key_reused")
    again = owner.post("/api/v1/applications", json=body, headers=key())
    assert (again.status_code, again.json()["code"]) == (409, "slug_taken")


def test_an_edit_based_on_old_data_is_refused(register):
    made = register()
    url = f"/api/v1/applications/{made.app['id']}"
    tag = made.owner.http.get(url).headers["etag"]
    first = made.owner.http.patch(url, json={"name": "New"}, headers={"If-Match": tag})
    assert first.status_code == 200
    stale = made.owner.http.patch(url, json={"name": "Old"}, headers={"If-Match": tag})
    assert stale.status_code == 412
    assert made.owner.http.get(url).json()["name"] == "New"


def test_pages_cover_every_application_once(signed_in, make_team):
    team = make_team()
    owner = signed_in("developer", teams=[team]).http
    for _ in range(5):
        body = {"slug": unique("app"), "name": "A", "owner_team_id": team}
        assert owner.post("/api/v1/applications", json=body, headers=key()).status_code == 202
    seen, cursor = [], ""
    while True:
        reply = owner.get(f"/api/v1/applications?limit=2{cursor}").json()
        seen += [item["id"] for item in reply["items"]]
        if not reply["next_cursor"]:
            break
        cursor = f"&cursor={reply['next_cursor']}"
    assert len(seen) == len(set(seen)) == 5


def test_search_matches_text_literally(register):
    made = register()
    find = lambda q: made.owner.http.get("/api/v1/applications", params={"q": q}).json()["items"]  # noqa: E731
    assert [item["id"] for item in find("SHO")] == [made.app["id"]]
    assert find("%") == find("_") == find("nothing") == []


def test_errors_carry_a_correlation_id_and_hide_input(signed_in):
    client = signed_in("administrator").http
    sent = {"slug": "Not Valid", "name": "hunter2-secret" * 20}
    headers = key() | {"X-Correlation-ID": "trace-12345678"}
    reply = client.post("/api/v1/teams", json=sent, headers=headers)
    assert reply.status_code == 422
    assert reply.headers["content-type"] == "application/problem+json"
    assert reply.json()["correlation_id"] == reply.headers["x-correlation-id"] == "trace-12345678"
    assert "hunter2" not in reply.text
    assert reply.headers["cache-control"] == "no-store"


def test_the_last_administrator_cannot_be_removed(signed_in, superuser):
    superuser.execute("DELETE FROM user_roles WHERE role = 'administrator'")
    admin, other = signed_in("administrator"), signed_in()
    mine = f"/api/v1/users/{admin.id}/roles"
    reply = admin.http.put(mine, json={"roles": []})
    assert (reply.status_code, reply.json()["code"]) == (409, "last_administrator")
    promote = admin.http.put(f"/api/v1/users/{other.id}/roles", json={"roles": ["administrator"]})
    assert promote.json()["roles"] == ["administrator"]
    assert admin.http.put(mine, json={"roles": ["developer"]}).status_code == 200
    assert admin.http.get("/api/v1/users").status_code == 403  # takes effect at once


# --- Audit log ---


def test_the_runtime_role_cannot_change_the_audit_log(db):
    for statement in ("UPDATE audit_logs SET actor = 'x'", "DELETE FROM audit_logs",
                      "TRUNCATE audit_logs", "DROP TRIGGER audit_logs_append_only ON audit_logs",
                      "UPDATE alembic_version SET version_num = 'x'"):  # fmt: skip
        with psycopg.connect(os.environ["IDP_DATABASE_URL"]) as connection:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                connection.execute(statement)


def test_even_the_owner_is_stopped_by_the_trigger(signed_in):
    signed_in()
    for statement in ("UPDATE audit_logs SET actor = 'x'", "DELETE FROM audit_logs"):
        with psycopg.connect(os.environ["IDP_MIGRATION_URL"]) as connection:
            with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
                connection.execute(statement)


@pytest.mark.parametrize("change", ["actor = 'someone else'", "after = '{\"roles\": []}'"])
def test_tampering_by_a_superuser_is_detected(change, db, superuser):
    for number in range(3):
        record(db, "tester", "test.event", "test", number, after={"n": number})
    db.commit()
    assert verify(db)["valid"]
    db.rollback()
    seq = superuser.execute("SELECT max(seq) - 1 FROM audit_logs").fetchone()[0]
    before = superuser.execute(
        "SELECT actor, after::text FROM audit_logs WHERE seq = %s", [seq]
    ).fetchone()
    superuser.execute("ALTER TABLE audit_logs DISABLE TRIGGER audit_logs_append_only")
    try:
        superuser.execute(f"UPDATE audit_logs SET {change} WHERE seq = %s", [seq])
        result = verify(db)
        assert (result["valid"], result["broken_at"]) == (False, seq)
    finally:
        db.rollback()
        superuser.execute(
            "UPDATE audit_logs SET actor = %s, after = %s::jsonb WHERE seq = %s", [*before, seq]
        )
        superuser.execute("ALTER TABLE audit_logs ENABLE TRIGGER audit_logs_append_only")
    assert verify(db)["valid"]


def test_a_removed_entry_is_detected(db, superuser):
    for number in range(3):
        record(db, "tester", "test.event", "test", number)
    db.commit()
    with superuser.transaction(force_rollback=True):
        superuser.execute("ALTER TABLE audit_logs DISABLE TRIGGER audit_logs_append_only")
        superuser.execute(
            "DELETE FROM audit_logs WHERE seq = (SELECT max(seq) - 1 FROM audit_logs)"
        )
        rows = superuser.execute("SELECT hash, prev_hash FROM audit_logs ORDER BY seq").fetchall()
        links = [b[1] == a[0] for a, b in zip(rows, rows[1:], strict=False)]
        assert links.count(False) == 1


def test_a_rolled_back_change_leaves_no_audit_entry_or_job(db):
    marker = str(uuid.uuid4())
    record(db, "tester", "test.event", "test", marker)
    enqueue(db, activate_application, application_id=marker)
    db.rollback()
    assert not db.scalar(select(AuditLog.seq).where(AuditLog.target_id == marker))
    count = text("SELECT count(*) FROM procrastinate_jobs WHERE args->>'application_id' = :id")
    assert db.scalar(count, {"id": marker}) == 0


# --- Jobs ---


def _until(check, seconds=40):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if value := check():
            return value
        time.sleep(0.2)
    raise AssertionError(f"not true within {seconds} s")


def _worker(port=9100):
    environment = os.environ | {"IDP_METRICS_PORT": str(port)}
    return subprocess.Popen([sys.executable, "-m", "app.workers.main"], env=environment)  # noqa: S603


def test_killing_the_worker_mid_job_loses_nothing(register, db, superuser):
    app_id = register().app["id"]
    find = "SELECT status::text FROM procrastinate_jobs WHERE args->>'application_id' = %s"
    # Holding the row makes the job stop halfway, after the worker has taken it.
    db.execute(select(Application).where(Application.id == uuid.UUID(app_id)).with_for_update())
    first = _worker()
    second = None
    try:
        _until(lambda: superuser.execute(find, [app_id]).fetchone() == ("doing",))
        first.kill()
        first.wait()
        db.rollback()
        assert superuser.execute(find, [app_id]).fetchone() == ("doing",)
        second = _worker()

        def status():
            db.rollback()
            return db.scalar(select(Application.status).where(Application.id == uuid.UUID(app_id)))

        _until(lambda: status() == "active")
    finally:
        for process in (first, second):
            if process and process.poll() is None:
                process.terminate()
                process.wait(30)
    activated = select(func.count()).where(
        AuditLog.target_id == app_id, AuditLog.action == "application.activated"
    )
    assert db.scalar(activated) == 1
    assert verify(db)["valid"]


def test_a_failed_job_can_be_retried_by_an_operator(signed_in, db, superuser):
    job = enqueue(db, activate_application, application_id=str(uuid.uuid4()))
    db.commit()
    superuser.execute("UPDATE procrastinate_jobs SET status = 'doing' WHERE id = %s", [job])
    superuser.execute("UPDATE procrastinate_jobs SET status = 'failed' WHERE id = %s", [job])
    operator = signed_in("devops_engineer").http
    assert job in [item["id"] for item in operator.get("/api/v1/jobs/failed").json()]
    assert operator.post(f"/api/v1/jobs/{job}/retry").status_code == 202
    state = superuser.execute("SELECT status::text FROM procrastinate_jobs WHERE id = %s", [job])
    assert state.fetchone() == ("todo",)
    assert operator.post(f"/api/v1/jobs/{job}/retry").status_code == 404


def test_many_people_at_once(signed_in):
    """More requests than threads and connections together. They must not block each other."""
    cookie = dict(signed_in("developer").http.cookies)

    async def crowd():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), cookies=cookie,
                                     base_url="https://testserver") as client:  # fmt: skip
            return await asyncio.gather(*(client.get("/api/v1/deployments") for _ in range(200)))

    assert {reply.status_code for reply in asyncio.run(crowd())} == {200}


def test_old_sessions_are_removed_and_young_ones_stay(signed_in, db, superuser):
    def left():
        rows = superuser.execute("SELECT user_id::text FROM sessions").fetchall()
        return {row[0] for row in rows}

    old, young = signed_in("developer").id, signed_in("developer").id
    for person, days in ((old, 8), (young, 6)):
        superuser.execute("UPDATE sessions SET expires_at = now() - make_interval(days => %s)"
                          " WHERE user_id = %s", [days, person])  # fmt: skip
    clean_expired(0)
    assert old not in left() and young in left()


def test_two_workers_share_the_work_and_do_nothing_twice(register, db, superuser):
    workers = [_worker(9101), _worker(9102)]
    alive = ("SELECT count(*) >= 2 FROM procrastinate_workers "
             "WHERE last_heartbeat > now() - interval '3 seconds'")  # fmt: skip
    try:
        _until(lambda: superuser.execute(alive).fetchone()[0])
        apps = [register().app["id"] for _ in range(20)]
        _until(lambda: _all_active(db, apps))
        assert superuser.execute(alive).fetchone()[0]
    finally:
        for process in workers:
            process.terminate()
        for process in workers:
            process.wait(30)
    entries = select(func.count()).where(
        AuditLog.target_id.in_(apps), AuditLog.action == "application.activated"
    )
    assert db.scalar(entries) == len(apps)
    assert verify(db)["valid"]


def _all_active(db, apps):
    db.rollback()
    active = select(func.count()).where(Application.id.in_([uuid.UUID(a) for a in apps]),
                                        Application.status == "active")  # fmt: skip
    return db.scalar(active) == len(apps)


def test_a_database_without_a_free_connection_is_reported_and_recovers(signed_in):
    person = signed_in("developer").http
    engine = get_engine()
    most = get_settings().database_connections + SPARE
    held = [engine.connect() for _ in range(most - engine.pool.checkedout())]
    try:
        reply = person.get("/api/v1/deployments")
        assert (reply.status_code, reply.json()["code"]) == (503, "database_unavailable")
    finally:
        for connection in held:
            connection.close()
    assert person.get("/api/v1/deployments").status_code == 200


def test_the_platform_counts_connections(signed_in):
    text = signed_in("developer").http.get("/metrics").text
    assert 'idp_database_connections{login="idp_app",state="active"}' in text
    for name in ("idp_database_connections_limit", "idp_scans_overdue"):
        assert re.search(rf"^{name} \d", text, re.MULTILINE), name


def test_announcements(monkeypatch, db):
    place = SimpleNamespace(slug="production", requires_approval=True)
    dev = SimpleNamespace(slug="dev", requires_approval=False)
    service = SimpleNamespace(slug="shop")

    def told(state, environment, **more):
        db.execute(text("DELETE FROM procrastinate_jobs WHERE task_name = 'notify.send'"))
        item = SimpleNamespace(**{"state": state, "reason": None, "test": False, "id": 1} | more)
        notifications.release(db, item, service, environment, "All checks passed")
        find = text("SELECT args->>'text' FROM procrastinate_jobs WHERE task_name = 'notify.send'")
        return db.scalar(find)

    assert told("rolled_back", place) is None  # switched off
    address = "https://chat.invalid/secret"
    monkeypatch.setattr(get_settings(), "notify_url", SecretStr(address))
    assert told("succeeded", dev) is None and told("progressing", place) is None
    assert told("rolled_back", dev, test=True) is None
    assert "shop in production is released: All checks passed" in told("succeeded", place)
    assert "went back" in told("rolled_back", dev, reason="error rate")
    db.rollback()
    sent = []
    room = lambda request: sent.append(request) or httpx.Response(200)  # noqa: E731
    notifications.send("Hello", httpx.MockTransport(room))
    assert (str(sent[0].url), sent[0].content) == (address, b'{"text":"Hello"}')
