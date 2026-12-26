"""Tells a chat room what a person should know: releases that ended or wait, and new incidents.

It carries names, a reason and a link, never settings, log lines or secrets. A room that cannot be
reached delays nothing.
"""

import httpx
from sqlalchemy.orm import Session

from app.core.config import get_settings

# A success is news only in production. Trouble always is.
SAID = {
    "awaiting_approval": "waits for an approval", "failed": "failed",
    "rolled_back": "went back to the version before", "rollback_failed": "could not go back",
}  # fmt: skip


def release(session: Session, deployment, service, environment, message: str) -> None:
    said = SAID.get(deployment.state)
    if deployment.state == "succeeded" and environment.requires_approval:
        said = "is released"
    if said and not deployment.test:
        why = deployment.reason or message
        _tell(session, f"{service.slug} in {environment.slug} {said}: {why}",
              f"/deployments/{deployment.id}")  # fmt: skip


def incident(session: Session, item, service, environment) -> None:
    _tell(session, f"Incident {item.number}, severity {item.severity}: {item.title} "
          f"({service} in {environment})", f"/incidents/{item.id}")  # fmt: skip


def _tell(session: Session, text: str, path: str) -> None:
    """Part of the caller's transaction: nothing is announced that was not saved."""
    settings = get_settings()
    if not settings.notify_url.get_secret_value():
        return
    from app.workers.jobs import enqueue, notify  # noqa: PLC0415, they import this module

    enqueue(session, notify, text=f"{text[:600]}\n{settings.public_url}{path}")


def send(text: str, transport: httpx.BaseTransport | None = None) -> None:
    url = get_settings().notify_url.get_secret_value()
    if url:
        with httpx.Client(timeout=10, transport=transport) as http:
            http.post(url, json={"text": text}).raise_for_status()
