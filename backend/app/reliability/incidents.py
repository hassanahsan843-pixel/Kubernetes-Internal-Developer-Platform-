"""Incidents: opened by alerts, by releases that went wrong, or by people.

Everything here runs in the caller's transaction. One service in one environment has at most
one open incident, so an outage that sets off five alerts is still one thing to work on.
"""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import notifications
from app.applications.models import Service
from app.audit.service import record
from app.deployments.models import ConfigVersion, Deployment, ServiceEnvironment
from app.environments.models import Environment
from app.reliability.models import OVER, Incident, IncidentEvent

BEFORE = timedelta(minutes=60)  # how far back a change can be the reason
QUIET = timedelta(minutes=2)  # a restart of the monitoring must not look like recovery
REOPEN = timedelta(hours=24)
NEXT = {
    "detected": ("acknowledged",),
    "acknowledged": ("investigating", "resolved"),
    "investigating": ("mitigating", "resolved"),
    "mitigating": ("investigating", "resolved"),
    "resolved": ("investigating", "closed"),
    "closed": (),
}
IMPACT = {"down": 0, "fast": 0, "medium": 1, "slow": 2}


def severity(tier: int, production: bool, impact: int) -> int:
    """1 is worst. Outside production nobody is woken up."""
    return min(4, tier + impact) if production else 4


def note(session: Session, incident: Incident, kind: str, message: str, *, at=None,
         actor="system", deployment_id=None) -> None:  # fmt: skip
    session.add(IncidentEvent(
        incident_id=incident.id, at=at or datetime.now(UTC), kind=kind, message=message[:2000],
        actor=actor, deployment_id=deployment_id,
    ))  # fmt: skip


def current(session: Session, place_id: uuid.UUID) -> Incident | None:
    return session.scalar(
        select(Incident)
        .where(Incident.service_environment_id == place_id, Incident.state.not_in(OVER))
        .with_for_update()
    )


def _responsible(session: Session, place_id: uuid.UUID, started: datetime) -> Deployment | None:
    """The last release that reached the cluster shortly before the trouble began."""
    return session.scalar(
        select(Deployment)
        .where(Deployment.service_environment_id == place_id, Deployment.commit_sha.is_not(None),
               Deployment.created_at <= started, Deployment.rollback_of_id.is_(None))
        .where((Deployment.finished_at.is_(None)) | (Deployment.finished_at >= started - BEFORE))
        .order_by(Deployment.id.desc()).limit(1)
    )  # fmt: skip


def _changes(session: Session, incident: Incident) -> None:
    """Write down what changed shortly before, so nobody has to look for it."""
    since, place = incident.started_at - BEFORE, incident.service_environment_id
    for item in session.scalars(
        select(Deployment)
        .where(Deployment.service_environment_id == place, Deployment.commit_sha.is_not(None),
               Deployment.created_at.between(since, incident.detected_at))
        .order_by(Deployment.id)
    ):  # fmt: skip
        version = str(item.release["values"]["version"])[:7]
        what = "Going back to" if item.rollback_of_id else "Release of"
        note(session, incident, "deployment", f"{what} {version} was started",
             at=item.created_at, deployment_id=item.id)  # fmt: skip
    for item in session.scalars(
        select(ConfigVersion)
        .where(ConfigVersion.service_environment_id == place,
               ConfigVersion.created_at.between(since, incident.detected_at))
        .order_by(ConfigVersion.version)
    ):  # fmt: skip
        names = ", ".join(sorted(item.values)) or "defaults"
        note(session, incident, "configuration", f"Settings version {item.version}: {names}",
             at=item.created_at)  # fmt: skip


