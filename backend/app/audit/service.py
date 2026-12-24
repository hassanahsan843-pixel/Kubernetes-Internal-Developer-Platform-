"""Append-only audit log. Each entry's hash covers the previous one."""

import hashlib
import json
import logging
import uuid
from datetime import UTC, datetime

from sqlalchemy import BigInteger, Identity, String, event, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core.context import correlation_id
from app.core.db import Base

log = logging.getLogger("audit")
GENESIS = "0" * 64
_LOCK = 7_301_001  # advisory lock that keeps the chain in order


class AuditLog(Base):
    __tablename__ = "audit_logs"
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    created_at: Mapped[datetime]
    actor_id: Mapped[uuid.UUID | None]
    actor: Mapped[str] = mapped_column(String(320))
    action: Mapped[str] = mapped_column(String(80))
    target_type: Mapped[str] = mapped_column(String(40))
    target_id: Mapped[str] = mapped_column(String(80))
    before: Mapped[dict | None] = mapped_column(JSONB)
    after: Mapped[dict | None] = mapped_column(JSONB)
    correlation_id: Mapped[str] = mapped_column(String(64))
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64), unique=True)


def _digest(entry: AuditLog) -> str:
    content = [
        entry.prev_hash, entry.created_at.astimezone(UTC).isoformat(timespec="microseconds"),
        str(entry.actor_id), entry.actor, entry.action, entry.target_type, entry.target_id,
        entry.before, entry.after, entry.correlation_id,
    ]  # fmt: skip
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def record(session: Session, actor, action: str, target_type: str, target_id, *, before=None,
           after=None) -> None:  # fmt: skip
    """Add an entry in the caller's transaction, so it exists only if the change does."""
    session.execute(select(func.pg_advisory_xact_lock(_LOCK)))
    last = session.scalar(select(AuditLog.hash).order_by(AuditLog.seq.desc()).limit(1))
    entry = AuditLog(
        created_at=datetime.now(UTC),
        actor_id=getattr(actor, "id", None),
        actor=getattr(actor, "email", None) or str(actor),
        action=action,
        target_type=target_type,
        target_id=str(target_id),
        before=before,
        after=after,
        correlation_id=correlation_id.get(),
        prev_hash=last or GENESIS,
    )
    entry.hash = _digest(entry)
    session.add(entry)
    session.flush()
    # A copy outside the database, written only if the change was really saved. With its hash,
    # an entry that somebody later removes or edits here can still be found there.
    fields = {"seq": entry.seq, "actor": entry.actor, "action": action, "target": target_type,
              "target_id": entry.target_id, "hash": entry.hash}  # fmt: skip
    event.listen(session, "after_commit", lambda _: log.info("audit", extra={"fields": fields}),
                 once=True)  # fmt: skip


def verify(session: Session) -> dict:
    """Recompute the chain. `head` and `entries` let an outside copy detect a cut-off tail."""
    previous, count = GENESIS, 0
    for entry in session.scalars(
        select(AuditLog).order_by(AuditLog.seq).execution_options(yield_per=500)
    ):
        if entry.prev_hash != previous or entry.hash != _digest(entry):
            return {"valid": False, "broken_at": entry.seq, "entries": count, "head": previous}
        previous, count = entry.hash, count + 1
    return {"valid": True, "broken_at": None, "entries": count, "head": previous}
