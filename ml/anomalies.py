"""Two ways to notice unusual behaviour, compared on SYNTHETIC traffic with injected faults.

Usage: python ml/anomalies.py     writes ml/anomalies.json

  season        how far is a value from what is normal at this hour of the week?
  forest        an Isolation Forest on the values, the hour and the last change
  forest+season an Isolation Forest on the distances that "season" uses

All learn from three weeks. Their limits are set on a fourth week without faults, so that each
may raise the same share of its values. Only this makes it fair. The faults come after that.

A forest gives a value far outside of everything it saw the same score as the largest value it
saw. That is why it has trouble with one single metric that goes very wrong.
"""

import json
from pathlib import Path

import numpy as np
from sklearn.ensemble import IsolationForest

STEPS = 12  # values per hour
WEEK = 7 * 24 * STEPS
FAULTS = ("errors", "latency", "traffic lost", "memory leak")
LIMITS = (0.001, 0.01, 0.05)  # share of the values of a quiet week that may pass the limit
KEEP = 3  # so many values in a row make an alarm


def traffic(weeks, seed):
    """Requests per second, share of errors, seconds to answer, share of memory."""
    draw, t = np.random.default_rng(seed), np.arange(weeks * WEEK)
    hour, day = t / STEPS % 24, t // (24 * STEPS) % 7
    load = (40 + 30 * np.sin((hour - 9) / 24 * 2 * np.pi)) * np.where(day > 4, 0.5, 1)
    load = load * draw.lognormal(0, 0.08, len(t))
    errors = draw.binomial(np.maximum(load * 300, 1).astype(int), 0.002) / (load * 300)
    seconds = (0.08 + load / 1500) * draw.lognormal(0, 0.1, len(t))
    memory = (0.4 + load / 500 + draw.normal(0, 0.01, len(t))).clip(0, 1)
    return np.column_stack([load, errors, seconds, memory])


def inject(x, seed, count=80):
    """Faults of half an hour to three hours, some of them weak. Returns where they are."""
    draw, x = np.random.default_rng(seed), x.copy()
    places = []
    room = len(x) // count
    for n in range(count):
        length = int(draw.integers(STEPS // 2, 3 * STEPS))
        begin = n * room + int(draw.integers(STEPS, room - length - STEPS))
        part, kind, force = slice(begin, begin + length), n % 4, draw.uniform(0.2, 1)
        if kind == 0:
            x[part, 1] += 0.05 * force
        elif kind == 1:
            x[part, 2] *= 1 + 2 * force
        elif kind == 2:
            x[part, 0] *= 1 - 0.9 * force
        else:
            x[part, 3] = (x[part, 3] + np.linspace(0, 0.4 * force, length)).clip(0, 1)
        places.append((begin, begin + length, kind))
    return x, places


def distances(train):
    """From the median of the same hour of the week, measured in usual distances."""
    hours = np.arange(len(train)) // STEPS % (7 * 24)
    middle = np.array([np.median(train[hours == h], axis=0) for h in range(7 * 24)])
    usual = np.array([np.median(np.abs(train[hours == h] - middle[h]), axis=0)
                      for h in range(7 * 24)])  # fmt: skip
    usual = np.maximum(usual, np.median(usual, axis=0) / 2)

    def of(x):
        at = np.arange(len(x)) // STEPS % (7 * 24)
        return (x - middle[at]) / usual[at]

    return of


def season(train):
    of = distances(train)
    return lambda x: np.abs(of(x)).max(axis=1)


def forest_season(train):
    of = distances(train)
    model = IsolationForest(n_estimators=200, random_state=0).fit(of(train))
    return lambda x: -model.score_samples(of(x))


def forest(train):
    def columns(x):
        turn = np.arange(len(x)) / STEPS % 24 / 24 * 2 * np.pi
        weekend = np.arange(len(x)) // (24 * STEPS) % 7 > 4
        return np.column_stack([x, np.sin(turn), np.cos(turn), weekend,
                                np.diff(x, axis=0, prepend=x[:1])])  # fmt: skip

    model = IsolationForest(n_estimators=200, random_state=0).fit(columns(train))
    return lambda x: -model.score_samples(columns(x))


def alarms(score, limit):
    """Where the limit was passed several times in a row."""
    above = score > limit
    kept = above.copy()
    for n in range(1, KEEP):
        kept &= np.concatenate([np.zeros(n, bool), above[:-n]])
    return kept


def judge(raised, places):
    truth = np.zeros(len(raised), bool)
    found, waits, kinds = 0, [], {name: [0, 0] for name in FAULTS}
    for begin, end, kind in places:
        truth[begin : end + KEEP] = True
        hit = np.flatnonzero(raised[begin : end + KEEP])
        kinds[FAULTS[kind]][1] += 1
        if len(hit):
            found += 1
            kinds[FAULTS[kind]][0] += 1
            waits.append(int(hit[0]) * 60 // STEPS)
    first = raised & ~np.concatenate([[False], raised[:-1]])
    wrong = int((first & ~truth).sum())
    return {"found": found, "faults": len(places), "recall": found / len(places),
            "false_alarms_per_week": wrong / (len(raised) / WEEK),
            "precision": found / (found + wrong) if found + wrong else 0.0,
            "median_minutes": float(np.median(waits)) if waits else None,
            "by_kind": {k: f"{a} of {b}" for k, (a, b) in kinds.items()}}  # fmt: skip


def main():
    train, quiet = traffic(3, 1), traffic(1, 2)
    live, places = inject(traffic(4, 3), 4)
    result = {"data": "synthetic"}
    ways = {"season": season, "forest": forest, "forest+season": forest_season}
    for name, learn in ways.items():
        score = learn(train)
        calm, busy = score(quiet), score(live)
        result[name] = {str(share): judge(alarms(busy, np.quantile(calm, 1 - share)), places)
                        for share in LIMITS}  # fmt: skip
        for share, seen in result[name].items():
            print(f"{name:14} {share:6} found {seen['found']} of {seen['faults']}, false alarms "
                  f"per week {seen['false_alarms_per_week']:.1f}, precision "
                  f"{seen['precision']:.2f}, minutes {seen['median_minutes']}")  # fmt: skip
    Path(__file__).with_name("anomalies.json").write_text(json.dumps(result, indent=2) + "\n",
                                                          "utf-8")  # fmt: skip


if __name__ == "__main__":
    main()
