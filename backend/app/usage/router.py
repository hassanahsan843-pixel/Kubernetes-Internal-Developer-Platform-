import re
import uuid
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import BigInteger, Date, Float, cast, func, select
from sqlalchemy.orm import Session

from app.applications.models import Application, Service
from app.audit.service import record
from app.auth.access import Principal, Require
from app.core.db import DbSession
from app.core.errors import Problem, not_found
from app.core.permissions import Permission as P
from app.deployments.models import ConfigVersion, ServiceEnvironment
from app.deployments.router import save_config
from app.environments.cluster import Cluster, Unreachable
from app.environments.models import Environment
from app.monitoring.sources import PROMETHEUS
from app.teams.models import Team
from app.usage import forecast
from app.usage.models import RateCard, Recommendation, Usage, UsageHour
from app.users.models import User

router = APIRouter(prefix="/analytics", tags=["analytics"])
Reader = Annotated[Principal, Depends(Require(P.CATALOG_READ))]
# The people who decide what infrastructure may be made also say what it costs.
Keeper = Annotated[Principal, Depends(Require(P.INFRA_APPROVE))]
MONTH = 730  # hours
Price = Annotated[Decimal, Field(ge=0, le=10_000, max_digits=12, decimal_places=6)]


class Rates(BaseModel):
    currency: str = Field(pattern="^[A-Z]{3}$")
    cpu_core_hour: Price
    memory_gib_hour: Price
    storage_gib_month: Price
    sent_gib: Price


class RatesOut(Rates):
    valid_from: datetime
    set_by: str | None


class Use(BaseModel):
    """Core-hours, GiB-hours and GiB. The cost is an estimate."""

    service_id: str
    service: str
    team: str
    environment: str
    namespace: str
    cpu_used: float
    cpu_requested: float
    memory_used: float
    memory_requested: float
    storage: float
    received: float
    sent: float
    cost: float
    unused: float  # part of the cost: reserved and never used
    beyond: float  # part of the cost: used without having been reserved


class TeamCost(BaseModel):
    team: str
    cost: float
    unused: float


class Outlook(BaseModel):
    """The next 30 days, if they are like the last weeks."""

    expected: float
    low: float | None
    high: float | None
    days: int


class Day(BaseModel):
    day: date
    cost: float
    measured: float  # share of the day


class Resources(BaseModel):
    days: int
    hours: int  # that are over
    measured: float | None  # share of them
    rates: RatesOut
    mixed_currencies: bool
    items: list[Use]
    teams: list[TeamCost]
    by_day: list[Day]
    forecast: Outlook | None  # needs a week that was measured well


class Limit(BaseModel):
    service_id: str
    service: str
    environment: str
    resource: str
    used: float
    limit: float


class Quotas(BaseModel):
    known: bool
    items: list[Limit]


class Advice(BaseModel):
    id: str
    service_id: str
    service: str
    environment: str
    rule: str
    evidence: str
    suggestion: str
    status: str
    created_at: datetime
    decided_by: str | None
    comment: str
    config_version: int | None
    can_accept: bool
    can_dismiss: bool


class Refusal(BaseModel):
    comment: str = Field(min_length=5, max_length=500)


def _places(query, principal: Principal):
    query = (
        query.join(Service, Service.id == ServiceEnvironment.service_id)
        .join(Application, Application.id == Service.application_id)
        .join(Environment, Environment.id == ServiceEnvironment.environment_id)
    )
    teams = principal.visible_teams(P.CATALOG_READ)
    return query if teams is None else query.where(Application.owner_team_id.in_(teams))


# --- Use and cost ---


def _card(session: Session, at: datetime) -> RatesOut:
    card, email = session.execute(
        select(RateCard, User.email).outerjoin(User, User.id == RateCard.created_by)
        .where(RateCard.valid_from <= at).order_by(RateCard.valid_from.desc()).limit(1)
    ).one()  # fmt: skip
    return RatesOut(**{name: getattr(card, name) for name in Rates.model_fields},
                    valid_from=card.valid_from, set_by=email)  # fmt: skip


