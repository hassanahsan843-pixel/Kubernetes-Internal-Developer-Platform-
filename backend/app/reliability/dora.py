"""Four numbers about how a team delivers, from production deployments only."""

from dataclasses import dataclass
from datetime import datetime
from statistics import median


@dataclass(frozen=True)
class Change:
    """One new version that reached production. Going back is not a change."""

    built_at: datetime  # when the merged commit reached the pipeline
    finished_at: datetime
    succeeded: bool
    failed: bool  # was undone, or caused an incident
    failure_seen: datetime | None = None
    recovered_at: datetime | None = None


@dataclass(frozen=True)
class Dora:
    changes: int
    deployments: int
    per_day: float
    lead_median: float | None  # seconds
    lead_p90: float | None
    failures: int
    failure_rate: float | None
    recovery_median: float | None  # seconds
    unrecovered: int


def percentile(values: list[float], share: float) -> float | None:
    """The smallest value that at least this share of all values does not exceed."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, -int(-share * len(ordered) // 1) - 1)]


def calculate(changes: list[Change], days: int) -> Dora:
    good = [c for c in changes if c.succeeded]
    bad = [c for c in changes if c.failed]
    leads = [(c.finished_at - c.built_at).total_seconds() for c in good]
    recoveries = [(c.recovered_at - c.failure_seen).total_seconds()
                  for c in bad if c.recovered_at and c.failure_seen]  # fmt: skip
    return Dora(
        changes=len(changes), deployments=len(good), per_day=len(good) / days,
        lead_median=median(leads) if leads else None, lead_p90=percentile(leads, 0.9),
        failures=len(bad), failure_rate=len(bad) / len(changes) if changes else None,
        recovery_median=median(recoveries) if recoveries else None,
        unrecovered=len(bad) - len(recoveries),
    )  # fmt: skip
