"""Receives GitHub's notifications.

A notification is only a hint to look at GitHub now. Nothing in it is stored or
believed, so even a replayed one can do no more than cause an extra look.
"""

import hashlib
import hmac
import json
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from prometheus_client import Counter
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.applications.models import Service
from app.core.config import get_settings
from app.core.db import DbSession
from app.core.errors import Problem
from app.pipelines.models import WebhookDelivery
from app.workers.jobs import enqueue_once, sync_pipelines

router = APIRouter(prefix="/webhooks", tags=["webhooks"])
LARGEST = 1024 * 1024
DELIVERIES = Counter("idp_webhook_deliveries", "Notifications from GitHub", ["result"])


async def signed_body(request: Request) -> bytes:
    body = b""
    async for part in request.stream():
        body += part
        if len(body) > LARGEST:
            raise Problem(413, "too_large", "The notification is too large.")
    secret = get_settings().github_webhook_secret.get_secret_value()
    given = request.headers.get("x-hub-signature-256", "")
    right = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    if not secret or not hmac.compare_digest(given.encode(), right.encode()):
        DELIVERIES.labels("refused").inc()
        raise Problem(401, "bad_signature", "The signature is missing or wrong.")
    return body


@router.post("/github", status_code=202)
def github_webhook(
    request: Request, session: DbSession, body: Annotated[bytes, Depends(signed_body)]
) -> dict[str, str]:
    delivery = request.headers.get("x-github-delivery", "")
    event = request.headers.get("x-github-event", "")
    if not 1 <= len(delivery) <= 100 or not 1 <= len(event) <= 60:
        raise Problem(400, "bad_delivery", "The delivery headers are missing.")
    new = session.scalar(
        insert(WebhookDelivery).values(delivery_id=delivery, event=event)
        .on_conflict_do_nothing().returning(WebhookDelivery.delivery_id)
    )  # fmt: skip
    if new and event in ("workflow_run", "workflow_job"):
        try:
            owner, name = json.loads(body)["repository"]["full_name"].split("/")
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise Problem(400, "bad_payload", "The notification names no repository.") from error
        if owner.lower() == get_settings().github_owner.lower():
            service = session.scalar(select(Service.id).where(Service.slug == name))
            if service:
                enqueue_once(session, sync_pipelines, f"sync:{service}", service_id=str(service))
    session.commit()
    DELIVERIES.labels("accepted" if new else "duplicate").inc()
    return {"status": "accepted" if new else "duplicate"}
