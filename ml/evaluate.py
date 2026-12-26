"""What a model gets right and wrong. Accuracy alone would hide the rare class."""

import numpy as np


def report(y, p):
    chosen, out = p.argmax(axis=1), {"classes": {}}
    out["confusion"] = [[int(((y == a) & (chosen == b)).sum()) for b in range(3)] for a in range(3)]
    for c, name in enumerate(("low", "medium", "high")):
        hit = int(((y == c) & (chosen == c)).sum())
        said, real = int((chosen == c).sum()), int((y == c).sum())
        precision, recall = hit / said if said else 0.0, hit / real if real else 0.0
        both = precision + recall
        out["classes"][name] = {
            "precision": precision, "recall": recall, "count": real,
            "f1": 2 * precision * recall / both if both else 0.0,
            "false_positive_rate": (said - hit) / max(int((y != c).sum()), 1),
            "pr_auc": average_precision(y == c, p[:, c]),
        }  # fmt: skip
    out["macro_f1"] = float(np.mean([v["f1"] for v in out["classes"].values()]))
    out["log_loss"] = float(-np.log(np.clip(p[np.arange(len(y)), y], 1e-12, None)).mean())
    out["calibration_error"] = calibration(y, p)
    return out


def average_precision(real, score):
    """The area under precision over recall."""
    order = np.argsort(-score, kind="stable")
    hits, ranked = np.cumsum(real[order]), score[order]
    ends = np.append(np.flatnonzero(np.diff(ranked)), len(ranked) - 1)  # equal scores count at once
    precision, recall = hits[ends] / (ends + 1), hits[ends] / max(hits[-1], 1)
    return float((np.diff(np.append(0, recall)) * precision).sum())


def calibration(y, p, bins=10):
    """Of releases called 80% certain, 80% should be right. This is the average distance."""
    sure, right = p.max(axis=1), p.argmax(axis=1) == y
    place = np.minimum((sure * bins).astype(int), bins - 1)
    return float(sum(abs(sure[place == b].mean() - right[place == b].mean())
                     * (place == b).mean() for b in range(bins) if (place == b).any()))  # fmt: skip


def better(y, a, b, *, seed=0, rounds=2000):
    """How much larger the F1 of a is than that of b, with its range over resampled releases."""
    draw, found = np.random.default_rng(seed), []
    pa, pb = a.argmax(axis=1), b.argmax(axis=1)

    def f1(real, said):
        scores = []
        for c in range(3):
            hit = ((real == c) & (said == c)).sum()
            total = (real == c).sum() + (said == c).sum()
            scores.append(2 * hit / total if total else 0.0)
        return np.mean(scores)

    for _ in range(rounds):
        part = draw.integers(0, len(y), len(y))
        found.append(f1(y[part], pa[part]) - f1(y[part], pb[part]))
    low, high = np.percentile(found, [2.5, 97.5])
    return {"difference": float(f1(y, pa) - f1(y, pb)), "low": float(low), "high": float(high)}


def closer(y, a, b, *, seed=0, rounds=2000):
    """How much less a is surprised by what happened than b, with its range. Above 0 is better."""
    at = np.arange(len(y))
    gain = np.log(np.clip(a[at, y], 1e-12, None)) - np.log(np.clip(b[at, y], 1e-12, None))
    draw = np.random.default_rng(seed)
    found = [gain[draw.integers(0, len(y), len(y))].mean() for _ in range(rounds)]
    low, high = np.percentile(found, [2.5, 97.5])
    return {"difference": float(gain.mean()), "low": float(low), "high": float(high)}
