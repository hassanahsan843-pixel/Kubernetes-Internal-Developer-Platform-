import uuid

from sqlalchemy import ForeignKey, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Record


class Upgrade(Record):
    __tablename__ = "upgrades"
    service_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("services.id"))
    to_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("template_versions.id"))
    requested_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(String(20), default="running")
    error: Mapped[str | None] = mapped_column(String(500))
    pull_request_url: Mapped[str | None] = mapped_column(String(300))
    conflicts: Mapped[list[str]] = mapped_column(JSONB, default=list)
