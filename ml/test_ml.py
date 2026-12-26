"""python -m pytest ml     needs the packages of ml/requirements.txt"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import anomalies
import network
import numpy as np
import pytest
import train
from data import CLASSES, FEATURES, TooFew, load, make, shrink, split, split_real, usual
from evaluate import better, closer, report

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


# --- Real releases ---


def written(folder, count, known=None):
    """The file that the platform exports, one release every hour."""
    x, y = make(count)
    y = y if known is None else known(y)
    start, lines = datetime(2026, 1, 1, tzinfo=UTC), []
    for n, (row, outcome) in enumerate(zip(x, y, strict=True)):
        at = start + timedelta(hours=n)
        lines.append(json.dumps({
            "at": at.isoformat(), "ended": (at + timedelta(minutes=5)).isoformat(),
            "features": dict(zip(FEATURES, row.tolist(), strict=True)),
            "outcome": CLASSES[outcome]}))  # fmt: skip
    file = folder / "releases.jsonl"
    file.write_text("\n".join(lines) + "\n", "utf-8")
    return file


def test_nothing_is_learned_from_an_outcome_that_was_not_known_yet(tmp_path):
    x, y, begun, learned, about = load(written(tmp_path, 1500))
    parts = split_real(x, y, begun, learned)
    # One release every hour, and each outcome is known 24 hours and 5 minutes later.
    assert [len(known) for _, known in parts] == [900 - 24, 300 - 24, 300]
    assert about["releases"] == 1500 and about["left_out"] == 0


def test_releases_with_unknown_inputs_are_left_out_and_counted(tmp_path):
    file = written(tmp_path, 200)
    lines = file.read_text("utf-8").splitlines()
    first = json.loads(lines[0])
    first["features"]["changed_files"] = None
    file.write_text("\n".join([json.dumps(first), *lines[1:]]) + "\n", "utf-8")
    x, _, _, _, about = load(file)
    assert len(x) == 199 and about["left_out"] == 1


def test_too_few_releases_train_nothing(tmp_path):
    x, y, begun, learned, _ = load(written(tmp_path, 60))
    with pytest.raises(TooFew, match="At least 10"):
        split_real(x, y, begun, learned)


def test_real_releases_replace_the_model_only_if_it_learned_something(tmp_path):
    def trained(file):
        *data, about = load(file)
        model = tmp_path / "model.json"
        model.unlink(missing_ok=True)
        seen = train.run(split_real(*data), "real", tmp_path / "report.json", model, about)
        return seen, model

    seen, model = trained(written(tmp_path, 1500))
    held = json.loads(model.read_text("utf-8"))
    assert seen["replaces"] and held["trained_on"] == "real" and held["kind"] != "rule"
    # Outcomes that have nothing to do with the inputs teach nothing.
    seen, model = trained(written(tmp_path, 1500, np.random.default_rng(3).permutation))
    assert not seen["replaces"] and not model.exists()


def test_what_was_usual_adds_up():
    x, _ = make(500)
    for one in usual(x).values():
        assert sum(one["share"]) == pytest.approx(1, abs=1e-4)
        assert len(one["share"]) == len(one["edges"]) + 1


def test_closer_by_hand():
    y = np.array([0, 0])
    seen = closer(y, np.array([[0.8, 0.1, 0.1]] * 2), np.array([[0.4, 0.3, 0.3]] * 2))
    assert seen["difference"] == pytest.approx(np.log(2))
