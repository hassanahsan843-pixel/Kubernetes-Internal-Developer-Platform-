"""Train the network and its baselines on releases, compare them, and keep the best.

Usage: python ml/train.py [--torch]        synthetic releases
       python ml/train.py --data FILE      real ones, from "python -m app.risk.quality"

Writes ml/report.json, or ml/report-real.json, and backend/app/risk/model.json. A model of real
releases replaces the present one only if it beats what anybody could say without a model.
--torch trains the same network again in PyTorch and compares both.
"""

import json
import sys
import time
from pathlib import Path

import network
import numpy as np
from data import CLASSES, FEATURES, TooFew, load, make, shrink, split, split_real, usual
from evaluate import better, closer, report
from sklearn.ensemble import GradientBoostingClassifier
from sklearn.linear_model import LogisticRegression

ROOT = Path(__file__).resolve().parents[1]
MODEL = ROOT / "backend/app/risk/model.json"


def by_rule(x):
    """What a person might write down: points for things known to go wrong."""
    points = (x[:, 0] > 10) * 1.0 + (x[:, 0] > 40) + (x[:, 2] > 0.3) + (x[:, 3] > 1)
    points += (x[:, 5] > 0) * 1.0 + (x[:, 9] > 1)
    high = np.clip((points - 1) / 5, 0.02, 0.96)
    medium = np.clip(1 - np.abs(points - 2.5) / 2.5, 0.02, 0.9) * (1 - high)
    return np.column_stack([1 - high - medium, medium, high])


def trees(model):
    """Every tree as lists, so the platform can follow it without any library."""
    found = []
    for stage in model.estimators_:
        row = []
        for one in stage:
            t = one.tree_
            row.append({"feature": t.feature.tolist(), "left": t.children_left.tolist(),
                        "threshold": np.round(t.threshold, 6).tolist(),
                        "right": t.children_right.tolist(),
                        "value": np.round(t.value[:, 0, 0], 6).tolist()})  # fmt: skip
        found.append(row)
    return found


def main():
    if "--data" not in sys.argv:
        return run(split(*make()), "synthetic", ROOT / "ml/report.json", MODEL)
    x, y, begun, learned, about = load(Path(sys.argv[sys.argv.index("--data") + 1]))
    name = f"{len(y)} real releases until {about['until']}, version {about['version']}"
    try:
        parts = split_real(x, y, begun, learned)
    except TooFew as error:
        sys.exit(f"Not trained. {error} The present model stays.")
    return run(parts, name, ROOT / "ml/report-real.json", MODEL, about)


