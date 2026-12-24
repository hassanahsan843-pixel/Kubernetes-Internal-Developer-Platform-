"""SYNTHETIC deployments. They prove that the pipeline works and nothing about real releases.

The rules below are invented. A model that finds them has learned this file, not the world.
"""

import numpy as np

FEATURES = (
    "changed_files", "modified_services", "failure_rate", "test_failures", "changed_lines",
    "dependency_changes", "rollback_rate", "build_seconds", "memory_share", "incidents",
)  # fmt: skip
CLASSES = ("low", "medium", "high")


def make(count=6000, seed=7):
    """In the order of time. Halfway through, teams get a little better, as in real life."""
    draw = np.random.default_rng(seed)
    skill = draw.beta(2, 6, 60)  # how often a service fails, for 60 services
    service = draw.integers(0, 60, count)
    files = np.round(draw.lognormal(1.6, 1.0, count)).clip(1, 400)
    lines = np.round(files * draw.lognormal(2.6, 0.8, count)).clip(1, 20_000)
    x = np.column_stack([
        files,
        1 + draw.poisson(0.2, count),
        (skill[service] + draw.normal(0, 0.05, count)).clip(0, 1),
        draw.poisson(0.3 + 2 * skill[service]),
        lines,
        draw.poisson(0.4, count),
        (0.6 * skill[service] + draw.normal(0, 0.04, count)).clip(0, 1),
        draw.lognormal(4.8, 0.35, count),
        draw.beta(4, 5, count),
        draw.poisson(3 * skill[service]),
    ])  # fmt: skip
    later = np.arange(count) > count / 2
    pressure = (
        0.7 * np.log1p(files) + 0.25 * np.log1p(lines) + 3.5 * x[:, 2] + 0.5 * x[:, 3]
        + 0.5 * x[:, 5] + 2.0 * x[:, 6] + 0.25 * x[:, 9] + 0.3 * (x[:, 1] - 1)
        # Together two things are worse than each alone, which a straight line cannot say.
        + 2.5 * ((x[:, 8] > 0.7) & (x[:, 5] > 0)) + 1.2 * ((files > 20) & (x[:, 3] > 1))
        - 0.4 * later + draw.logistic(0, 0.9, count)
    )  # fmt: skip
    y = np.digitize(pressure, [5.6, 7.4])
    return x, y


def split(x, y):
    """By time. Shuffling would let the model look into the future."""
    a, b = int(len(y) * 0.6), int(len(y) * 0.8)
    return (x[:a], y[:a]), (x[a:b], y[a:b]), (x[b:], y[b:])


def shrink(x):
    """Counts and durations spread over many sizes. Their logarithms do not."""
    x = np.array(x, float)
    for column in (0, 3, 4, 5, 7, 9):
        x[:, column] = np.log1p(x[:, column])
    return x
