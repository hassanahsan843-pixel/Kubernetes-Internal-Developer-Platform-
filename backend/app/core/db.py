import uuid
from collections.abc import Iterator
from datetime import datetime
from functools import lru_cache
from typing import Annotated

from fastapi import Depends
from sqlalchemy import DateTime, Engine, create_engine, func
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from app.core.config import get_settings


class Base(DeclarativeBase):
    type_annotation_map = {datetime: DateTime(timezone=True)}


class Record(Base):
    """Columns every ordinary table has."""

    __abstract__ = True
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


SPARE = 3  # connections for health checks, which do not wait in line


@lru_cache
def get_engine() -> Engine:
    return create_engine(
        get_settings().sqlalchemy_url,
        pool_pre_ping=True,
        pool_size=get_settings().database_connections,
        max_overflow=SPARE,
        pool_timeout=5,
        connect_args={
            "connect_timeout": 5,
            "application_name": "idp",
            "options": "-c statement_timeout=15000",
        },
    )


def get_session() -> Iterator[Session]:
    """One transaction per request: commit on success, roll back on any error."""
    with Session(get_engine(), expire_on_commit=False) as session, session.begin():
        yield session


# scope="function" commits before the response is sent, so a client is never
# told that something succeeded when its commit then fails.
DbSession = Annotated[Session, Depends(get_session, scope="function")]
