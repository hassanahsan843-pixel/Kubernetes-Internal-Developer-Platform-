"""How good the estimates were, once it is known what really happened.

Nothing here changes a release. It answers one question: may anybody believe the model yet?
"""

import json
import math
import sys
from bisect import bisect_left
from collections import Counter
from hashlib import sha256

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import get_engine
from app.deployments.models import Deployment, ServiceEnvironment
from app.risk import model
from app.risk.models import Prediction

NEEDED = 300  # outcomes, before a model can be trained and judged on them
NEEDED_EACH = 50  # of low, medium and high
RECENT = 50  # values of an input, before anybody can say that it changed
CHANGED = 0.25  # the usual limit for the index below


def drift(usual: dict, values: list[float]) -> float:
    """The population stability index: 0 is the same as in training, above 0.25 is different."""
    places = Counter(bisect_left(usual["edges"], value) for value in values)
    total = 0.0
    for n, share in enumerate(usual["share"]):
        now, before = max(places[n] / len(values), 1e-3), max(share, 1e-3)
        total += (now - before) * math.log(now / before)
    return total


def calibration(pairs: list[tuple[float, bool]]) -> float | None:
    """Of estimates called 80% certain, 80% should be right. This is the average distance."""
    if not pairs:
        return None
    groups: dict[int, list] = {}
    for sure, right in pairs:
        groups.setdefault(min(int(sure * 10), 9), []).append((sure, right))
    return sum(abs(sum(s - r for s, r in group)) for group in groups.values()) / len(pairs)


def known(where=()):
    """Releases whose outcome is known, the oldest first. Tests say nothing about real ones."""
    return (
        select(Prediction, Deployment)
        .join(Deployment, Deployment.id == Prediction.deployment_id)
        .join(ServiceEnvironment, ServiceEnvironment.id == Deployment.service_environment_id)
        .where(Deployment.test.is_(False), Prediction.actual_outcome.is_not(None), *where)
        .order_by(Deployment.created_at, Deployment.id)
    )  # fmt: skip


def export(session: Session, out=sys.stdout) -> str:
    """One line for each release, for ml/train.py --data. No names of people or services."""
    seen, count = sha256(), 0
    for prediction, deployment in session.execute(known()):
        line = json.dumps({
            "at": deployment.created_at.isoformat(), "ended": deployment.finished_at.isoformat(),
            "features": prediction.features, "outcome": prediction.actual_outcome,
            "guess": prediction.probabilities, "model": prediction.model_version,
        }, sort_keys=True) + "\n"  # fmt: skip
        seen.update(line.encode())
        out.write(line)
        count += 1
    return f"{count} releases, version {seen.hexdigest()[:12]}"


def enough(outcomes: Counter) -> bool:
    return outcomes.total() >= NEEDED and all(
        outcomes[name] >= NEEDED_EACH for name in model.held()[0]["classes"])  # fmt: skip


if __name__ == "__main__":
    import app.models  # noqa: F401

    with Session(get_engine()) as database:
        print(export(database), file=sys.stderr)
