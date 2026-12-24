import uuid
from datetime import datetime

from sqlalchemy import ForeignKey, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, Record


class Scan(Base):
    """One look at the contents of an image with the newest list of vulnerabilities."""

    __tablename__ = "scans"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    artifact_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("artifacts.id"))
    known_until: Mapped[datetime]
    counts: Mapped[dict] = mapped_column(JSONB)


class Finding(Base):
    __tablename__ = "findings"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    artifact_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("artifacts.id"))
    vulnerability: Mapped[str] = mapped_column(String(60))
    package: Mapped[str] = mapped_column(String(300))
    installed: Mapped[str] = mapped_column(String(200))
    fixed: Mapped[str] = mapped_column(String(300), default="")
    severity: Mapped[str] = mapped_column(String(10))
    title: Mapped[str] = mapped_column(String(300), default="")
    url: Mapped[str] = mapped_column(String(300), default="")
    first_seen_at: Mapped[datetime]
    last_seen_at: Mapped[datetime]
    gone_at: Mapped[datetime | None]


class PolicyException(Record):
    """Permission to break one policy, for one service in one environment, for a while."""

    __tablename__ = "policy_exceptions"
    service_environment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("service_environments.id"))
    policy: Mapped[str] = mapped_column(String(60))
    reason: Mapped[str] = mapped_column(String(500))
    requested_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    expires_at: Mapped[datetime]
    decision: Mapped[str | None] = mapped_column(String(20))
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None]
    comment: Mapped[str] = mapped_column(String(500), default="")
    ended_at: Mapped[datetime | None]
    published_at: Mapped[datetime | None]
