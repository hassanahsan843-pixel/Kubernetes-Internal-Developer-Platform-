import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select

from app.applications.models import Application, Service
from app.core.config import get_settings
from app.core.db import DbSession
from app.core.permissions import Permission as P
from app.deployments.models import Deployment, ServiceEnvironment
from app.deployments.router import Reader, _load
from app.risk import model, quality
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


class InputDrift(BaseModel):
    input: str
    index: float
    changed: bool


class Overrides(BaseModel):
    """Releases that a person let through although a check had objected."""

    releases: int
    went_wrong: int


class Quality(BaseModel):
    enabled: bool
    trained_on: str = ""
    model_version: str = ""
    outcomes: dict[str, int] = {}
    enough: bool = False  # to train and judge a model on them
    needed: int = quality.NEEDED
    needed_each: int = quality.NEEDED_EACH
    judged: int = 0  # had an estimate from the present model
    right: int = 0
    right_without_model: int = 0  # by always saying what happens most often
    high: int = 0  # turned out badly
    high_found: int = 0  # and were called so
    calibration_error: float | None = None
    drift: list[InputDrift] = []  # inputs with enough recent values
    overrides: Overrides = Overrides(releases=0, went_wrong=0)


@router.get("/analytics/risk-model")
def get_quality(session: DbSession, principal: Reader) -> Quality:
    """What the estimates were worth, for the releases that this person may see."""
    if not get_settings().risk_estimates:
        return Quality(enabled=False)
    teams = principal.visible_teams(P.CATALOG_READ)
    mine = [] if teams is None else [ServiceEnvironment.service_id.in_(
        select(Service.id).join(Application, Application.id == Service.application_id)
        .where(Application.owner_team_id.in_(teams)))]  # fmt: skip
    held, version = model.held()
    rows = session.execute(quality.known(mine)).all()
    outcomes = Counter(prediction.actual_outcome for prediction, _ in rows)
    judged = [(p.actual_outcome, max(p.probabilities, key=p.probabilities.get),
               max(p.probabilities.values())) for p, _ in rows
              if p.probabilities and p.model_version == version]  # fmt: skip
    since = datetime.now(UTC) - timedelta(days=90)
    recent = session.scalars(
        select(Prediction.features).join(Deployment, Deployment.id == Prediction.deployment_id)
        .join(ServiceEnvironment, ServiceEnvironment.id == Deployment.service_environment_id)
        .where(Deployment.test.is_(False), Deployment.created_at >= since, *mine)
    ).all()  # fmt: skip
    changes = []
    for name in held["features"]:
        values = [row[name] for row in recent if row.get(name) is not None]
        if len(values) >= quality.RECENT:
            index = quality.drift(held["usual"][name], values)
            changes.append(InputDrift(input=name, index=index, changed=index > quality.CHANGED))
    against = [d for _, d in rows if d.override_reason]
    real = Counter(actual for actual, _, _ in judged)
    return Quality(
        enabled=True, trained_on=held["trained_on"], model_version=version, outcomes=outcomes,
        enough=quality.enough(outcomes), judged=len(judged),
        right=sum(actual == said for actual, said, _ in judged),
        right_without_model=max(real.values(), default=0), high=real["high"],
        high_found=sum(actual == said == "high" for actual, said, _ in judged),
        calibration_error=quality.calibration([(sure, a == s) for a, s, sure in judged]),
        drift=changes, overrides=Overrides(
            releases=len(against),
            went_wrong=sum(p.actual_outcome == "high" for p, d in rows if d.override_reason)),
    )  # fmt: skip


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
