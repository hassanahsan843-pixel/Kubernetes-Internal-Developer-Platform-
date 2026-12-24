"""Runs the model that ml/train.py wrote. It needs no library, because the model is small."""

import json
import math
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

FILE = Path(__file__).with_name("model.json")
COUNTS = (0, 3, 4, 5, 7, 9)  # the same columns as shrink() in ml/data.py


@lru_cache
def held() -> tuple[dict, str]:
    content = FILE.read_bytes()
    return json.loads(content), sha256(content.replace(b"\r\n", b"\n")).hexdigest()[:12]


def _softmax(values: list[float]) -> list[float]:
    top = max(values)
    powers = [math.exp(v - top) for v in values]
    return [p / sum(powers) for p in powers]


def _through(tree: dict, x: list[float]) -> float:
    at = 0
    while tree["left"][at] != -1:
        smaller = x[tree["feature"][at]] <= tree["threshold"][at]
        at = tree["left" if smaller else "right"][at]
    return tree["value"][at]


def predict(features: list[float]) -> list[float]:
    """Probabilities of low, medium and high risk."""
    model, _ = held()
    x = [math.log1p(v) if n in COUNTS else v for n, v in enumerate(features)]
    x = [(v - m) / s for v, m, s in zip(x, model["mean"], model["spread"], strict=True)]
    if "trees" in model:
        scores = list(model["first"])
        for stage in model["trees"]:
            scores = [s + model["rate"] * _through(t, x)
                      for s, t in zip(scores, stage, strict=True)]  # fmt: skip
        return _softmax(scores)
    for number, (weights, bias) in enumerate(model["layers"]):
        x = [sum(v * w for v, w in zip(x, column, strict=True)) + b
             for column, b in zip(zip(*weights, strict=True), bias, strict=True)]  # fmt: skip
        if number < len(model["layers"]) - 1:
            x = [max(v, 0) for v in x]
    return _softmax(x)