def _cost():
    """Whoever reserves something pays for it, and whoever uses more pays for that."""
    return cast(
        func.greatest(Usage.cpu_used, Usage.cpu_requested) * RateCard.cpu_core_hour
        + func.greatest(Usage.memory_used, Usage.memory_requested) * RateCard.memory_gib_hour
        + Usage.storage * RateCard.storage_gib_month / MONTH + Usage.sent * RateCard.sent_gib,
        Float,
    )  # fmt: skip


def _apart(more, less):
    """What the difference between reserved and used costs, where it is positive."""
    return cast(
        func.greatest(getattr(Usage, f"cpu_{more}") - getattr(Usage, f"cpu_{less}"), 0)
        * RateCard.cpu_core_hour
        + func.greatest(getattr(Usage, f"memory_{more}") - getattr(Usage, f"memory_{less}"), 0)
        * RateCard.memory_gib_hour,
        Float,
    )


def _daily(session: Session, principal: Principal, since: datetime) -> list[tuple]:
    """Day, cost, measured hours and stored hours, the oldest first."""
    day = cast(func.timezone("UTC", Usage.hour), Date)
    query = _priced(_places(
        select(day, func.sum(_cost())).select_from(Usage)
        .join(ServiceEnvironment, ServiceEnvironment.id == Usage.service_environment_id),
        principal))  # fmt: skip
    costs = dict(session.execute(query.where(Usage.hour >= since).group_by(day)).all())
    day = cast(func.timezone("UTC", UsageHour.hour), Date)
    seen = session.execute(
        select(day, func.sum(UsageHour.measured), cast(func.count(), BigInteger))
        .where(UsageHour.hour >= since).group_by(day).order_by(day)
    ).all()  # fmt: skip
    return [(at, costs.get(at, 0), total, count) for at, total, count in seen]


def _mixed(session: Session, since: datetime, now: datetime) -> bool:
    return session.scalar(
        select(func.count(RateCard.currency.distinct())).where(
            RateCard.valid_from >= select(func.max(RateCard.valid_from))
            .where(RateCard.valid_from <= since).scalar_subquery(), RateCard.valid_from <= now)
    ) > 1  # fmt: skip


def _forecast(session: Session, principal: Principal, now: datetime) -> Outlook | None:
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    since = today - timedelta(days=forecast.SEEN)
    if _mixed(session, since, now):
        return None
    seen = forecast.month([(cost, measured / 24) for at, cost, measured, _
                           in _daily(session, principal, since) if at < today.date()])  # fmt: skip
    return Outlook(**asdict(seen)) if seen else None


def _priced(query):
    """Every hour costs what the card of that hour says."""
    newest = (
        select(func.max(RateCard.valid_from)).where(RateCard.valid_from <= Usage.hour)
        .correlate(Usage).scalar_subquery()
    )  # fmt: skip
    return query.join(RateCard, RateCard.valid_from == newest)


