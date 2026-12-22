from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, Query, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from app.auth import oidc, service
from app.auth.access import SESSION_COOKIE, Principal, Require
from app.core.config import get_settings
from app.core.db import DbSession
from app.core.errors import Problem
from app.core.permissions import Permission

LOGIN_COOKIE = "idp_login"
router = APIRouter(tags=["auth"])


class Me(BaseModel):
    id: str
    email: str
    name: str
    roles: list[str]
    team_ids: list[str]
    csrf_token: str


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
    if not code or not idp_login:
        raise Problem(400, "login_failed", "Sign-in failed or expired. Please try again.")
    user = service.sign_in(session, oidc.finish(code, state, idp_login))
    token = service.start_session(session, user)
    response = RedirectResponse(get_settings().portal_url, 303)
    _set_cookie(response, SESSION_COOKIE, token, get_settings().session_hours * 3600)
    response.delete_cookie(LOGIN_COOKIE, path="/api")
    return response


@router.post("/auth/logout", status_code=204)
def logout(
    session: DbSession,
    response: Response,
    principal: Annotated[Principal, Depends(Require(Permission.PROFILE_READ))],
) -> None:
    service.end_session(session, principal.login, principal.user)
    response.delete_cookie(SESSION_COOKIE, path="/api")


@router.get("/me")
def me(principal: Annotated[Principal, Depends(Require(Permission.PROFILE_READ))]) -> Me:
    return Me(
        id=str(principal.user.id),
        email=principal.user.email,
        name=principal.user.name,
        roles=sorted(principal.roles),
        team_ids=sorted(map(str, principal.team_ids)),
        csrf_token=principal.login.csrf_token,
    )
