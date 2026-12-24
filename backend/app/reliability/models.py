import uuid
from datetime import datetime

from sqlalchemy import BigInteger, FetchedValue, ForeignKey, Identity, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, Record

OVER = ("resolved", "closed")


class Slo(Record):
    __tablename__ = "slo_definitions"
    service_environment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("service_environments.id"))
    kind: Mapped[str] = mapped_column(String(20))
    objective: Mapped[float]  # percent of requests that must be good
    threshold_ms: Mapped[int | None]
    window_days: Mapped[int]
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    published_at: Mapped[datetime | None]
    measured_at: Mapped[datetime | None]
    archived_at: Mapped[datetime | None]


class SloMeasurement(Base):
    __tablename__ = "slo_measurements"
    slo_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("slo_definitions.id"), primary_key=True)
    hour: Mapped[datetime] = mapped_column(primary_key=True)
    bad: Mapped[float]
    total: Mapped[float]


class Incident(Record):
    __tablename__ = "incidents"
    number: Mapped[int] = mapped_column(BigInteger, server_default=FetchedValue())
    service_environment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("service_environments.id"))
    title: Mapped[str] = mapped_column(String(200))
    severity: Mapped[int]
    state: Mapped[str] = mapped_column(String(20), default="detected")
    source: Mapped[str] = mapped_column(String(20))
    alerts: Mapped[list[str]] = mapped_column(JSONB, default=list)  # those that fire now
    quiet_since: Mapped[datetime | None]
    deployment_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("deployments.id"))
    started_at: Mapped[datetime]
    detected_at: Mapped[datetime]
    acknowledged_at: Mapped[datetime | None]
    recovered_at: Mapped[datetime | None]  # when the service worked again
    resolved_at: Mapped[datetime | None]  # when a person said so
    closed_at: Mapped[datetime | None]
    lead_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    report: Mapped[str | None] = mapped_column(Text)


class IncidentEvent(Base):
    __tablename__ = "incident_events"
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id"))
    recorded_at: Mapped[datetime] = mapped_column(server_default=func.now())
    at: Mapped[datetime]  # when it happened, which can be before the incident was noticed
    kind: Mapped[str] = mapped_column(String(20))
    message: Mapped[str] = mapped_column(String(2000))
    actor: Mapped[str] = mapped_column(String(320))
    deployment_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("deployments.id"))