@router.get("/resources")
def get_resources(session: DbSession, principal: Reader,
                  days: Annotated[int, Query(ge=1, le=90)] = 7) -> Resources:  # fmt: skip
    now = datetime.now(UTC)
    until = now.replace(minute=0, second=0, microsecond=0)
    since = until - timedelta(days=days)
    sums = [func.sum(getattr(Usage, name)).label(name) for name in
            ("cpu_used", "cpu_requested", "memory_used", "memory_requested", "storage",
             "received", "sent")]  # fmt: skip
    query = (
        select(Service.id, Service.slug, Team.name, Environment.slug,
               ServiceEnvironment.namespace, *sums, func.sum(_cost()).label("cost"),
               func.sum(_apart("requested", "used")).label("unused"),
               func.sum(_apart("used", "requested")).label("beyond"))
        .select_from(Usage)
        .join(ServiceEnvironment, ServiceEnvironment.id == Usage.service_environment_id)
    )  # fmt: skip
    query = _priced(_places(query, principal).join(Team, Team.id == Application.owner_team_id))
    rows = session.execute(
        query.where(Usage.hour >= since)
        .group_by(Service.id, Service.slug, Team.name, Environment.slug,
                  ServiceEnvironment.namespace, Environment.rank)
        .order_by(func.sum(_cost()).desc(), Service.slug, Environment.rank)
    ).all()  # fmt: skip
    names = [*(s.name for s in sums), "cost", "unused", "beyond"]
    items = [Use(service_id=str(row[0]), service=row[1], team=row[2], environment=row[3],
                 namespace=row[4], **{name: row._mapping[name] for name in names})
             for row in rows]  # fmt: skip
    seen = _daily(session, principal, since)
    teams: dict[str, TeamCost] = {}
    for item in items:
        team = teams.setdefault(item.team, TeamCost(team=item.team, cost=0, unused=0))
        team.cost += item.cost
        team.unused += item.unused
    hours = days * 24
    return Resources(
        days=days, hours=hours, measured=sum(row[2] for row in seen) / hours if seen else None,
        rates=_card(session, now), items=items,
        mixed_currencies=_mixed(session, since, now),
        teams=sorted(teams.values(), key=lambda team: -team.cost),
        by_day=[Day(day=at, cost=cost, measured=total / count) for at, cost, total, count in seen],
        forecast=_forecast(session, principal, now),
    )  # fmt: skip


@router.get("/rates")
def get_rates(session: DbSession, principal: Reader) -> RatesOut:
    return _card(session, datetime.now(UTC))


@router.post("/rates", status_code=201)
def set_rates(body: Rates, session: DbSession, principal: Keeper) -> RatesOut:
    """New prices apply from the next full hour on. What is past keeps its cost."""
    now = datetime.now(UTC)
    start = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    session.scalar(select(func.pg_advisory_xact_lock(7110)))
    if session.scalar(select(RateCard.id).where(RateCard.valid_from == start)):
        raise Problem(409, "already_set", "New prices already wait for the next full hour. "
                      "Set them again after that.")  # fmt: skip
    session.add(RateCard(valid_from=start, created_by=principal.user.id, **body.model_dump()))
    record(session, principal.user, "rates.changed", "rate_card", start.isoformat(),
           after={name: str(value) for name, value in body.model_dump().items()})  # fmt: skip
    session.flush()
    return RatesOut(**body.model_dump(), valid_from=start, set_by=principal.user.email)


# --- Quotas ---


@router.get("/quotas")
def get_quotas(session: DbSession, principal: Reader) -> Quotas:
    """How much of its limits each environment uses now."""
    rows = session.execute(_places(
        select(ServiceEnvironment.namespace, Service.id, Service.slug, Environment.slug),
        principal))  # fmt: skip
    places = {row[0]: row[1:] for row in rows}
    query = 'kube_resourcequota{resourcequota="environment",resource!~"count/.*"}'
    try:
        with Cluster() as api:
            reply = api.get(f"{PROMETHEUS}/query", query=query)
    except Unreachable:
        reply = None
    if reply is None:
        return Quotas(known=False, items=[])
    found: dict[tuple, dict[str, float]] = {}
    for series in reply["data"]["result"]:
        labels = series["metric"]
        if labels["namespace"] in places:
            at = (labels["namespace"], labels["resource"])
            found.setdefault(at, {})[labels["type"]] = float(series["value"][1])
    return Quotas(known=True, items=[
        Limit(service_id=str(places[namespace][0]), service=places[namespace][1],
              environment=places[namespace][2], resource=resource, used=seen.get("used", 0),
              limit=seen["hard"])
        for (namespace, resource), seen in sorted(found.items()) if seen.get("hard")
    ])  # fmt: skip


# --- Recommendations ---


