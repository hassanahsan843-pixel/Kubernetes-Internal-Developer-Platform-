import hashlib
import time
from base64 import urlsafe_b64encode
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from joserfc import jwt
from joserfc.jwk import OctKey, RSAKey
from pydantic import ValidationError
from sqlalchemy import delete, select, update

from app.auth import oidc, service
from app.auth.models import LoginSession
from app.core.config import Settings, get_settings
from app.core.errors import Problem
from app.main import app
from app.users.models import User, UserRole
from app.users.recover import recover
from tests.conftest import unique

KEY = RSAKey.generate_key(2048, {"kid": "k1", "use": "sig"})
OTHER = RSAKey.generate_key(2048, {"kid": "k1", "use": "sig"})
KEYS = {"keys": [KEY.as_dict(private=False)]}


def _claims(**changes):
    now = int(time.time())
    base = {"iss": get_settings().oidc_issuer, "aud": "idp-portal", "sub": "s1", "nonce": "n1",
            "iat": now, "exp": now + 60}  # fmt: skip
    return {k: v for k, v in (base | changes).items() if v is not None}


def _token(signer=KEY, alg="RS256", **changes):
    return jwt.encode({"alg": alg, "kid": "k1"}, _claims(**changes), signer, algorithms=[alg])


def test_accepts_a_valid_token():
    assert oidc.validate(_token(), KEYS, "n1")["sub"] == "s1"


@pytest.mark.parametrize(
    "token",
    [
        _token(OTHER),
        _token(OctKey.import_key("x" * 32), "HS256"),
        _token(iss="http://evil.test/realms/idp"),
        _token(aud="other-client"),
        _token(nonce="replayed"),
        _token(nonce=None),
        _token(exp=int(time.time()) - 120),
        _token(exp=None),
        _token(sub=None),
        _token()[:-6] + "AAAAAA",
        "not-a-token",
    ],
    ids=["signature", "algorithm", "issuer", "audience", "nonce", "no-nonce", "expired",
         "no-expiry", "no-subject", "tampered", "garbage"],
)  # fmt: skip
def test_rejects_a_bad_token(token):
    with pytest.raises(Problem):
        oidc.validate(token, KEYS, "n1")


def test_callback_rejects_a_wrong_state_and_a_forged_cookie():
    _, cookie = oidc.begin()
    for state, value in (("wrong", cookie), ("wrong", "forged")):
        with pytest.raises(Problem, match="Sign-in failed"):
            oidc.finish("code", state, value)


def test_a_failed_sign_in_returns_to_the_portal():
    client = TestClient(app, base_url="https://testserver", follow_redirects=False)
    reply = client.get("/api/v1/auth/callback?state=x&code=y")
    assert reply.status_code == 303
    assert reply.headers["location"] == f"{get_settings().public_url}/login?error=login_failed"


def _sign_in(monkeypatch, provider):
    """Go to the provider and come back, with a provider that this test plays."""
    client = TestClient(app, base_url="https://testserver", follow_redirects=False)
    away = client.get("/api/v1/auth/login")
    sent = dict(httpx.URL(away.headers["location"]).params)
    real = httpx.Client
    transport = httpx.MockTransport(lambda request: provider(request, sent))
    monkeypatch.setattr(oidc.httpx, "Client", lambda **_: real(transport=transport))
    back = client.get("/api/v1/auth/callback", params={"state": sent["state"], "code": "c"})
    return client, back


def test_signing_in_opens_a_session(monkeypatch):
    person = _identity()

    def provider(request, sent):
        if request.url.path.endswith("/certs"):
            return httpx.Response(200, json=KEYS)
        form = dict(httpx.QueryParams(request.content.decode()))
        challenge = hashlib.sha256(form["code_verifier"].encode()).digest()
        assert urlsafe_b64encode(challenge).rstrip(b"=").decode() == sent["code_challenge"]
        assert (form["code"], form["redirect_uri"]) == ("c", sent["redirect_uri"])
        return httpx.Response(200, json={"id_token": _token(nonce=sent["nonce"], **person)})

    client, back = _sign_in(monkeypatch, provider)
    assert back.headers["location"] == f"{get_settings().public_url}/"
    cookie = next(c for c in back.headers.get_list("set-cookie") if "idp_session" in c)
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie
    assert client.get("/api/v1/me").json()["email"] == person["email"]


@pytest.mark.parametrize(
    ("answer", "error"),
    [(httpx.Response(400, json={}), "login_failed"), (None, "identity_unavailable")],
)
def test_a_provider_that_refuses_or_is_away_opens_no_session(monkeypatch, answer, error):
    def provider(request, _):
        if answer is None:
            raise httpx.ConnectError("away")
        return answer

    client, back = _sign_in(monkeypatch, provider)
    assert back.headers["location"].endswith(f"/login?error={error}")
    assert client.get("/api/v1/me").status_code == 401


def test_only_the_first_administrator_is_made_by_the_settings(db, monkeypatch):
    db.execute(delete(UserRole).where(UserRole.role == "administrator"))  # never committed
    for expected in (["administrator"], []):
        person = _identity()
        monkeypatch.setattr(get_settings(), "bootstrap_admin_email", person["email"])
        user = service.sign_in(db, person)
        db.flush()
        found = db.scalars(select(UserRole.role).where(UserRole.user_id == user.id)).all()
        assert found == expected


