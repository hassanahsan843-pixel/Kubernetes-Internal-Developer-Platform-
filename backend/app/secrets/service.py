import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.secrets.models import SecretReference


def current(session: Session, place_id: uuid.UUID) -> dict[str, int]:
    """Names and versions that the next release gets."""
    rows = session.execute(
        select(SecretReference.name, SecretReference.version)
        .where(SecretReference.service_environment_id == place_id,
               SecretReference.removed_at.is_(None))
        .order_by(SecretReference.name)
    )  # fmt: skip
    return {name: version for name, version in rows}
