"""OpenID Connect authorization code flow with PKCE."""

import base64
import hashlib
import json
import secrets
import time
from urllib.parse import urlencode

import httpx
from cryptography.fernet import Fernet, InvalidToken
from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import KeySet

from app.core.config import get_settings
from app.core.errors import Problem

LOGIN_SECONDS = 600


def _callback_url() -> str:
    return f"{get_settings().public_url}/api/v1/auth/callback"


def _fernet() -> Fernet:
    return Fernet(get_settings().cookie_key.get_secret_value())


def begin() -> tuple[str, str]:
    """Return the provider URL and an encrypted cookie that remembers this attempt."""
    settings = get_settings()
    attempt = {name: secrets.token_urlsafe(32) for name in ("state", "nonce", "verifier")}
    challenge = hashlib.sha256(attempt["verifier"].encode()).digest()
    query = {
        "response_type": "code",
        "client_id": settings.oidc_client_id,
        "redirect_uri": _callback_url(),
        "scope": "openid email profile",
        "state": attempt["state"],
        "nonce": attempt["nonce"],
        "code_challenge": base64.urlsafe_b64encode(challenge).rstrip(b"=").decode(),
        "code_challenge_method": "S256",
    }
    url = f"{settings.oidc_issuer}/protocol/openid-connect/auth?{urlencode(query)}"
    return url, _fernet().encrypt(json.dumps(attempt).encode()).decode()


def end_session_url() -> str:
    """Where the browser goes to end the provider's own session after signing out here."""
    settings = get_settings()
    query = {
        "client_id": settings.oidc_client_id,
        "post_logout_redirect_uri": f"{settings.public_url}/login",
    }
    return f"{settings.oidc_issuer}/protocol/openid-connect/logout?{urlencode(query)}"


def finish(code: str, state: str, cookie: str) -> dict:
    """Exchange the code and return the validated identity claims."""
    failed = Problem(400, "login_failed", "Sign-in failed or expired. Please try again.")
    try:
        attempt = json.loads(_fernet().decrypt(cookie.encode(), ttl=LOGIN_SECONDS))
    except InvalidToken:
        raise failed from None
    if not secrets.compare_digest(state.encode(), attempt["state"].encode()):
        raise failed
    settings = get_settings()
    base = f"{settings.oidc_internal_url}/protocol/openid-connect"
    try:
        with httpx.Client(timeout=10) as client:
            reply = client.post(
                f"{base}/token",
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": _callback_url(),
                    "code_verifier": attempt["verifier"],
                },
                auth=(settings.oidc_client_id, settings.oidc_client_secret.get_secret_value()),
            )
            if reply.status_code != 200:
                raise failed
            keys = client.get(f"{base}/certs").raise_for_status().json()
    except httpx.HTTPError:
        raise Problem(503, "identity_unavailable", "The sign-in service is unavailable.") from None
    return validate(reply.json()["id_token"], keys, attempt["nonce"])


def validate(id_token: str, keys: dict, nonce: str) -> dict:
    settings = get_settings()
    rules = jwt.JWTClaimsRegistry(
        now=int(time.time()),
        leeway=30,
        iss={"essential": True, "value": settings.oidc_issuer},
        aud={"essential": True, "value": settings.oidc_client_id},
        nonce={"essential": True, "value": nonce},
        exp={"essential": True},
        sub={"essential": True},
    )
    signing = {"keys": [key for key in keys["keys"] if key.get("use", "sig") == "sig"]}
    try:
        token = jwt.decode(id_token, KeySet.import_key_set(signing), algorithms=["RS256"])
        rules.validate(token.claims)
    except JoseError, ValueError:
        raise Problem(400, "login_failed", "The identity token is not valid.") from None
    return token.claims
