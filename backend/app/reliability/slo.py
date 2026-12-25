"""What an objective means: its budget, its numbers in Prometheus, and its alerts.

Requests are counted at the gateway, because a service that is down cannot count the
requests it did not answer. A worker has no requests, so its units of work are counted.
"""

from dataclasses import dataclass
from uuid import UUID

HOUR = 3600
WINDOWS = {"5m": 300, "30m": 1800, "1h": HOUR, "6h": 6 * HOUR, "3d": 72 * HOUR}
# Name, burn rate, long window, short window. The short one ends the alert soon after recovery.
BURNS = (
    ("fast", 14.4, "1h", "5m"),
    ("medium", 6.0, "6h", "30m"),
    ("slow", 1.0, "3d", "6h"),
)
# With hardly any traffic a single failure would look like an outage.
MIN_BAD = 5
THRESHOLDS = (50, 100, 250, 500, 1000, 2500, 5000)  # borders of the gateway's histogram
WARN, EMPTY = 0.25, 0.0


@dataclass(frozen=True)
class Target:
    """One objective of one service in one environment."""

    id: UUID
    kind: str
    objective: float
    threshold_ms: int | None
    service: str
    environment: str
    worker: bool

    @property
    def namespace(self) -> str:
        return f"{self.service}-{self.environment}"

    @property
    def allowed(self) -> float:
        """The share of requests that may be bad. This share is the error budget."""
        return round(1 - self.objective / 100, 9)


@dataclass(frozen=True)
class Budget:
    """Every value is None while there is nothing to judge."""

    good: float
    total: float
    compliance: float | None  # share of requests that were good
    remaining: float | None  # share of the budget that is left, below 0 when overspent


def budget(objective: float, bad: float, total: float) -> Budget:
    if total <= 0:
        return Budget(0, 0, None, None)
    allowed = round(1 - objective / 100, 9)
    return Budget(total - bad, total, 1 - bad / total, 1 - bad / (total * allowed))


def policy(remaining: float | None) -> str:
    """What the budget means for the next production release."""
    if remaining is None:
        return "unknown"
    if remaining <= EMPTY:
        return "blocked"
    return "careful" if remaining < WARN else "open"


def counters(target: Target) -> tuple[str, str]:
    """Selectors of the counters for all requests and for the good or bad ones."""
    if target.worker:
        place = f'namespace="{target.namespace}"'
        return f"worker_runs_total{{{place}}}", f'worker_runs_total{{{place},result="error"}}'
    place = f'envoy_cluster_name=~"httproute/{target.namespace}/.+"'
    if target.kind == "latency":
        name = "envoy_cluster_upstream_rq_time"
        return (f"{name}_count{{{place}}}",
                f'{name}_bucket{{{place},le="{target.threshold_ms}"}}')  # fmt: skip
    name = "envoy_cluster_upstream_rq_xx"
    return f"{name}{{{place}}}", f'{name}{{{place},envoy_response_code_class="5"}}'


def increases(target: Target, window: str) -> tuple[str, str]:
    """Queries for the number of bad requests and of all requests in a window."""
    everything, part = counters(target)
    total = f"sum(increase({everything}[{window}]))"
    some = f"sum(increase({part}[{window}]))"
    if target.kind == "latency":
        return f"clamp_min({total} - {some}, 0)", total
    # A counter that never counted does not exist. That means none, if there was traffic.
    return f"({some} or 0 * {total})", total


GUIDE = "docs/operations/incidents.md"  # what to do, for whoever sees the alert


def rules(targets: list[Target]) -> list[dict]:
    """Rule groups for Prometheus. The same objectives always give the same text."""
    groups = []
    for target in sorted(targets, key=lambda t: t.kind):
        labels = {"slo": str(target.id), "kind": target.kind, "service": target.service,
                  "environment": target.environment, "namespace": target.namespace}  # fmt: skip
        only = f'{{slo="{target.id}"}}'
        records = []
        for window in WINDOWS:
            bad, total = increases(target, window)
            records += [
                {"record": f"slo:bad:increase{window}", "expr": bad, "labels": labels},
                {"record": f"slo:error_ratio:rate{window}", "labels": labels,
                 "expr": f"slo:bad:increase{window}{only} / {total_of(total)}"},
            ]  # fmt: skip
        alerts = []
        for name, rate, long, short in BURNS:
            limit = f"{rate * target.allowed:.9g}"
            # Half an hour remembers an outage long after its end. Once five minutes keep the
            # objective it is over. Without visitors the last known five minutes count: silence
            # neither ends an outage nor brings back one that was repaired.
            over = (f" unless last_over_time(slo:error_ratio:rate5m{only}[{short}])"
                    f" <= {target.allowed:.9g}" if name == "medium" else "")  # fmt: skip
            alerts.append({
                "alert": "ErrorBudgetBurn",
                "expr": f"slo:error_ratio:rate{long}{only} > {limit} "
                        f"and slo:error_ratio:rate{short}{only} > {limit} "
                        f"and slo:bad:increase{long}{only} >= {MIN_BAD}{over}",
                "labels": labels | {"burn": name},
                "annotations": {"summary": summary(target, name, rate, long), "runbook": GUIDE},
            })  # fmt: skip
        groups.append({"name": f"slo-{target.id}", "interval": "30s", "rules": records + alerts})
    return groups


def total_of(query: str) -> str:
    """Division keeps only series with equal labels, so the total must lose none of its own."""
    return f"on () group_left () ({query} > 0)"


def summary(target: Target, name: str, rate: float, window: str) -> str:
    what = "failed" if target.kind == "availability" else f"took over {target.threshold_ms} ms"
    if name == "slow":
        return f"More requests {what} over 3 days than the {target.objective:g}% objective allows"
    return (f"So many requests {what} in the last {window} that the error budget is used up "
            f"{rate:g} times too fast")  # fmt: skip


def manifest(namespace: str, targets: list[Target]) -> dict:
    return {
        "apiVersion": "monitoring.coreos.com/v1", "kind": "PrometheusRule",
        "metadata": {"name": f"slo-{namespace}", "namespace": "monitoring"},
        "spec": {"groups": rules(targets)},
    }  # fmt: skip
