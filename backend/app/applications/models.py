import uuid

from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Record


class Application(Record):
    __tablename__ = "applications"
    slug: Mapped[str] = mapped_column(String(40), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(String(1000), default="")
    owner_team_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("teams.id"), index=True)
    status: Mapped[str] = mapped_column(String(20), default="registering")
    version: Mapped[int] = mapped_column()
    __mapper_args__ = {"version_id_col": version}


class Service(Record):
    __tablename__ = "services"
    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id"), index=True)
    slug: Mapped[str] = mapped_column(String(40), unique=True)
    runtime: Mapped[str] = mapped_column(String(20))
    tier: Mapped[int]
    repository_url: Mapped[str | None] = mapped_column(String(300))
    # The version on the main branch now, not the one it was created from.
    template_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("template_versions.id"), index=True
    )
