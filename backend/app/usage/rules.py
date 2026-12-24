"""Suggestions that follow from a week of measurements. Nothing here asks anybody anything,
so every rule can be checked with numbers written down by hand.

A rule compares what was used with the settings as they are now. After a suggestion is
accepted and released it no longer applies, and it disappears by itself.
"""

from dataclasses import dataclass, field

from app.deployments import settings as chart
from app.deployments.settings import ServiceSettings

WEEK = 168
ENOUGH = 160  # hours. A short restart of the monitoring must not start the week again
ROOM = 1.3


@dataclass(frozen=True)
class Facts:
    """The last seven days of one service in one environment. None means not measured."""

    hours: int = 0  # how many of them were measured while the service ran
    memory_p95_mb: float | None = None  # of the pod that used the most
    cpu_p95_m: float | None = None
    throttled: float | None = None  # share of the periods in the last day
    requests: list[float] = field(default_factory=list)  # each second, one value for each hour


@dataclass(frozen=True)
class Suggestion:
    rule: str
    evidence: str
    text: str
    changes: dict


def _up(value: float, step: int) -> int:
    return -int(-value // step) * step


def _limit(name: str) -> tuple[int, int]:
    found = {type(m).__name__: m for m in ServiceSettings.model_fields[name].metadata}
    return found["Ge"].ge, found["Le"].le


def suggestions(facts: Facts, settings: ServiceSettings, *, environment: str, worker: bool,
                tier: int) -> list[Suggestion]:  # fmt: skip
    found = []

    def suggest(rule: str, evidence: str, text: str, changes: dict) -> None:
        """Leave out a change that the platform itself would refuse, but still say what is wrong."""
        if changes:
            wanted = ServiceSettings.model_validate(settings.model_dump() | changes)
            why = chart.problem(wanted, environment, worker=worker, tier=tier)
            if why:
                text, changes = f"{text} That is not possible here: {why}", {}
        found.append(Suggestion(rule, evidence, text[:300], changes))

    lowest, highest = _limit("memory_mb")
    used, limit = facts.memory_p95_mb, settings.memory_mb
    if used is not None and used > 0.85 * limit:
        wanted = min(_up(used / 0.7, 32), highest)
        evidence = f"Uses {used:.0f} MB, which is {used / limit:.0%} of its limit of {limit} MB."
        if wanted > limit:
            suggest("memory-risk", evidence, f"Raise the memory limit to {wanted} MB.",
                    {"memory_mb": wanted})  # fmt: skip
        else:
            suggest("memory-risk", evidence, "It already has the most that is allowed. Look for "
                    "what fills the memory.", {})  # fmt: skip

    week = facts.hours >= ENOUGH
    reserved = limit / 2  # the chart reserves half of the limit
    if week and used is not None and used < 0.3 * reserved:
        wanted = max(_up(2 * used * ROOM, 32), lowest)
        if wanted < limit:
            suggest("memory-unused", f"Reserves {reserved:.0f} MB and used {used:.0f} MB, 95% of "
                    "the last 7 days.", f"Lower the memory limit to {wanted} MB, which reserves "
                    f"{wanted // 2} MB.", {"memory_mb": wanted})  # fmt: skip

    lowest, highest = _limit("cpu_request_m")
    used, request = facts.cpu_p95_m, settings.cpu_request_m
    if week and used is not None and used < 0.3 * request:
        wanted = max(_up(used * ROOM, 5), lowest)
        if wanted < request:
            suggest("cpu-unused", f"Reserves {request} thousandths of a processor core and used "
                    f"{used:.0f}, 95% of the last 7 days.", f"Reserve {wanted} instead.",
                    {"cpu_request_m": wanted})  # fmt: skip
    if facts.throttled is not None and facts.throttled > 0.1:
        wanted = min(_up(request * 1.5, 10), highest)
        evidence = f"Had to wait for the processor in {facts.throttled:.0%} of the last day."
        suggest("cpu-throttled", evidence, f"Reserve {wanted} thousandths of a core.",
                {"cpu_request_m": wanted} if wanted > request else {})  # fmt: skip

    if worker or not week or len(facts.requests) < ENOUGH:
        return found
    if sum(facts.requests) == 0:
        suggest("idle", "Nobody has asked it for anything in the last 7 days.",
                "Find out whether it is still needed.", {})  # fmt: skip
        return found
    ordered = sorted(facts.requests)
    # One strange hour is no pattern, so the outermost twentieth on both sides does not count.
    edge = len(ordered) // 20
    trough, peak = ordered[edge], ordered[-1 - edge]
    if not settings.autoscaling.enabled and peak >= 1 and peak > 3 * trough:
        largest = min(max(settings.replicas * 2, 4), 10)
        smallest = min(max(settings.replicas, 2), largest)
        suggest("load-varies", f"Between {trough:.1f} and {peak:.1f} requests arrive each second, "
                f"and it always has {settings.replicas} pods.",
                f"Let the number of pods follow the load, from {smallest} to {largest}.",
                {"autoscaling": settings.autoscaling.model_dump()
                 | {"enabled": True, "min": smallest, "max": largest}})  # fmt: skip
    return found
