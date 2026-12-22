import uuid
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, Record


class PipelineRun(Record):
    """One attempt of one GitHub Actions run."""

    __tablename__ = "pipeline_runs"
    service_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("services.id"))
    github_run_id: Mapped[int] = mapped_column(BigInteger)
    attempt: Mapped[int]
    event: Mapped[str] = mapped_column(String(40))
    branch: Mapped[str] = mapped_column(String(255))
    commit_sha: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(200))
    url: Mapped[str] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(20))
    conclusion: Mapped[str | None] = mapped_column(String(20))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    jobs: Mapped[list[dict]] = mapped_column(JSONB, default=list)


class Artifact(Record):
    """The image built from one commit. Only a verified one may ever be deployed."""

    __tablename__ = "artifacts"
    service_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("services.id"))
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("pipeline_runs.id"))
    commit_sha: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(20), default="pending")
    reason: Mapped[str | None] = mapped_column(String(500))
    image: Mapped[str | None] = mapped_column(String(300))
    digest: Mapped[str | None] = mapped_column(String(71))
    signer: Mapped[str | None] = mapped_column(String(300))
    components: Mapped[int | None]
    vulnerabilities: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    scanned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WebhookDelivery(Base):
    __tablename__ = "webhook_deliveries"
    delivery_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    event: Mapped[str] = mapped_column(String(60))
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
