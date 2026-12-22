import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import delete, func, select

from app.audit.service import record
from app.auth.access import Principal, Require
from app.core.db import DbSession
from app.core.errors import Problem, not_found
from app.core.pages import Cursor, Limit, Page, page
from app.core.permissions import Permission, Role
from app.users.models import User, UserRole

router = APIRouter(prefix="/users", tags=["users"])
Manager = Annotated[Principal, Depends(Require(Permission.ACCESS_MANAGE))]


class UserOut(BaseModel):
    id: str
    email: str
    name: str
    active: bool
    roles: list[Role]


class RolesIn(BaseModel):
    roles: set[Role]


def _roles(session, user_id) -> list[Role]:
    found = session.scalars(select(UserRole.role).where(UserRole.user_id == user_id))
    return sorted(Role(role) for role in found)


def _out(session, user: User) -> UserOut:
    return UserOut(
        id=str(user.id), email=user.email, name=user.name, active=user.active,
        roles=_roles(session, user.id),
    )  # fmt: skip


@router.get("")
def list_users(
    session: DbSession, _: Manager, limit: Limit = 50, cursor: Cursor = None
) -> Page[UserOut]:
    query = select(User).order_by(User.id.desc()).limit(limit + 1)
    if cursor:
        query = query.where(User.id < cursor)
    return page(list(session.scalars(query)), limit, lambda user: _out(session, user))


@router.put("/{user_id}/roles")
def set_roles(user_id: uuid.UUID, body: RolesIn, session: DbSession, actor: Manager) -> UserOut:
    # One role change at a time, so two administrators cannot remove each other at once.
    session.execute(select(func.pg_advisory_xact_lock(7_301_002)))
    user = session.get(User, user_id)
    if not user:
        raise not_found("user")
    before = _roles(session, user_id)
    if Role.ADMIN in before and Role.ADMIN not in body.roles:
        admins = select(func.count()).select_from(UserRole).join(User, User.id == UserRole.user_id)
        if session.scalar(admins.where(UserRole.role == Role.ADMIN, User.active)) <= 1:
            raise Problem(409, "last_administrator", "The last administrator cannot be removed.")
    session.execute(delete(UserRole).where(UserRole.user_id == user_id))
    session.add_all(UserRole(user_id=user_id, role=role) for role in sorted(body.roles))
    session.flush()
    after = _roles(session, user_id)
    if before != after:
        record(session, actor.user, "user.roles_changed", "user", user_id,
               before={"roles": before}, after={"roles": after})  # fmt: skip
    return _out(session, user)
