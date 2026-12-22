from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import select

from app.audit.service import AuditLog, verify
from app.auth.access import Principal, Require
from app.core.db import DbSession
from app.core.pages import Limit
from app.core.permissions import Permission

router = APIRouter(prefix="/audit-logs", tags=["audit"])
Reader = Annotated[Principal, Depends(Require(Permission.AUDIT_READ))]


class Entry(BaseModel):
    seq: int
    created_at: datetime
    actor: str
    action: str
    target_type: str
    target_id: str
    before: dict | None
    after: dict | None
    correlation_id: str


class Entries(BaseModel):
    items: list[Entry]
    next_cursor: int | None


class ChainStatus(BaseModel):
    valid: bool
    broken_at: int | None
    entries: int
    head: str


@router.get("")
def list_entries(
    session: DbSession, _: Reader, limit: Limit = 50,
    cursor: Annotated[int | None, Query(ge=1)] = None,
    action: Annotated[str | None, Query(max_length=80)] = None,
) -> Entries:  # fmt: skip
    query = select(AuditLog).order_by(AuditLog.seq.desc()).limit(limit + 1)
    if cursor:
        query = query.where(AuditLog.seq < cursor)
    if action:
        query = query.where(AuditLog.action == action)
    rows = list(session.scalars(query))
    items = [Entry.model_validate(row, from_attributes=True) for row in rows[:limit]]
    return Entries(items=items, next_cursor=items[-1].seq if len(rows) > limit else None)


@router.get("/verification")
def verification(session: DbSession, _: Reader) -> ChainStatus:
    return ChainStatus(**verify(session))
