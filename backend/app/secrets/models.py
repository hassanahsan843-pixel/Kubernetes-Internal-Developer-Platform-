import uuid
from datetime import datetime

from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Record


class SecretReference(Record):
    """The name and version of a secret. Nothing here, or anywhere else, holds its value."""

    __tablename__ = "secret_references"
    service_environment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("service_environments.id"))
    name: Mapped[str] = mapped_column(String(64))
    version: Mapped[int]
    changed_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    changed_at: Mapped[datetime]
    removed_at: Mapped[datetime | None]
