"""Give a person the administrator role when no administrator can sign in any more.

Usage, on the server only:  python -m app.users.recover EMAIL

The person must have signed in once. It is written to the audit log like every other change.
"""

import sys

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.audit.service import record
from app.auth.service import end_all_sessions
from app.core.db import get_engine
from app.core.permissions import Role
from app.users.models import User, UserRole


def recover(email: str) -> str:
    with Session(get_engine()) as session, session.begin():
        session.execute(select(func.pg_advisory_xact_lock(7_301_002)))
        user = session.scalar(select(User).where(User.email == email.strip().lower()))
        if not user:
            return "Nobody with this address has ever signed in."
        user.active = True
        held = select(UserRole.id).where(UserRole.user_id == user.id, UserRole.role == Role.ADMIN)
        if not session.scalar(held):
            session.add(UserRole(user_id=user.id, role=Role.ADMIN))
        # Whoever caused this may still be signed in with this account.
        end_all_sessions(session, user, user)
        record(session, "system", "user.recovered_admin", "user", user.id)
    return f"{email} is an administrator again and has to sign in anew."


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    print(recover(sys.argv[1]))