def open_incident(session: Session, place: ServiceEnvironment, *, title: str, level: int,
                  source: str, started: datetime, actor="system",
                  deployment: Deployment | None = None) -> Incident:  # fmt: skip
    """Start a new incident, or continue one that was thought to be over since yesterday."""
    # The lock makes two workers that notice the same outage take turns.
    session.scalar(
        select(ServiceEnvironment.id).where(ServiceEnvironment.id == place.id).with_for_update()
    )
    if found := current(session, place.id):
        return found
    now = datetime.now(UTC)
    earlier = session.scalar(
        select(Incident)
        .where(Incident.service_environment_id == place.id, Incident.state == "resolved",
               Incident.resolved_at > now - REOPEN)
        .order_by(Incident.id.desc()).limit(1).with_for_update()
    )  # fmt: skip
    if earlier and source == "alert":
        reopen(session, earlier, "It started again")
        return earlier
    started = min(started, now)
    deployment = deployment or _responsible(session, place.id, started)
    incident = Incident(
        id=uuid.uuid7(), service_environment_id=place.id, title=title[:200], severity=level,
        state="detected", source=source, started_at=started, detected_at=now, alerts=[],
        deployment_id=deployment.id if deployment else None,
    )  # fmt: skip
    session.add(incident)
    session.flush()
    session.refresh(incident)
    _changes(session, incident)
    who = actor if isinstance(actor, str) else actor.email
    note(session, incident, "state", f"Detected: {title}", at=now, actor=who)
    record(session, actor, "incident.opened", "incident", incident.id,
           after={"place": place.namespace, "severity": level, "title": title[:200]})  # fmt: skip
    service, _, environment = place.namespace.rpartition("-")
    notifications.incident(session, incident, service, environment)
    return incident


def reopen(session: Session, incident: Incident, why: str, actor="system") -> None:
    incident.state = "investigating"
    incident.resolved_at = incident.recovered_at = incident.quiet_since = None
    note(session, incident, "state", f"Reopened: {why}",
         actor=actor if isinstance(actor, str) else actor.email)  # fmt: skip
    record(session, actor, "incident.reopened", "incident", incident.id, after={"reason": why})


def worsen(session: Session, incident: Incident, level: int, why: str) -> None:
    """The severity only rises by itself. Lowering it is a person's judgement."""
    if level < incident.severity:
        note(session, incident, "state", f"Severity {incident.severity} became {level}: {why}")
        incident.severity = level


# --- Releases ---


def after_release(session: Session, deployment: Deployment, place: ServiceEnvironment,
                  service: Service, environment: Environment) -> None:  # fmt: skip
    """Called with every new state of a release, in the same transaction."""
    state, reason = deployment.state, deployment.reason or "No reason was recorded"
    production = environment.requires_approval
    version = str(deployment.release["values"].get("version", ""))[:7]
    if state == "rollback_failed":
        title = f"{service.slug} could not return to its last good version"
        incident = open_incident(session, place, title=title, level=1, source="release",
                                 started=deployment.created_at, deployment=deployment)  # fmt: skip
        worsen(session, incident, 1, "the rollback failed and automation stopped here")
        note(session, incident, "deployment", place.halted_reason or reason,
             deployment_id=deployment.id)  # fmt: skip
    elif state in ("rolling_back", "failed") and production:
        # Going back is the safety net doing its job, so this is less than an outage.
        incident = open_incident(
            session, place, title=f"Release {version} of {service.slug} failed",
            level=severity(service.tier, True, 1), source="release",
            started=deployment.created_at, deployment=deployment,
        )  # fmt: skip
        note(session, incident, "deployment", f"The release was stopped: {reason}",
             deployment_id=deployment.id)  # fmt: skip
    elif state in ("rolled_back", "succeeded"):
        incident = current(session, place.id)
        if not incident:
            return
        what = "The last good version is running again" if state == "rolled_back" else (
            f"Release {version} succeeded")  # fmt: skip
        note(session, incident, "deployment", what, deployment_id=deployment.id)
        if not incident.alerts:
            incident.recovered_at = incident.recovered_at or datetime.now(UTC)


# --- Alerts ---


