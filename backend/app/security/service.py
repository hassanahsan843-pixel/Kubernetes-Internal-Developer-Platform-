"""Scans what runs again every day, and carries approved exceptions to the cluster."""

import json
import logging
import uuid
from base64 import b64decode, b64encode
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from app.applications.models import Service
from app.audit.service import record
from app.core.config import get_settings
from app.core.db import get_engine
from app.creations.github import GitHub
from app.deployments.gitops import REPOSITORY
from app.deployments.models import ACTIVE, Deployment, ServiceEnvironment
from app.pipelines import evidence
from app.pipelines.models import Artifact
from app.security import scanner
from app.security.models import Finding, PolicyException, Scan

log = logging.getLogger(__name__)
FRESH = timedelta(days=30)  # an older scan says too little about an image to release it
DAILY = timedelta(hours=20)
# The policies that an exception can lift, and their kind in the cluster. Nobody can get one for an
# unsigned image, a root user or a privileged pod.
EXCEPTIONS = {
    "require-resources": "ValidatingPolicy",
    "require-probes": "ValidatingPolicy",
    "allowed-registries": "ValidatingPolicy",
    "restrict-public-routes": "ValidatingPolicy",
    "restrict-public-services": "ValidatingPolicy",
    "verify-scan": "ImageValidatingPolicy",
}


# --- Scans ---


def running():
    """The artifacts in use: what works now in each place, and what is on its way."""
    good = (
        select(Deployment.artifact_id)
        .join(ServiceEnvironment, ServiceEnvironment.known_good_id == Deployment.id)
    )  # fmt: skip
    coming = select(Deployment.artifact_id).where(Deployment.state.in_(ACTIVE))
    return good.union(coming)


def due(session: Session) -> list[uuid.UUID]:
    """Images in use, and the newest build of each service, that were not scanned today."""
    newest = (
        select(Artifact.id).ext(distinct_on(Artifact.service_id))
        .where(Artifact.status == "verified")
        .order_by(Artifact.service_id, Artifact.id.desc())
    )  # fmt: skip
    seen = select(Scan.artifact_id).where(Scan.created_at > func.now() - DAILY)
    query = select(Artifact.id).where(
        Artifact.status == "verified", Artifact.id.not_in(seen),
        Artifact.id.in_(select(running().subquery().c.artifact_id))
        | Artifact.id.in_(select(newest.subquery().c.id)),
    )  # fmt: skip
    return list(session.scalars(query.order_by(Artifact.id)))


def scan(artifact_id: uuid.UUID, look=scanner.scan, contents=evidence.contents) -> None:
    settings = get_settings()
    with Session(get_engine(), expire_on_commit=False) as session:
        artifact, slug = session.execute(
            select(Artifact, Service.slug).join(Service, Service.id == Artifact.service_id)
            .where(Artifact.id == artifact_id)
        ).one()  # fmt: skip
    if artifact.status != "verified":
        return
    expected = evidence.Expected((artifact.signer,), f"{settings.github_owner}/{slug}",
                                 artifact.commit_sha)  # fmt: skip
    listed = contents(f"{artifact.image}@{artifact.digest}", expected,
                      settings.registry_token.get_secret_value())  # fmt: skip
    report = look(listed, settings.scanner_cache)
    if datetime.now(UTC) - report.known_until > timedelta(days=3):
        raise evidence.Unavailable("The list of known vulnerabilities is too old.")
    with Session(get_engine()) as session, session.begin():
        _store(session, artifact_id, report)


def _store(session: Session, artifact_id: uuid.UUID, report: scanner.Report) -> None:
    now = datetime.now(UTC)
    artifact = session.get(Artifact, artifact_id, with_for_update=True)
    known = {(f.vulnerability, f.package, f.installed): f for f in session.scalars(
        select(Finding).where(Finding.artifact_id == artifact_id))}  # fmt: skip
    seen = set()
    for item in report.findings:
        key = (item.vulnerability, item.package, item.installed)
        seen.add(key)
        saved = known.get(key)
        if not saved:
            saved = Finding(artifact_id=artifact_id, first_seen_at=now, vulnerability=key[0],
                            package=key[1], installed=key[2])  # fmt: skip
            session.add(saved)
        saved.fixed, saved.severity, saved.title = item.fixed, item.severity, item.title
        saved.url, saved.last_seen_at, saved.gone_at = item.url, now, None
    for key, saved in known.items():
        if key not in seen and not saved.gone_at:
            saved.gone_at = now
    session.add(Scan(artifact_id=artifact_id, known_until=report.known_until, counts=report.counts))
    before = artifact.vulnerabilities or {}
    artifact.vulnerabilities, artifact.scanned_at = report.counts, now
    if report.counts["critical"] > before.get("critical", 0):
        record(session, "system", "artifact.critical_found", "artifact", artifact_id,
               before={"critical": before.get("critical", 0)},
               after={"critical": report.counts["critical"]})  # fmt: skip


