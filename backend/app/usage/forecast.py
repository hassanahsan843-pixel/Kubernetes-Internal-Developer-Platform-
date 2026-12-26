"""What the next month will probably cost, from days that were measured well."""

from dataclasses import dataclass
from statistics import mean

MONTH = 30
WEEK = 7
SEEN = 28  # days to look back
WELL = 0.9  # share of a day that has to be measured


@dataclass(frozen=True)
class Forecast:
    expected: float
    low: float | None  # like the cheapest week. None with less than two weeks
    high: float | None
    days: int  # that it was made from


def month(days: list[tuple[float, float]]) -> Forecast | None:
    """From (cost, measured share) of days that are over, the oldest first.

    Weeks and not days, because a weekend is no sign of what comes next. A badly measured day
    says nothing. The missing part of a good one counts like the rest of it.
    """
    good = [cost / measured for cost, measured in days if measured >= WELL]
    if len(good) < WEEK:
        return None
    weeks = [mean(good[n : n + WEEK]) * MONTH for n in range(len(good) - WEEK + 1)]
    enough = len(good) >= 2 * WEEK
    return Forecast(expected=weeks[-1], low=min(weeks) if enough else None,
                    high=max(weeks) if enough else None, days=len(good))  # fmt: skip
