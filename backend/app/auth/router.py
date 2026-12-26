from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, Query, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from app.auth import oidc, service
from app.auth.access import SESSION_COOKIE, Principal, Require
from app.core.config import get_settings
from app.core.db import DbSession
from app.core.errors import Problem
from app.core.permissions import Permission, Scope, scope_for

LOGIN_COOKIE = "idp_login"
router = APIRouter(tags=["auth"])


class Me(BaseModel):
    id: str
    email: str
    name: str
    roles: list[str]
    team_ids: list[str]
    csrf_token: str
    permissions: dict[Permission, Scope]


class SignedOut(BaseModel):
    provider_logout_url: str


def _set_cookie(response: Response, name: str, value: str, seconds: int) -> None:
    response.set_cookie(
        name, value, max_age=seconds, path="/api", httponly=True, samesite="lax",
        secure=get_settings().cookie_secure,
    )  # fmt: skip


@router.get("/auth/login")
def login() -> RedirectResponse:
    url, cookie = oidc.begin()
    response = RedirectResponse(url, 303)
    _set_cookie(response, LOGIN_COOKIE, cookie, oidc.LOGIN_SECONDS)
    return response


@router.get("/auth/callback")
def callback(
    session: DbSession,
    state: Annotated[str, Query(max_length=200)],
    code: Annotated[str | None, Query(max_length=2000)] = None,
    idp_login: Annotated[str | None, Cookie()] = None,
) -> RedirectResponse:
    portal = get_settings().public_url
    try:
        if not code or not idp_login:
            raise Problem(400, "login_failed", "Sign-in failed or expired. Please try again.")
        claims = oidc.finish(code, state, idp_login)
        with session.begin_nested():
            token = service.start_session(session, service.sign_in(session, claims))
    except Problem as problem:
        # This is a page load, so send the person back to the portal, not to raw JSON.
        response = RedirectResponse(f"{portal}/login?error={problem.code}", 303)
        response.delete_cookie(LOGIN_COOKIE, path="/api")
        return response
    response = RedirectResponse(f"{portal}/", 303)
    _set_cookie(response, SESSION_COOKIE, token, get_settings().session_hours * 3600)
    response.delete_cookie(LOGIN_COOKIE, path="/api")
    return response


@router.post("/auth/logout")
def logout(
    session: DbSession,
    response: Response,
    principal: Annotated[Principal, Depends(Require(Permission.PROFILE_READ))],
) -> SignedOut:
    service.end_session(session, principal.login, principal.user)
    response.delete_cookie(SESSION_COOKIE, path="/api")
    return SignedOut(provider_logout_url=oidc.end_session_url())


@router.post("/auth/logout-everywhere")
def logout_everywhere(
    session: DbSession,
    response: Response,
    principal: Annotated[Principal, Depends(Require(Permission.PROFILE_READ))],
) -> SignedOut:
    """For a lost computer: ends every session of this person, this one too."""
    service.end_all_sessions(session, principal.user, principal.user)
    response.delete_cookie(SESSION_COOKIE, path="/api")
    return SignedOut(provider_logout_url=oidc.end_session_url())


@router.get("/me")
def me(principal: Annotated[Principal, Depends(Require(Permission.PROFILE_READ))]) -> Me:
    return Me(
        id=str(principal.user.id),
        email=principal.user.email,
        name=principal.user.name,
        roles=sorted(principal.roles),
        team_ids=sorted(map(str, principal.team_ids)),
        csrf_token=principal.login.csrf_token,
        permissions={p: s for p in Permission if (s := scope_for(principal.roles, p))},
    )
