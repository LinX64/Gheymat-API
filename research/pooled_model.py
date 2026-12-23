from __future__ import annotations

import numpy as np

QUANTILES = np.array([0.1, 0.5, 0.9])
HIDDEN = 16
LEARNING_RATE = 1e-3
WEIGHT_DECAY = 1e-2
BATCH = 1024
MAX_EPOCHS = 20
SEEDS = (0, 1, 2, 3, 4)
CLIP = 5.0


def scaler(x):
    spread = x.std(axis=0)
    return x.mean(axis=0), np.where(spread > 1e-9, spread, 1.0)


def scale(x, fitted):
    mean, spread = fitted
    return np.clip((x - mean) / spread, -CLIP, CLIP)


def pinball(pred, z):
    error = z[:, None] - pred
    return float(np.maximum(QUANTILES * error, (QUANTILES - 1) * error).mean())


def start(features, hidden, rng):
    if not hidden:
        return [np.zeros((features, 3)), np.zeros(3)]
    return [rng.normal(0, 1 / np.sqrt(features), (features, hidden)), np.zeros(hidden),
            np.zeros((hidden, 3)), np.zeros(3)]


def forward(params, x):
    if len(params) == 2:
        return x, x @ params[0] + params[1]
    active = np.tanh(x @ params[0] + params[1])
    return active, active @ params[2] + params[3]


def gradients(params, x, offset, z):
    active, out = forward(params, x)
    slope = np.where(z[:, None] > offset + out, -QUANTILES, 1 - QUANTILES) / (3 * len(z))
    top = [active.T @ slope, slope.sum(axis=0)]
    if len(params) == 2:
        return top
    back = (slope @ params[2].T) * (1 - active ** 2)
    return [x.T @ back, back.sum(axis=0), *top]


def train(x, offset, z, hidden, seed, epochs, watch=None):
    rng = np.random.default_rng(seed)
    params = start(x.shape[1], hidden, rng)
    first = [np.zeros_like(p) for p in params]
    second = [np.zeros_like(p) for p in params]
    losses = [] if watch is None else [pinball(watch[1], watch[2])]
    step = 0
    for _ in range(epochs):
        order = rng.permutation(len(z))
        for low in range(0, len(z), BATCH):
            pick = order[low:low + BATCH]
            step += 1
            for i, grad in enumerate(gradients(params, x[pick], offset[pick], z[pick])):
                first[i] = 0.9 * first[i] + 0.1 * grad
                second[i] = 0.999 * second[i] + 0.001 * grad ** 2
                move = (first[i] / (1 - 0.9 ** step)) / (np.sqrt(second[i] / (1 - 0.999 ** step)) + 1e-8)
                decay = WEIGHT_DECAY * params[i] if params[i].ndim == 2 else 0.0
                params[i] = params[i] - LEARNING_RATE * (move + decay)
        if watch is not None:
            losses.append(pinball(watch[1] + forward(params, watch[0])[1], watch[2]))
    return params, losses


def predict(params, x, offset):
    return np.sort(offset + forward(params, x)[1], axis=1)


def fit_predict(train_rows, inner_rows, watch_rows, test_rows, hidden):
    x, offset, z = train_rows
    inner_fit = scaler(inner_rows[0])
    inner = (scale(inner_rows[0], inner_fit), *inner_rows[1:])
    watch = (scale(watch_rows[0], inner_fit), *watch_rows[1:])
    fitted = scaler(x)
    x, test_x = scale(x, fitted), scale(test_rows[0], fitted)
    outputs, chosen = [], []
    for seed in SEEDS if hidden else SEEDS[:1]:
        losses = train(*inner, hidden, seed, MAX_EPOCHS, watch)[1]
        epochs = int(np.argmin(losses))
        params = train(x, offset, z, hidden, seed, epochs)[0]
        outputs.append(predict(params, test_x, test_rows[1]))
        chosen.append(epochs)
    return np.mean(outputs, axis=0), chosen
