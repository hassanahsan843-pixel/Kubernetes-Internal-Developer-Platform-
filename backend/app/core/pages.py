import uuid
from typing import Annotated

from fastapi import Query
from pydantic import BaseModel

Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[uuid.UUID | None, Query()]


class Page[T](BaseModel):
    items: list[T]
    next_cursor: str | None = None


def page[T](rows: list, limit: int, convert) -> Page[T]:
    """`rows` holds up to limit + 1 records, newest first. IDs are time-ordered."""
    more = len(rows) > limit
    rows = rows[:limit]
    return Page(items=[convert(r) for r in rows], next_cursor=str(rows[-1].id) if more else None)
