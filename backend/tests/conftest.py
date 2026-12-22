import os
import uuid
from types import SimpleNamespace

import psycopg
import pytest
from cryptography.fernet import Fernet
from joserfc.jwk import RSAKey
from sqlalchemy import select
from sqlalchemy.orm import Session

os.environ.setdefault("IDP_COOKIE_KEY", Fernet.generate_key().decode())
os.environ["IDP_GITHUB_API_URL"] = "https://github.invalid"  # tests never reach GitHub
os.environ["IDP_GITHUB_OWNER"] = "example-org"
os.environ["IDP_GITHUB_APP_ID"] = "1"
os.environ["IDP_GITHUB_WEBHOOK_SECRET"] = "test-only"
os.environ["IDP_GITHUB_APP_PRIVATE_KEY"] = RSAKey.generate_key(2048).as_pem(private=True).decode()

from fastapi.testclient import TestClient  # noqa: E402

from app.auth.models import LoginSession  # noqa: E402
from app.auth.service import start_session  # noqa: E402
from app.core.db import get_engine  # noqa: E402
from app.main import app  # noqa: E402
from app.teams.models import Team, TeamMember  # noqa: E402
from app.users.models import User, UserRole  # noqa: E402


def unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


@pytest.fixture
def superuser():
    with psycopg.connect(os.environ["IDP_TEST_SUPERUSER_URL"], autocommit=True) as connection:
        yield connection


@pytest.fixture
def db():
    with Session(get_engine(), expire_on_commit=False) as session:
        yield session


@pytest.fixture
def make_team(db):
    def make() -> str:
        team = Team(slug=unique("team"), name="Team")
        db.add(team)
        db.commit()
        return str(team.id)

    return make


@pytest.fixture
def signed_in(db):
    """Create a user with roles and teams and return a client that holds their session."""

    def make(*roles: str, teams=()):
        user = User(email=f"{unique('user')}@idp.test", name="Test user")
        db.add(user)
        db.flush()
        db.add_all(UserRole(user_id=user.id, role=role) for role in roles)
        db.add_all(TeamMember(user_id=user.id, team_id=uuid.UUID(team)) for team in teams)
        token = start_session(db, user)
        db.commit()
        csrf = db.scalar(select(LoginSession.csrf_token).where(LoginSession.user_id == user.id))
        client = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
        client.cookies.set("idp_session", token, domain="testserver.local", path="/api")
        client.headers["x-csrf-token"] = csrf
        return SimpleNamespace(http=client, id=str(user.id), email=user.email)

    return make


def key() -> dict[str, str]:
    return {"Idempotency-Key": uuid.uuid4().hex}


@pytest.fixture
def register(signed_in, make_team):
    """Register an application as a developer of a new team."""

    def make():
        team = make_team()
        owner = signed_in("developer", teams=[team])
        body = {"slug": unique("app"), "name": "Shop", "owner_team_id": team}
        reply = owner.http.post("/api/v1/applications", json=body, headers=key())
        assert reply.status_code == 202, reply.text
        return SimpleNamespace(owner=owner, team=team, app=reply.json(), body=body)

    return make
