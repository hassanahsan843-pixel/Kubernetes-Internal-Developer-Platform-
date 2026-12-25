"""Prepares the throwaway copy of tests/security/zap.py: an administrator's session, and one of
everything, so that attacks reach the code behind the first check. Prints the IDs."""

import json
import os
import uuid
from datetime import UTC, datetime

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.auth.models import LoginSession
from app.auth.service import _hash, start_session
from app.core.db import get_engine
from app.deployments.models import Deployment, ServiceEnvironment
from app.pipelines.models import Artifact, PipelineRun
from app.users.models import User, UserRole
from app.workers.jobs import activate_application
from tests.conftest import app  # with made-up settings for GitHub

ROLES = ("administrator", "developer", "devops_engineer", "platform_engineer",
         "security_engineer", "sre")  # fmt: skip


def person(session: Session, name: str) -> User:
    user = User(email=f"{name}@idp.test", name=name)
    session.add(user)
    session.flush()
    return user


with Session(get_engine()) as session, session.begin():
    attacker, other = person(session, "zap"), person(session, "other")
    # Every role together reaches the most code.
    session.add_all(UserRole(user_id=attacker.id, role=role) for role in ROLES)
    token = start_session(session, attacker)
    session.flush()
    login = session.query(LoginSession).filter_by(token_hash=_hash(token)).one()
    login.token_hash = _hash(os.environ["ZAP_SESSION"])
    login.csrf_token = os.environ["ZAP_CSRF"]
    attacker_id = attacker.id
    ids = {"user_id": str(other.id)}  # its own roles must stay

http = TestClient(app, base_url="https://testserver")
http.cookies.set("idp_session", os.environ["ZAP_SESSION"], domain="testserver.local", path="/api")
http.headers["x-csrf-token"] = os.environ["ZAP_CSRF"]


def make(path: str, body: dict) -> str:
    reply = http.post(f"/api/v1{path}", json=body, headers={"Idempotency-Key": uuid.uuid4().hex})
    assert reply.is_success, f"{path}: {reply.text}"
    return reply.json()["id"]


ids["team_id"] = ids["owner_team_id"] = make("/teams", {"slug": "attacked", "name": "Attacked"})
reply = http.put(f"/api/v1/teams/{ids['team_id']}/members/{attacker_id}")
assert reply.is_success, reply.text
ids["application_id"] = make("/applications", {
    "slug": "attacked", "name": "Attacked", "owner_team_id": ids["team_id"]})  # fmt: skip
activate_application(ids["application_id"])  # the worker does this
ids["service_id"] = make(f"/applications/{ids['application_id']}/services", {
    "slug": "attacked", "runtime": "python", "tier": 2})  # fmt: skip
with Session(get_engine()) as session, session.begin():
    now, service = datetime.now(UTC), uuid.UUID(ids["service_id"])
    run = PipelineRun(
        service_id=service, github_run_id=1, attempt=1, event="push", branch="main",
        commit_sha="a" * 40, title="Change", url="https://example.invalid", status="completed",
        conclusion="success", started_at=now, jobs=[])  # fmt: skip
    session.add(run)
    session.flush()
    artifact = Artifact(
        service_id=service, run_id=run.id, commit_sha=run.commit_sha, status="verified",
        image="ghcr.io/example-org/attacked", digest="sha256:" + "b" * 64, signer="s",
        components=1, vulnerabilities={}, scanned_at=now, verified_at=now)  # fmt: skip
    session.add(artifact)
    session.flush()
    ids |= {"run_id": str(run.id), "artifact_id": str(artifact.id)}
here = {"service_id": ids["service_id"], "environment": "dev"}
ids["deployment_id"] = make("/deployments", here | {"artifact_id": ids["artifact_id"]})
with Session(get_engine()) as session, session.begin():
    done = session.get(Deployment, uuid.UUID(ids["deployment_id"]))
    done.state, done.finished_at = "succeeded", now
    session.get(ServiceEnvironment, done.service_environment_id).known_good_id = done.id
ids["slo_id"] = make("/slos", here | {"kind": "availability", "objective": 99})
ids["incident_id"] = make("/incidents", here | {"title": "Attacked", "severity": 3})
ids["exception_id"] = make("/security/exceptions", here | {
    "policy": "require-probes", "reason": "An attack needs one", "days": 5})  # fmt: skip
print("ZAP_IDS", json.dumps(ids | {"environment": "dev", "name": "API_KEY"}), flush=True)
