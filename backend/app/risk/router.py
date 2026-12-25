import uuid

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import DbSession
from app.deployments.router import Reader, _load
from app.risk import model
from app.risk.models import Prediction

router = APIRouter(tags=["risk"])


class Risk(BaseModel):
    """Advice. `level` is empty when it is switched off, not made yet, or not possible."""

    enabled: bool
    level: str | None = None
    probability: float | None = None
    missing: list[str] = []  # what the model needs and nobody knows
    trained_on: str = ""
    shadow: bool = True  # shown for comparison. No decision uses it


@router.get("/deployments/{deployment_id}/risk")
def get_risk(deployment_id: uuid.UUID, session: DbSession, principal: Reader) -> Risk:
    _load(session, principal, deployment_id)  # refuses what this person may not see
    if not get_settings().risk_estimates:
        return Risk(enabled=False)
    held, _ = model.held()
    seen = session.scalar(select(Prediction).where(Prediction.deployment_id == deployment_id))
    if not seen:
        return Risk(enabled=True, trained_on=held["trained_on"])
    if not seen.probabilities:
        missing = [name for name in held["features"] if seen.features.get(name) is None]
        return Risk(enabled=True, trained_on=held["trained_on"], missing=missing)
    level = max(seen.probabilities, key=seen.probabilities.get)
    return Risk(enabled=True, trained_on=held["trained_on"], level=level,
                probability=seen.probabilities[level])  # fmt: skip
