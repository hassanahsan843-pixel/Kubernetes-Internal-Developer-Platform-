import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import delete, func, select

from app.audit.service import record
from app.auth.access import Principal, Require
from app.auth.service import end_all_sessions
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


class ActiveIn(BaseModel):
    active: bool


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


def _locked(session, user_id: uuid.UUID) -> User:
    # One change of access at a time, so two administrators cannot remove each other at once.
    session.execute(select(func.pg_advisory_xact_lock(7_301_002)))
    user = session.get(User, user_id, populate_existing=True)
    if not user:
        raise not_found("user")
    return user


def _keep_one_administrator(session, user: User) -> None:
    if not user.active or Role.ADMIN not in _roles(session, user.id):
        return
    admins = select(func.count()).select_from(UserRole).join(User, User.id == UserRole.user_id)
    if session.scalar(admins.where(UserRole.role == Role.ADMIN, User.active)) <= 1:
        raise Problem(409, "last_administrator", "The last administrator cannot be removed.")


@router.put("/{user_id}/active")
def set_active(user_id: uuid.UUID, body: ActiveIn, session: DbSession, actor: Manager) -> UserOut:
    """A disabled person keeps their roles and history, but is signed out and stays out."""
    user = _locked(session, user_id)
    if user.active != body.active:
        if not body.active:
            _keep_one_administrator(session, user)
            end_all_sessions(session, user, actor.user)
        user.active = body.active
        action = "user.enabled" if body.active else "user.disabled"
        record(session, actor.user, action, "user", user_id)
        session.flush()
    return _out(session, user)


@router.delete("/{user_id}/sessions")
def end_sessions(user_id: uuid.UUID, session: DbSession, actor: Manager) -> UserOut:
    user = _locked(session, user_id)
    end_all_sessions(session, user, actor.user)
    return _out(session, user)


@router.put("/{user_id}/roles")
def set_roles(user_id: uuid.UUID, body: RolesIn, session: DbSession, actor: Manager) -> UserOut:
    user = _locked(session, user_id)
    before = _roles(session, user_id)
    if Role.ADMIN not in body.roles:
        _keep_one_administrator(session, user)
    session.execute(delete(UserRole).where(UserRole.user_id == user_id))
    session.add_all(UserRole(user_id=user_id, role=role) for role in sorted(body.roles))
    session.flush()
    after = _roles(session, user_id)
    if before != after:
        record(session, actor.user, "user.roles_changed", "user", user_id,
               before={"roles": before}, after={"roles": after})  # fmt: skip
    return _out(session, user)
