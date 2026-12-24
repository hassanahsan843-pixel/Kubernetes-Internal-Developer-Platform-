import uuid
from datetime import datetime

from sqlalchemy import BigInteger, ForeignKey, Identity, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, Record

ACTIVE = ("validating", "awaiting_approval", "committing", "syncing", "progressing", "verifying",
          "rolling_back")  # fmt: skip
FINISHED = ("succeeded", "failed", "rolled_back", "rollback_failed", "rejected", "cancelled")


class ServiceEnvironment(Record):
    __tablename__ = "service_environments"
    service_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("services.id"))
    environment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("environments.id"))
    namespace: Mapped[str] = mapped_column(String(63), unique=True)
    known_good_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("deployments.id", use_alter=True)
    )
    # Set when a rollback failed. Nothing is deployed here until a person clears it.
    halted_reason: Mapped[str | None] = mapped_column(String(500))


class ConfigVersion(Base):
    __tablename__ = "config_versions"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    service_environment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("service_environments.id"))
    version: Mapped[int]
    values: Mapped[dict] = mapped_column(JSONB)
    note: Mapped[str] = mapped_column(String(200), default="")
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))


class Deployment(Record):
    __tablename__ = "deployments"
    service_environment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("service_environments.id"))
    artifact_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("artifacts.id"))
    config_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("config_versions.id"))
    strategy: Mapped[str] = mapped_column(String(20))
    # Image, settings and chart together: everything needed to put this release back.
    release: Mapped[dict] = mapped_column(JSONB)
    state: Mapped[str] = mapped_column(String(20), default="validating")
    state_since: Mapped[datetime] = mapped_column(server_default=func.now())
    # Time in this state with the cluster in view. An outage uses up no deadline.
    waited_seconds: Mapped[float] = mapped_column(default=0)
    observed_at: Mapped[datetime | None]
    observation: Mapped[str | None] = mapped_column(String(500))
    reason: Mapped[str | None] = mapped_column(String(500))
    proven_bad: Mapped[bool] = mapped_column(default=False)
    gates: Mapped[list[dict]] = mapped_column(JSONB, default=list)
    requested_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    note: Mapped[str] = mapped_column(String(500), default="")
    override_reason: Mapped[str | None] = mapped_column(String(500))
    # A test or a demonstration. It does not count as delivered work.
    test: Mapped[bool] = mapped_column(default=False)
    rollback_of_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("deployments.id"))
    commit_sha: Mapped[str | None] = mapped_column(String(40))
    rollback_commit_sha: Mapped[str | None] = mapped_column(String(40))
    finished_at: Mapped[datetime | None]


class DeploymentEvent(Base):
    __tablename__ = "deployment_events"
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    deployment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("deployments.id"))
    at: Mapped[datetime] = mapped_column(server_default=func.now())
    state: Mapped[str] = mapped_column(String(20))
    message: Mapped[str] = mapped_column(String(500))


class Approval(Record):
    __tablename__ = "approvals"
    deployment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("deployments.id"), unique=True)
    requested_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    decision: Mapped[str | None] = mapped_column(String(20))
    comment: Mapped[str] = mapped_column(String(500), default="")
    decided_at: Mapped[datetime | None]


class DriftEvent(Base):
    __tablename__ = "drift_events"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    service_environment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("service_environments.id"))
    source: Mapped[str] = mapped_column(String(253), unique=True)
    detected_at: Mapped[datetime]
    message: Mapped[str] = mapped_column(String(500))