def run(parts, source, report_file, model_file, about=None):
    (train_x, train_y), (valid_x, valid_y), (test_x, test_y) = parts
    real = about is not None
    a, b, c = shrink(train_x), shrink(valid_x), shrink(test_x)
    mean, spread = a.mean(axis=0), a.std(axis=0)
    a, b, c = ((part - mean) / spread for part in (a, b, c))

    small = network.start(3)
    slope = network.check(small, a[:24], train_y[:24], np.linspace(1, 2, 24), 1e-3)
    layers = network.train(a, train_y, b, valid_y)
    line = LogisticRegression(max_iter=2000).fit(a, train_y)
    boost = GradientBoostingClassifier(n_estimators=60, max_depth=3, learning_rate=0.1,
                                       random_state=0).fit(a, train_y)  # fmt: skip
    models = {
        "rule": lambda raw, z: by_rule(raw),
        "logistic": lambda raw, z: line.predict_proba(z),
        "boosting": lambda raw, z: boost.predict_proba(z),
        "network": lambda raw, z: network.forward(layers, z)[0],
    }
    count = sum(len(known) for _, known in parts)
    result = {"data": source, "gradient_check": slope, "releases": count,
              "tested_on": len(test_y), "models": {}, "network_minus": {}}  # fmt: skip
    guesses = {}
    for name, ask in models.items():
        guesses[name] = ask(test_x, c)
        begin = time.perf_counter()
        for n in range(200):
            ask(test_x[n : n + 1], c[n : n + 1])
        result["models"][name] = report(test_y, guesses[name]) | {
            "validation_loss": report(valid_y, ask(valid_x, b))["log_loss"],
            "milliseconds": (time.perf_counter() - begin) / 200 * 1000,
        }  # fmt: skip
    for name in ("rule", "logistic", "boosting"):
        result["network_minus"][name] = better(test_y, guesses["network"], guesses[name])
    # Chosen on data that the final numbers do not come from. The network has to be better than
    # every simpler model beyond chance. Otherwise the simpler one with the best guesses is used.
    simple = ("rule", "logistic", "boosting")
    trial = {name: ask(valid_x, b) for name, ask in models.items()}
    result["chosen_by"] = {name: better(valid_y, trial["network"], trial[name]) for name in simple}
    best = min(simple, key=lambda name: result["models"][name]["validation_loss"])
    if all(seen["low"] > 0 for seen in result["chosen_by"].values()):
        best = "network"
    if real and best == "rule":  # the platform calculates models only
        best = min(simple[1:], key=lambda name: result["models"][name]["validation_loss"])
    result["served"] = best
    often = np.bincount(train_y, minlength=3) / len(train_y)
    result["than_no_model"] = closer(valid_y, trial[best], np.tile(often, (len(valid_y), 1)))
    if real:
        result["dataset"] = about
        result["replaces"] = result["than_no_model"]["low"] > 0
    if "--torch" in sys.argv:
        result["pytorch"] = in_torch(layers, a, train_y, b, valid_y, c, test_y)
    report_file.write_text(json.dumps(result, indent=2) + "\n", "utf-8")
    if real and not result["replaces"]:
        print("The new model is not surely better than no model, so the present one stays.")
        return result

    held = {"kind": best, "trained_on": source, "usual": usual(train_x),
            "features": FEATURES, "classes": CLASSES,
            "mean": np.round(mean, 6).tolist(), "spread": np.round(spread, 6).tolist()}  # fmt: skip
    if best == "network":
        held["layers"] = [[np.round(w, 6).tolist(), np.round(v, 6).tolist()] for w, v in layers]
    elif best == "logistic":
        held["layers"] = [[np.round(line.coef_.T, 6).tolist(),
                           np.round(line.intercept_, 6).tolist()]]  # fmt: skip
    elif best == "boosting":
        held |= {"trees": trees(boost), "rate": boost.learning_rate,
                 "first": np.log(boost.init_.class_prior_).tolist()}  # fmt: skip
    examples = [0, 1, 2, 3, 4]
    held["examples"] = [{"features": test_x[n].tolist(), "expected": guesses[best][n].tolist()}
                        for n in examples]  # fmt: skip
    model_file.parent.mkdir(exist_ok=True)
    model_file.write_text(json.dumps(held, separators=(",", ":")) + "\n", "utf-8")
    for name, seen in result["models"].items():
        high = seen["classes"]["high"]
        print(f"{name:9} F1 {seen['macro_f1']:.3f}  high: recall {high['recall']:.2f} precision "
              f"{high['precision']:.2f} PR-AUC {high['pr_auc']:.2f}  calibration "
              f"{seen['calibration_error']:.3f}")  # fmt: skip
    print(f"gradient check {slope:.1e}  served: {best}  {result.get('pytorch', '')}")
    return result


def in_torch(layers, a, train_y, b, valid_y, c, test_y):
    """The same start and one large step by hand and in PyTorch, then a full training there."""
    import torch
    from torch import nn

    def build(values):
        parts = []
        for w, v in values:
            one = nn.Linear(*w.shape, dtype=torch.float64)
            with torch.no_grad():
                one.weight.copy_(torch.tensor(w.T))
                one.bias.copy_(torch.tensor(v))
            parts += [one, nn.ReLU()]
        return nn.Sequential(*parts[:-1])

    ours = network.start(5)
    net, tx, ty = build(ours), torch.tensor(a[:256]), torch.tensor(train_y[:256])
    nn.functional.cross_entropy(net(tx), ty).backward()
    linear = [m for m in net if isinstance(m, nn.Linear)]
    apart = max(float(np.abs(g - m.weight.grad.numpy().T).max())
                for (g, _), m in zip(network.backward(ours, a[:256], train_y[:256]), linear,
                                     strict=True))  # fmt: skip
    torch.manual_seed(0)
    net = build(network.start(0))
    step = torch.optim.Adam(net.parameters(), lr=1e-3, weight_decay=1e-4)
    best, kept, waited = np.inf, None, 0
    draw = np.random.default_rng(0)
    for _ in range(200):
        order = draw.permutation(len(train_y))
        for begin in range(0, len(order), 64):
            part = order[begin : begin + 64]
            step.zero_grad()
            nn.functional.cross_entropy(net(torch.tensor(a[part])),
                                        torch.tensor(train_y[part])).backward()  # fmt: skip
            step.step()
        with torch.no_grad():
            now = float(nn.functional.cross_entropy(net(torch.tensor(b)), torch.tensor(valid_y)))
        if now < best - 1e-5:
            best, waited = now, 0
            kept = {k: v.clone() for k, v in net.state_dict().items()}
        elif (waited := waited + 1) >= 20:
            break
    net.load_state_dict(kept)
    with torch.no_grad():
        p = torch.softmax(net(torch.tensor(c)), 1).numpy()
    return {"largest_gradient_difference": apart, "macro_f1": report(test_y, p)["macro_f1"]}


if __name__ == "__main__":
    main()
