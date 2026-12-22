"""Turns a session cookie into a principal and checks permissions."""

import secrets
import uuid
from dataclasses import dataclass
from typing import Annotated

from fastapi import Cookie, Request
from sqlalchemy import select

from app.auth.models import LoginSession
from app.auth.service import find_session
from app.core.db import DbSession
from app.core.errors import Problem
from app.core.permissions import Permission, Role, Scope, scope_for
from app.teams.models import TeamMember
from app.users.models import User, UserRole

SESSION_COOKIE = "idp_session"


@dataclass(frozen=True)
class Principal:
    user: User
    login: LoginSession
    roles: set[Role]
    team_ids: set[uuid.UUID]

    def can(self, permission: Permission, team_id: uuid.UUID) -> bool:
        scope = scope_for(self.roles, permission)
        return scope is Scope.ANY or (scope is Scope.TEAM and team_id in self.team_ids)

    def visible_teams(self, permission: Permission) -> set[uuid.UUID] | None:
        """Teams to filter a query by, or None for no limit."""
        return None if scope_for(self.roles, permission) is Scope.ANY else self.team_ids


class Require:
    """Route dependency. Every route needs one unless it is listed as public."""

    def __init__(self, permission: Permission):
        self.permission = permission

    def __call__(
        self, request: Request, session: DbSession,
        idp_session: Annotated[str | None, Cookie()] = None,
    ) -> Principal:  # fmt: skip
        found = find_session(session, idp_session) if idp_session else None
        if not found:
            raise Problem(401, "not_signed_in", "Sign in to continue.")
        login, user = found
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            given = request.headers.get("x-csrf-token", "")
            if not secrets.compare_digest(given.encode(), login.csrf_token.encode()):
                raise Problem(403, "csrf_failed", "The request is missing a valid CSRF token.")
        roles = session.scalars(select(UserRole.role).where(UserRole.user_id == user.id))
        teams = session.scalars(select(TeamMember.team_id).where(TeamMember.user_id == user.id))
        principal = Principal(user, login, {Role(role) for role in roles}, set(teams))
        if scope_for(principal.roles, self.permission) is None:
            raise Problem(403, "forbidden", "Your role does not allow this.")
        return principal
