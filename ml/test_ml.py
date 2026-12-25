"""python -m pytest ml     needs the packages of ml/requirements.txt"""

import json
from pathlib import Path

import anomalies
import network
import numpy as np
import pytest
from data import make, shrink, split
from evaluate import better, report

HERE = Path(__file__).parent


@pytest.mark.parametrize("seed", range(4))
@pytest.mark.parametrize("weighted", [False, True])
def test_the_gradients_are_the_measured_slopes(seed, weighted):
    draw = np.random.default_rng(seed)
    x, y = draw.normal(size=(12, 10)), draw.integers(0, 3, 12)
    weights = draw.uniform(0.5, 2, 12) if weighted else None
    assert network.check(network.start(seed), x, y, weights, decay=1e-2) < 1e-6


def test_the_check_notices_a_wrong_gradient(monkeypatch):
    draw = np.random.default_rng(0)
    x, y = draw.normal(size=(12, 10)), draw.integers(0, 3, 12)
    right = network.backward

    def wrong(*given):
        found = right(*given)
        return [(found[0][0] * 1.01, found[0][1]), *found[1:]]

    monkeypatch.setattr(network, "backward", wrong)
    assert network.check(network.start(0), x, y) > 1e-3


def test_the_network_can_learn():
    x = np.random.default_rng(1).normal(size=(600, 10))
    y = (x[:, 0] * x[:, 1] > 0).astype(int)  # no straight line separates these
    layers = network.train(x[:400], y[:400], x[400:], y[400:])
    assert (network.forward(layers, x[400:])[0].argmax(axis=1) == y[400:]).mean() > 0.8


def test_the_split_never_looks_into_the_future():
    x = np.arange(100)
    parts = split(x, x)
    assert [len(a) for a, _ in parts] == [60, 20, 20]
    assert parts[0][0].max() < parts[1][0].min() and parts[1][0].max() < parts[2][0].min()


def test_the_measures_by_hand():
    y = np.array([0, 0, 1, 2])
    p = np.array([[0.8, 0.1, 0.1], [0.2, 0.7, 0.1], [0.1, 0.8, 0.1], [0.1, 0.1, 0.8]])
    seen = report(y, p)
    assert seen["confusion"] == [[1, 1, 0], [0, 1, 0], [0, 0, 1]]
    low, medium = seen["classes"]["low"], seen["classes"]["medium"]
    assert (low["precision"], low["recall"]) == (1, 0.5)
    assert (medium["precision"], medium["recall"]) == (0.5, 1)
    assert medium["false_positive_rate"] == pytest.approx(1 / 3)
    assert seen["macro_f1"] == pytest.approx((2 / 3 + 2 / 3 + 1) / 3)


def test_a_model_is_not_better_than_itself():
    y = np.random.default_rng(0).integers(0, 3, 200)
    p = np.random.default_rng(1).dirichlet([1, 1, 1], 200)
    seen = better(y, p, p)
    assert seen["difference"] == seen["low"] == seen["high"] == 0


def test_the_served_model_was_chosen_by_the_rule():
    seen = json.loads((HERE / "report.json").read_text("utf-8"))
    held = json.loads((HERE.parent / "backend/app/risk/model.json").read_text("utf-8"))
    assert seen["data"] == held["trained_on"] == "synthetic"
    assert held["kind"] == seen["served"]
    beaten = all(one["low"] > 0 for one in seen["chosen_by"].values())
    assert (seen["served"] == "network") == beaten


def test_logarithms_only_where_values_spread():
    x, _ = make(50)
    assert np.array_equal(shrink(x)[:, [1, 2, 6, 8]], x[:, [1, 2, 6, 8]])
    assert np.allclose(shrink(x)[:, 0], np.log1p(x[:, 0]))


def test_an_alarm_needs_several_values_in_a_row():
    score = np.array([0, 9, 0, 9, 9, 9, 9, 0])
    assert anomalies.alarms(score, 5).tolist() == [False] * 5 + [True, True, False]


def test_alarms_are_judged_by_the_injected_faults():
    raised = np.zeros(anomalies.WEEK, bool)
    raised[[105, 106, 500]] = True  # one fault found after 25 minutes, one false alarm
    seen = anomalies.judge(raised, [(100, 120, 0), (300, 320, 1)])
    assert (seen["found"], seen["false_alarms_per_week"], seen["median_minutes"]) == (1, 1, 25)
    assert seen["precision"] == 0.5
