import uuid

from sqlalchemy import ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Record


class Template(Record):
    __tablename__ = "templates"
    slug: Mapped[str] = mapped_column(String(40), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(String(500))
    runtime: Mapped[str] = mapped_column(String(20))


class TemplateVersion(Record):
    __tablename__ = "template_versions"
    __table_args__ = (UniqueConstraint("template_id", "version"),)
    template_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("templates.id"))
    version: Mapped[str] = mapped_column(String(20))
    commit_sha: Mapped[str] = mapped_column(String(40))


def version_order(version: TemplateVersion) -> tuple[int, ...]:
    return tuple(map(int, version.version.split(".")))
