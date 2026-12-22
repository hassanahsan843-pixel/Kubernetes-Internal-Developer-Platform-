"""Make retried POST requests safe: the same key returns the first response."""

import hashlib
import json
import uuid
from collections.abc import Callable
from typing import Annotated

from fastapi import Header
from pydantic import BaseModel
from sqlalchemy import ForeignKey, String, UniqueConstraint, select
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core.db import Record
from app.core.errors import Problem

IdempotencyKey = Annotated[
    str, Header(alias="Idempotency-Key", min_length=8, max_length=100, pattern=r"^[\w-]+$")
]


class StoredResponse(Record):
    __tablename__ = "idempotency_keys"
    __table_args__ = (UniqueConstraint("user_id", "key"),)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    key: Mapped[str] = mapped_column(String(100))
    request_hash: Mapped[str] = mapped_column(String(64))
    response: Mapped[dict | None] = mapped_column(JSONB)


def run_once[M: BaseModel](
    session: Session, user_id: uuid.UUID, key: str, operation: str, request: BaseModel,
    model: type[M], action: Callable[[], M],
) -> M:  # fmt: skip
    content = json.dumps([operation, request.model_dump(mode="json")], sort_keys=True)
    digest = hashlib.sha256(content.encode()).hexdigest()
    row = {"id": uuid.uuid7(), "user_id": user_id, "key": key, "request_hash": digest}
    # A concurrent duplicate waits here until the first request commits or rolls back.
    created = session.execute(
        insert(StoredResponse).values(row).on_conflict_do_nothing().returning(StoredResponse.id)
    ).scalar()
    stored = session.scalars(
        select(StoredResponse).where(StoredResponse.user_id == user_id, StoredResponse.key == key)
    ).one()
    if created:
        result = action()
        stored.response = result.model_dump(mode="json")
        return result
    if stored.request_hash != digest:
        raise Problem(409, "idempotency_key_reused", "This key was used for a different request.")
    return model.model_validate(stored.response)
