"""A small neural network, 10 -> 32 -> 16 -> 3, with both passes written by hand.

ReLU in the hidden layers, softmax at the end, cross-entropy as the loss.
"""

import numpy as np

SIZES = (10, 32, 16, 3)


def start(seed=0, sizes=SIZES):
    """He initialisation, which keeps the size of the values steady through ReLU layers."""
    draw = np.random.default_rng(seed)
    return [
        (draw.normal(0, np.sqrt(2 / before), (before, after)), np.zeros(after))
        for before, after in zip(sizes, sizes[1:], strict=False)
    ]


def softmax(z):
    z = z - z.max(axis=1, keepdims=True)  # the same result, without overflow
    e = np.exp(z)
    return e / e.sum(axis=1, keepdims=True)


def forward(layers, x):
    """Probabilities, and what every layer received, which the way back needs."""
    received = []
    for number, (w, b) in enumerate(layers):
        received.append(x)
        z = x @ w + b
        x = softmax(z) if number == len(layers) - 1 else np.maximum(z, 0)
    return x, received


def loss(layers, x, y, weights=None, decay=0.0):
    p, _ = forward(layers, x)
    each = -np.log(np.clip(p[np.arange(len(y)), y], 1e-12, None))
    share = np.full(len(y), 1 / len(y)) if weights is None else weights / weights.sum()
    return float(each @ share) + decay / 2 * sum(float((w**2).sum()) for w, _ in layers)


def backward(layers, x, y, weights=None, decay=0.0):
    """How the loss changes with every weight, by the chain rule, from the last layer back."""
    p, received = forward(layers, x)
    share = np.full(len(y), 1 / len(y)) if weights is None else weights / weights.sum()
    delta = p.copy()
    delta[np.arange(len(y)), y] -= 1  # softmax and cross-entropy together: p - y
    delta *= share[:, None]
    found = []
    for number in reversed(range(len(layers))):
        w, _ = layers[number]
        found.append((received[number].T @ delta + decay * w, delta.sum(axis=0)))
        if number:
            # What a layer received is the output of the ReLU before it: zero where it was off.
            delta = (delta @ w.T) * (received[number] > 0)
    return found[::-1]


def check(layers, x, y, weights=None, decay=0.0, step=1e-6):
    """The largest relative difference between the gradients and measured slopes."""
    worst = 0.0
    for (w, b), (dw, db) in zip(layers, backward(layers, x, y, weights, decay), strict=True):
        for values, given in ((w, dw), (b, db)):
            measured = np.zeros_like(values)
            for at in np.ndindex(values.shape):
                kept = values[at]
                values[at] = kept + step
                above = loss(layers, x, y, weights, decay)
                values[at] = kept - step
                below = loss(layers, x, y, weights, decay)
                values[at] = kept
                measured[at] = (above - below) / (2 * step)
            size = np.linalg.norm(given) + np.linalg.norm(measured)
            if size > 1e-10:
                worst = max(worst, np.linalg.norm(given - measured) / size)
    return worst


def train(x, y, valid_x, valid_y, *, seed=0, epochs=200, batch=64, rate=1e-3, decay=1e-4,
          patience=20):  # fmt: skip
    """Adam, stopped when the loss on data it does not learn from no longer falls."""
    draw, layers = np.random.default_rng(seed), start(seed)
    first = [tuple(np.zeros_like(v) for v in pair) for pair in layers]
    second = [tuple(np.zeros_like(v) for v in pair) for pair in layers]
    best, kept, waited, t = np.inf, layers, 0, 0
    for _ in range(epochs):
        order = draw.permutation(len(y))
        for begin in range(0, len(y), batch):
            part = order[begin : begin + batch]
            slopes = backward(layers, x[part], y[part], decay=decay)
            t += 1
            fresh = []
            for n, pair in enumerate(layers):
                made = []
                for k, value in enumerate(pair):
                    m = 0.9 * first[n][k] + 0.1 * slopes[n][k]
                    v = 0.999 * second[n][k] + 0.001 * slopes[n][k] ** 2
                    first[n] = (m, first[n][1]) if k == 0 else (first[n][0], m)
                    second[n] = (v, second[n][1]) if k == 0 else (second[n][0], v)
                    made.append(value - rate * (m / (1 - 0.9**t))
                                / (np.sqrt(v / (1 - 0.999**t)) + 1e-8))  # fmt: skip
                fresh.append(tuple(made))
            layers = fresh
        now = loss(layers, valid_x, valid_y)
        if now < best - 1e-5:
            best, kept, waited = now, layers, 0
        elif (waited := waited + 1) >= patience:
            break
    return kept
