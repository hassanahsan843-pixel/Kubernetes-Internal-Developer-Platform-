import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.audit.service import record
from app.auth.models import LoginSession
from app.core.config import get_settings
from app.core.errors import Problem
from app.core.permissions import Role
from app.users.models import User, UserRole


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def sign_in(session: Session, claims: dict) -> User:
    """Find or create the user for a validated identity token."""
    subject = claims["sub"]
    email = str(claims.get("email", "")).strip().lower()
    if not email or claims.get("email_verified") is not True:
        raise Problem(403, "email_not_verified", "Your account needs a verified email address.")
    user = session.scalar(select(User).where(User.oidc_subject == subject))
    if user is None:
        user = session.scalar(select(User).where(User.email == email).with_for_update())
        if user is None:
            user = User(email=email, name=claims.get("name") or email)
            session.add(user)
        elif user.oidc_subject is not None:
            # The address belongs to another identity. Never hand over its access.
            raise Problem(403, "identity_conflict", "This email address is already in use.")
        user.oidc_subject = subject
        session.flush()
        record(session, user, "user.first_sign_in", "user", user.id)
    if not user.active:
        raise Problem(403, "account_disabled", "This account is disabled.")
    if email == get_settings().bootstrap_admin_email.lower():
        _bootstrap_admin(session, user)
    return user


def _bootstrap_admin(session: Session, user: User) -> None:
    """Make the configured address administrator, but only while there is none."""
    session.execute(select(func.pg_advisory_xact_lock(7_301_002)))
    if not session.scalar(select(UserRole.id).where(UserRole.role == Role.ADMIN).limit(1)):
        session.add(UserRole(user_id=user.id, role=Role.ADMIN))
        record(session, "system", "user.bootstrap_admin", "user", user.id)


def start_session(session: Session, user: User) -> str:
    token = secrets.token_urlsafe(32)
    session.add(
        LoginSession(
            token_hash=_hash(token),
            csrf_token=secrets.token_urlsafe(32),
            user_id=user.id,
            expires_at=datetime.now(UTC) + timedelta(hours=get_settings().session_hours),
        )
    )
    record(session, user, "session.started", "user", user.id)
    return token


def find_session(session: Session, token: str) -> tuple[LoginSession, User] | None:
    row = session.execute(
        select(LoginSession, User)
        .join(User, User.id == LoginSession.user_id)
        .where(
            LoginSession.token_hash == _hash(token),
            LoginSession.revoked_at.is_(None),
            LoginSession.expires_at > func.now(),
            User.active,
        )
    ).first()
    return (row[0], row[1]) if row else None


def end_all_sessions(session: Session, user: User, actor: User) -> int:
    """Everywhere and at once: the next request with any of them is refused."""
    ended = session.execute(
        update(LoginSession)
        .where(LoginSession.user_id == user.id, LoginSession.revoked_at.is_(None))
        .values(revoked_at=func.now())
    ).rowcount
    record(session, actor, "session.ended_everywhere", "user", user.id, after={"sessions": ended})
    return ended


def end_session(session: Session, login: LoginSession, user: User) -> None:
    session.execute(
        update(LoginSession).where(LoginSession.id == login.id).values(revoked_at=func.now())
    )
    record(session, user, "session.ended", "user", user.id)
