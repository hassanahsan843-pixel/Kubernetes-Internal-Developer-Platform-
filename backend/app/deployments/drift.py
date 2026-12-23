"""Records when someone changed the cluster by hand.

Argo CD puts the service back within seconds, usually before the next look. It also
leaves an event, and that is what this reads, so quick repairs are not missed.
"""

import logging
import uuid
from datetime import datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.audit.service import record
from app.core.db import get_engine
from app.deployments.models import Deployment, DriftEvent, ServiceEnvironment
from app.environments.cluster import Cluster, Unreachable

log = logging.getLogger(__name__)
CHANGED = "Updated sync status: Synced -> OutOfSync"
MARGIN = timedelta(seconds=60)


def scan(cluster=Cluster) -> int:
    try:
        with cluster() as api:
            selector = "involvedObject.kind=Application,reason=ResourceUpdated"
            found = api.get("/api/v1/namespaces/argocd/events", fieldSelector=selector)
    except Unreachable as error:
        log.warning("drift was not checked: %s", error)
        return 0
    events = [e for e in (found or {}).get("items", []) if CHANGED in (e.get("message") or "")]
    if not events:
        return 0
    count = 0
    with Session(get_engine()) as session, session.begin():
        places = {p.namespace: p for p in session.scalars(select(ServiceEnvironment))}
        for item in events:
            place = places.get(item["involvedObject"]["name"].removeprefix("environment-"))
            stamp = item.get("lastTimestamp") or item.get("eventTime")
            if not place or not stamp:
                continue
            at = datetime.fromisoformat(stamp)
            released = session.scalar(
                select(Deployment.id).where(
                    Deployment.service_environment_id == place.id, Deployment.created_at <= at,
                    or_(Deployment.finished_at.is_(None), Deployment.finished_at >= at - MARGIN),
                ).limit(1)
            )  # fmt: skip
            if released:  # the platform's own change
                continue
            message = "The cluster was changed outside Git. Argo CD puts it back."
            row = {"id": uuid.uuid7(), "service_environment_id": place.id, "detected_at": at,
                   "source": item["metadata"]["uid"], "message": message}  # fmt: skip
            new = session.scalar(
                insert(DriftEvent).values(row).on_conflict_do_nothing().returning(DriftEvent.id)
            )
            if new:
                count += 1
                record(session, "system", "drift.detected", "environment", place.namespace,
                       after={"at": at.isoformat()})  # fmt: skip
    return count