def _advice(session: Session, principal: Principal, *where) -> list[tuple]:
    query = _places(
        select(Recommendation, ServiceEnvironment, Service, Environment, Application.owner_team_id,
               User.email, ConfigVersion.version)
        .join(ServiceEnvironment, ServiceEnvironment.id == Recommendation.service_environment_id),
        principal,
    )  # fmt: skip
    return list(session.execute(
        query.outerjoin(User, User.id == Recommendation.decided_by)
        .outerjoin(ConfigVersion, ConfigVersion.id == Recommendation.config_version_id)
        .where(*where).order_by(Recommendation.id.desc()).limit(200)))  # fmt: skip


def _may(principal: Principal, environment: Environment, team: uuid.UUID) -> bool:
    needed = P.DEPLOY_PROD_REQUEST if environment.requires_approval else P.DEPLOY_NONPROD
    return principal.can(needed, team)


def _out(principal: Principal, row: tuple) -> Advice:
    item, _, service, environment, team, email, version = row
    may = item.status == "open" and _may(principal, environment, team)
    return Advice(
        id=str(item.id), service_id=str(service.id), service=service.slug,
        environment=environment.slug, rule=item.rule_id, evidence=item.evidence,
        suggestion=item.suggestion, status=item.status, created_at=item.created_at,
        decided_by=email, comment=item.comment, config_version=version,
        can_accept=may and bool(item.changes), can_dismiss=may,
    )  # fmt: skip


@router.get("/recommendations")
def list_recommendations(session: DbSession, principal: Reader,
                         show: Annotated[str, Query(pattern="^(open|all)$")] = "open",
                         ) -> list[Advice]:  # fmt: skip
    where = [Recommendation.status == "open"] if show == "open" else []
    return [_out(principal, row) for row in _advice(session, principal, *where)]


def _open(session: Session, principal: Principal, identifier: uuid.UUID) -> tuple:
    session.scalar(  # two people may decide at once
        select(Recommendation.id).where(Recommendation.id == identifier).with_for_update()
    )
    rows = _advice(session, principal, Recommendation.id == identifier)
    if not rows:
        raise not_found("recommendation")
    item, _, _, environment, team, *_ = rows[0]
    if not _may(principal, environment, team):
        raise Problem(403, "forbidden", "Your role cannot change this service.")
    if item.status != "open":
        raise Problem(409, "already_decided", "This suggestion is no longer open.")
    return rows[0]


def _decided(session: Session, principal: Principal, item: Recommendation, status: str,
             after: dict) -> Advice:  # fmt: skip
    item.status, item.decided_by = status, principal.user.id
    item.decided_at = datetime.now(UTC)
    record(session, principal.user, f"recommendation.{status}", "recommendation", item.id,
           after={"rule": item.rule_id} | after)  # fmt: skip
    session.flush()
    return _out(principal, _advice(session, principal, Recommendation.id == item.id)[0])


@router.post("/recommendations/{recommendation_id}/accept")
def accept(recommendation_id: uuid.UUID, session: DbSession, principal: Reader) -> Advice:
    """Save the suggested settings like any other change. The next release applies them."""
    item, place, service, environment, *_ = _open(session, principal, recommendation_id)
    if not item.changes:
        raise Problem(409, "nothing_to_change", "This one has no setting that could change.")
    held = session.scalar(
        select(ConfigVersion.values).where(ConfigVersion.service_environment_id == place.id)
        .order_by(ConfigVersion.version.desc()).limit(1)
    )  # fmt: skip
    note = re.sub(r"\s+", " ", f"Suggested: {item.suggestion}")[:200]
    version = save_config(session, principal, service, environment,
                          (held or {}) | item.changes, note)  # fmt: skip
    item.config_version_id = version.id
    return _decided(session, principal, item, "accepted", {"config_version": version.version})


@router.post("/recommendations/{recommendation_id}/dismiss")
def dismiss(recommendation_id: uuid.UUID, body: Refusal, session: DbSession,
            principal: Reader) -> Advice:  # fmt: skip
    item = _open(session, principal, recommendation_id)[0]
    item.comment = body.comment
    return _decided(session, principal, item, "dismissed", {"comment": body.comment})
