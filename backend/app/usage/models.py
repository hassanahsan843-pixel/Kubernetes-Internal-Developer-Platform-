import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import ForeignKey, Numeric, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, Record


class UsageHour(Base):
    __tablename__ = "usage_hours"
    hour: Mapped[datetime] = mapped_column(primary_key=True)
    measured: Mapped[float]  # share of the hour


class Usage(Base):
    """Core-hours, GiB-hours and GiB of one service in one environment in one hour."""

    __tablename__ = "resource_usage"
    service_environment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("service_environments.id"), primary_key=True
    )
    hour: Mapped[datetime] = mapped_column(ForeignKey("usage_hours.hour"), primary_key=True)
    cpu_used: Mapped[float]
    cpu_requested: Mapped[float]
    memory_used: Mapped[float]
    memory_requested: Mapped[float]
    storage: Mapped[float]
    received: Mapped[float]
    sent: Mapped[float]


class RateCard(Base):
    __tablename__ = "rate_cards"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    valid_from: Mapped[datetime]
    currency: Mapped[str] = mapped_column(String(3))
    cpu_core_hour: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    memory_gib_hour: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    storage_gib_month: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    sent_gib: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))


class Recommendation(Record):
    __tablename__ = "recommendations"
    service_environment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("service_environments.id"))
    rule_id: Mapped[str] = mapped_column(String(30))
    evidence: Mapped[str] = mapped_column(String(500))
    suggestion: Mapped[str] = mapped_column(String(300))
    changes: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(10), default="open")
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None]
    comment: Mapped[str] = mapped_column(String(500), default="")
    config_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("config_versions.id"))
