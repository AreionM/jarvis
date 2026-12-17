"""Training for the small wake-word heads, in plain numpy (no extra dependencies).

A head is a tiny dense network over one window of openWakeWord features
(16 frames x 96 numbers). The same code trains:
- the bare "Jarvis" detector shipped with Jarvis (trained on synthetic voices);
- your personal voice check, from clips you record (`jarvis wake train`).
"""

from __future__ import annotations

import numpy as np

from .wake import Head


def train_head(X: np.ndarray, y: np.ndarray, hidden: int = 32, epochs: int = 60, lr: float = 3e-3,
               weight_decay: float = 1e-3, pos_weight: float = 1.0, seed: int = 0,
               dropout: float = 0.2, init: Head | None = None) -> Head:
    """X: (n, 16, 96) or (n, 1536) features; y: 0/1. Returns a Head (mean/std baked in).
    init: start from this head's weights and normalisation (fine-tuning on your own voice)."""
    rng = np.random.default_rng(seed)
    X = X.reshape(len(X), -1).astype(np.float32)
    y = y.astype(np.float32)
    if init is not None:
        mean, std = init.mean, init.std
    else:
        mean = X.mean(axis=0)
        std = X.std(axis=0) + 1e-3
    Z = (X - mean) / std
    d = Z.shape[1]
    if init is not None:
        (W0, b0), (W1, b1) = (tuple(a.copy() for a in layer) for layer in init.layers)
    else:
        W0 = (rng.normal(0, 1, (d, hidden)) * np.sqrt(2 / d)).astype(np.float32)
        b0 = np.zeros(hidden, np.float32)
        W1 = (rng.normal(0, 1, (hidden, 1)) * np.sqrt(1 / hidden)).astype(np.float32)
        b1 = np.zeros(1, np.float32)
    params = [W0, b0, W1, b1]
    m = [np.zeros_like(p) for p in params]
    v = [np.zeros_like(p) for p in params]
    step = 0
    batch = 256
    sample_w = np.where(y == 1, pos_weight, 1.0).astype(np.float32)
    for _ in range(epochs):
        order = rng.permutation(len(Z))
        for i in range(0, len(Z), batch):
            idx = order[i:i + batch]
            xb, yb, wb = Z[idx], y[idx], sample_w[idx]
            h = np.maximum(xb @ params[0] + params[1], 0)
            mask = (rng.random(h.shape) > dropout).astype(np.float32) / (1 - dropout)
            hd = h * mask
            logit = (hd @ params[2] + params[3])[:, 0]
            p = 1 / (1 + np.exp(-logit))
            g = ((p - yb) * wb / len(idx))[:, None]
            gW1 = hd.T @ g + weight_decay * params[2]
            gb1 = g.sum(axis=0)
            gh = (g @ params[2].T) * mask * (h > 0)
            gW0 = xb.T @ gh + weight_decay * params[0]
            gb0 = gh.sum(axis=0)
            step += 1
            for k, grad in enumerate([gW0, gb0, gW1, gb1]):
                m[k] = 0.9 * m[k] + 0.1 * grad
                v[k] = 0.999 * v[k] + 0.001 * grad * grad
                mh = m[k] / (1 - 0.9 ** step)
                vh = v[k] / (1 - 0.999 ** step)
                params[k] -= (lr * mh / (np.sqrt(vh) + 1e-8)).astype(np.float32)
    return Head(mean, std, [(params[0], params[1]), (params[2], params[3])])


def predict(head: Head, X: np.ndarray) -> np.ndarray:
    """Vectorised scores for (n, 16, 96) features."""
    Z = (X.reshape(len(X), -1).astype(np.float32) - head.mean) / head.std
    for i, (w, b) in enumerate(head.layers):
        Z = Z @ w + b
        if i < len(head.layers) - 1:
            Z = np.maximum(Z, 0)
    return 1 / (1 + np.exp(-Z[:, 0]))