def refusal(session: Session, artifact: Artifact, place_id: uuid.UUID) -> str | None:
    """Why the contents of this image may not go to production now."""
    if active(session, place_id, "verify-scan"):
        return None
    if not artifact.scanned_at or datetime.now(UTC) - artifact.scanned_at > FRESH:
        return "The last vulnerability scan of this image is too old. Scan it again first."
    names = list(session.scalars(
        select(Finding.vulnerability)
        .where(Finding.artifact_id == artifact.id, Finding.severity == "critical",
               Finding.fixed != "", Finding.gone_at.is_(None))
        .distinct().order_by(Finding.vulnerability).limit(3)
    ))  # fmt: skip
    if names:
        return (f"This image has critical vulnerabilities that already have a fix: "
                f"{', '.join(names)}. Update it, or ask for an exception.")  # fmt: skip
    return None


# --- Exceptions ---


def _valid():
    return (PolicyException.decision == "approved", PolicyException.ended_at.is_(None),
            PolicyException.expires_at > func.now())  # fmt: skip


def active(session: Session, place_id: uuid.UUID, policy: str) -> bool:
    return session.scalar(
        select(PolicyException.id)
        .where(PolicyException.service_environment_id == place_id,
               PolicyException.policy == policy, *_valid()).limit(1)
    ) is not None  # fmt: skip


def manifest(item: PolicyException, namespace: str) -> dict:
    return {
        "apiVersion": "policies.kyverno.io/v1", "kind": "PolicyException",
        "metadata": {"name": f"exception-{item.id}", "namespace": "kyverno"},
        "spec": {
            "policyRefs": [{"name": item.policy, "kind": EXCEPTIONS[item.policy]}],
            "matchConditions": [{
                "name": "one-place", "expression": f"object.metadata.namespace == '{namespace}'"}],
            # The cluster ends it by itself, even when the platform is away.
            "expiresAt": item.expires_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "reportResult": "skip",
        },
    }  # fmt: skip


def end_expired(session: Session) -> None:
    ended = session.scalars(
        update(PolicyException)
        .where(PolicyException.ended_at.is_(None), PolicyException.expires_at <= func.now())
        .values(ended_at=func.now(), published_at=None).returning(PolicyException.id)
    )  # fmt: skip
    for identifier in ended.all():
        record(session, "system", "exception.expired", "policy_exception", identifier)


def unpublished(session: Session) -> list[uuid.UUID]:
    """Decisions that Git does not show yet. A rejected request never reaches Git."""
    query = select(PolicyException.id).where(
        PolicyException.decision == "approved", PolicyException.published_at.is_(None))  # fmt: skip
    return list(session.scalars(query))


def publish(exception_id: uuid.UUID, github=GitHub) -> None:
    """Bring the file of one exception in line with its state."""
    with Session(get_engine(), expire_on_commit=False) as session:
        item, namespace = session.execute(
            select(PolicyException, ServiceEnvironment.namespace)
            .join(ServiceEnvironment, ServiceEnvironment.id
                  == PolicyException.service_environment_id)
            .where(PolicyException.id == exception_id)
        ).one()  # fmt: skip
    if item.decision != "approved":
        return
    ended = item.ended_at is not None or item.expires_at <= datetime.now(UTC)
    wanted = json.dumps(manifest(item, namespace), indent=2).encode() + b"\n"
    with github() as api:
        url = f"/repos/{api.owner}/{REPOSITORY}/contents/exceptions/{item.id}.json"
        held = api._call("GET", url, missing_ok=True, params={"ref": "main"})
        body = {"branch": "main"} | ({"sha": held["sha"]} if held else {})
        if ended and held:
            body["message"] = f"End the exception from {item.policy} for {namespace}"
            api._call("DELETE", url, json=body)
        elif not ended and (not held or b64decode(held["content"]) != wanted):
            body["message"] = f"Allow {namespace} an exception from {item.policy}"
            api._call("PUT", url, json=body | {"content": b64encode(wanted).decode()})
    with Session(get_engine()) as session, session.begin():
        session.execute(
            update(PolicyException)
            .where(PolicyException.id == exception_id,
                   PolicyException.updated_at == item.updated_at)
            .values(published_at=func.now(), updated_at=item.updated_at)
        )  # fmt: skip