def after_alerts(session: Session, found: dict[str, list[dict]]) -> None:
    """Bring incidents in line with what fires now. `found` holds alerts by namespace."""
    now = datetime.now(UTC)
    rows = session.execute(
        select(ServiceEnvironment, Service, Environment)
        .join(Service, Service.id == ServiceEnvironment.service_id)
        .join(Environment, Environment.id == ServiceEnvironment.environment_id)
        .where(ServiceEnvironment.namespace.in_(found))
        .order_by(ServiceEnvironment.id)
    )
    seen = set()
    for place, service, environment in rows:
        alerts = sorted(found[place.namespace], key=lambda a: IMPACT.get(a["burn"], 2))
        still = {a["name"] for a in alerts}
        urgent = [a for a in alerts if a["burn"] != "slow"]
        incident = current(session, place.id)
        # The slow alert goes on for hours after an outage. It must not hide the recovery, so it
        # only counts by itself: for something new, or for an incident that is nothing else.
        others = incident and [n for n in incident.alerts if not n.startswith("slow")]
        if urgent or (incident and (others or not incident.alerts)):
            alerts = urgent
        if not alerts:
            continue
        worst = alerts[0]
        if not incident:
            if not urgent and _just_resolved(session, place.id, now):
                continue  # three days of history stay bad for a while after a repair
            incident = open_incident(
                session, place, title=f"{service.slug}: {worst['summary']}", source="alert",
                level=severity(service.tier, environment.requires_approval,
                               IMPACT.get(worst["burn"], 2)),
                started=min(a["since"] for a in alerts),
            )  # fmt: skip
        seen.add(incident.id)
        incident.quiet_since = incident.recovered_at = None
        names = sorted({a["name"] for a in alerts})
        for alert in alerts:
            if alert["name"] not in incident.alerts:
                note(session, incident, "alert", alert["summary"], at=max(
                    alert["since"], incident.started_at))  # fmt: skip
                worsen(session, incident, severity(
                    service.tier, environment.requires_approval, IMPACT.get(alert["burn"], 2)),
                    alert["summary"])  # fmt: skip
        for name in set(incident.alerts) - still:
            note(session, incident, "alert", f"No longer firing: {name}")
        if incident.alerts != names:
            incident.alerts = names
    _quiet(session, seen, now)


def _just_resolved(session: Session, place_id: uuid.UUID, now: datetime) -> bool:
    return session.scalar(
        select(Incident.id)
        .where(Incident.service_environment_id == place_id, Incident.state.in_(OVER),
               Incident.resolved_at > now - timedelta(days=3)).limit(1)
    ) is not None  # fmt: skip


def _quiet(session: Session, seen: set[uuid.UUID], now: datetime) -> None:
    """An alert has ended when it stayed away for a while."""
    for incident in session.scalars(
        select(Incident)
        .where(Incident.state.not_in(OVER), Incident.alerts != [], Incident.id.not_in(seen))
        .with_for_update()
    ):
        if not incident.quiet_since:
            incident.quiet_since = now
        elif now - incident.quiet_since >= QUIET:
            incident.recovered_at, incident.alerts = incident.quiet_since, []
            note(session, incident, "alert", "All alerts have ended", at=incident.quiet_since)
            incident.quiet_since = None


# --- People ---


def draft(incident: Incident, place: str, events: list[IncidentEvent]) -> str:
    """A report to start from. What only people know stays marked as open."""

    def when(moment: datetime | None) -> str:
        return f"{moment.astimezone(UTC):%Y-%m-%d %H:%M} UTC" if moment else "not recorded"

    end = incident.recovered_at or incident.resolved_at
    length = f"{(end - incident.started_at).total_seconds() / 60:.0f} minutes" if end else "ongoing"
    lines = [f"- {when(e.at)} {' '.join(e.message.split())}" for e in events]
    return "\n".join([
        f"# Incident {incident.number}: {incident.title}", "",
        f"- Where: {place}", f"- Severity: {incident.severity}",
        f"- Started: {when(incident.started_at)}", f"- Detected: {when(incident.detected_at)}",
        f"- Service worked again: {when(end)}", f"- Duration: {length}", "",
        "## What people noticed", "", "TODO", "", "## Why it happened", "", "TODO", "",
        "## What will prevent it", "", "TODO", "", "## Timeline", "", *lines, "",
    ])  # fmt: skip
