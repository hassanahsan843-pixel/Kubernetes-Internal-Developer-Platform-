from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Record


class Environment(Record):
    __tablename__ = "environments"
    slug: Mapped[str] = mapped_column(String(20), unique=True)
    name: Mapped[str] = mapped_column(String(40))
    description: Mapped[str] = mapped_column(String(200))
    rank: Mapped[int] = mapped_column(unique=True)
    requires_approval: Mapped[bool]
