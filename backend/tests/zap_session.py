"""Gives the attack in tests/security/zap.py an administrator's session on its throwaway copy."""

import os

from sqlalchemy.orm import Session

from app.auth.models import LoginSession
from app.auth.service import _hash, start_session
from app.core.db import get_engine
from app.users.models import User, UserRole

with Session(get_engine()) as session, session.begin():
    user = User(email="zap@idp.test", name="ZAP")
    session.add(user)
    session.flush()
    session.add(UserRole(user_id=user.id, role="administrator"))
    token = start_session(session, user)
    session.flush()
    login = session.query(LoginSession).filter_by(token_hash=_hash(token)).one()
    login.token_hash = _hash(os.environ["ZAP_SESSION"])
    login.csrf_token = os.environ["ZAP_CSRF"]