def _identity(**changes):
    name = unique("person")
    return {"sub": name, "email": f"{name}@idp.test", "email_verified": True} | changes


def test_an_unverified_address_cannot_sign_in(db):
    for verified in (False, None, "true"):
        with pytest.raises(Problem, match="verified"):
            service.sign_in(db, _identity(email_verified=verified))


def test_a_second_identity_cannot_take_over_an_address(db):
    first = _identity()
    user = service.sign_in(db, first)
    assert service.sign_in(db, first).id == user.id
    with pytest.raises(Problem, match="already in use"):
        service.sign_in(db, first | {"sub": "attacker"})


def test_a_disabled_account_is_refused_even_with_a_session(signed_in, db):
    person = signed_in("developer")
    assert person.http.get("/api/v1/me").status_code == 200
    db.execute(update(User).where(User.email == person.email).values(active=False))
    db.commit()
    assert person.http.get("/api/v1/me").status_code == 401


def test_expired_session_is_refused(signed_in, db):
    person = signed_in("developer")
    past = datetime.now(UTC) - timedelta(seconds=1)
    db.execute(
        update(LoginSession).where(LoginSession.user_id == person.id).values(expires_at=past)
    )
    db.commit()
    assert person.http.get("/api/v1/me").status_code == 401


def test_logout_revokes_the_session_on_the_server(signed_in):
    person = signed_in("developer")
    token = person.http.cookies["idp_session"]
    assert person.http.post("/api/v1/auth/logout").status_code == 200
    replay = TestClient(app, base_url="https://testserver")
    replay.cookies.set("idp_session", token, domain="testserver.local", path="/api")
    assert replay.get("/api/v1/me").status_code == 401


def test_changes_need_a_csrf_token(signed_in):
    person = signed_in("administrator")
    for value in ("", "wrong"):
        person.http.headers["x-csrf-token"] = value
        reply = person.http.post("/api/v1/auth/logout")
        assert (reply.status_code, reply.json()["code"]) == (403, "csrf_failed")
    assert person.http.get("/api/v1/me").status_code == 200


def test_anonymous_requests_are_refused():
    client = TestClient(app, base_url="https://testserver")
    for path in ("me", "applications", "audit-logs", "users"):
        assert client.get(f"/api/v1/{path}").status_code == 401


def test_a_person_can_be_signed_out_everywhere(signed_in, db):
    admin, person = signed_in("administrator"), signed_in("developer")
    elsewhere = TestClient(app, base_url="https://testserver")
    elsewhere.cookies.set("idp_session", service.start_session(db, db.get(User, person.id)))
    db.commit()
    assert elsewhere.get("/api/v1/me").status_code == 200
    assert admin.http.delete(f"/api/v1/users/{person.id}/sessions").status_code == 200
    for client in (elsewhere, person.http):
        assert client.get("/api/v1/me").status_code == 401
    assert admin.http.get("/api/v1/me").status_code == 200
    mine = signed_in("developer")
    assert mine.http.post("/api/v1/auth/logout-everywhere").status_code == 200
    assert mine.http.get("/api/v1/me").status_code == 401


def test_a_disabled_person_stays_out(signed_in, db, monkeypatch):
    admin, person = signed_in("administrator"), signed_in("developer")
    url = f"/api/v1/users/{person.id}/active"
    assert admin.http.put(url, json={"active": False}).json()["active"] is False
    assert person.http.get("/api/v1/me").status_code == 401
    user = db.get(User, person.id, populate_existing=True)
    claims = {"sub": unique("s"), "email": user.email, "email_verified": True}
    with pytest.raises(Problem, match="disabled"):
        service.sign_in(db, claims)
    db.rollback()
    back = admin.http.put(url, json={"active": True}).json()
    assert (back["active"], back["roles"]) == (True, ["developer"])
    assert person.http.get("/api/v1/me").status_code == 401  # the old session is not revived


def test_the_last_administrator_cannot_be_disabled_and_can_be_recovered(signed_in, superuser, db):
    superuser.execute("DELETE FROM user_roles WHERE role = 'administrator'")
    admin, other = signed_in("administrator"), signed_in("developer")
    reply = admin.http.put(f"/api/v1/users/{admin.id}/active", json={"active": False})
    assert reply.json()["code"] == "last_administrator"
    superuser.execute("DELETE FROM user_roles WHERE role = 'administrator'")
    email = db.get(User, other.id).email
    db.rollback()
    assert "administrator again" in recover(email.upper())
    assert other.http.get("/api/v1/me").status_code == 401
    held = select(UserRole.role).where(UserRole.user_id == other.id)
    assert set(db.scalars(held)) == {"administrator", "developer"}
    assert "ever signed in" in recover("nobody@idp.test")


@pytest.mark.parametrize(("changes", "fine"), [
    ({}, False),
    ({"oidc_issuer": "https://login.example.com/realms/idp"}, True),
    ({"oidc_issuer": "https://login.example.com/realms/idp", "cookie_secure": False}, False),
    ({"oidc_issuer": "https://a.example.com", "public_url": "http://idp.example.com"}, False),
    ({"public_url": "http://localhost:28173"}, True),
])  # fmt: skip
def test_a_public_platform_does_not_start_with_settings_for_one_computer(changes, fine):
    given = {"public_url": "https://idp.example.com"} | changes
    if fine:
        assert Settings(**given)
    else:
        with pytest.raises(ValidationError, match="needs https"):
            Settings(**given)
