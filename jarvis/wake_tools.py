"""`jarvis wake bench | train`: measure the wake word on your clips and train the personal voice check."""

from __future__ import annotations

import zlib

import numpy as np

from .clips import CLIPS_DIR, Clip, load_manifest, read_wav
from .config import Config
from .replay import format_report as _format_report
from .replay import frames_of, replay_clips
from .wake import VERIFIER_PATH, Head, from_config
from .wake_train import predict, train_head

MIN_POSITIVES = 20
MIN_RECALL = 0.95  # held-out share of your wake clips the voice check must keep


def run_bench(cfg: Config, out=print) -> int:
    clips = load_manifest()
    if not clips:
        out(f"No clips in {CLIPS_DIR}. Record some with `uv run jarvis clips record`.")
        return 1
    out(f"Replaying {len(clips)} clips through the wake word (settings from config.toml)...")
    results = replay_clips(cfg, clips, progress=lambda i, n: None)
    out(_format_report(results, cfg))
    return 0


def fire_windows(cfg: Config, clip: Clip, audio: np.ndarray, gains_db: tuple[float, ...] = (0.0,),
                 noise_db: tuple[float | None, ...] = (None,),
                 floor: float = 0.05) -> list[np.ndarray]:
    """Feature windows at the peak of each detector that scores above `floor`: what the voice check sees."""
    wake = from_config(cfg.wake, cooldown_s=0)
    wake.verifier = None  # we want every candidate, not only ones that already pass
    rng = np.random.default_rng(zlib.crc32(clip.file.encode()))
    windows: list[np.ndarray] = []
    for gain in gains_db:
        for noise in noise_db:
            a = audio.astype(np.float64) * 10 ** (gain / 20)
            if noise is not None:
                sig = np.sqrt(np.mean(a**2)) + 1e-9
                a = a + rng.normal(0, sig / 10 ** (noise / 20), len(a))
            a = np.clip(a, -32768, 32767).astype(np.int16)
            wake.reset()
            best, feat = 0.0, None
            for frame in frames_of(a):
                s = max(wake.scores(frame).values())
                if s > best:
                    best, feat = s, wake.features().copy()
            if feat is not None and best >= floor:
                windows.append(feat)
    return windows


def train_verifier(cfg: Config, out=print) -> int:
    clips = load_manifest()
    pos_clips = [c for c in clips if c.wakes]
    neg_clips = [c for c in clips if not c.wakes]
    if len(pos_clips) < MIN_POSITIVES:
        out(f"Need at least {MIN_POSITIVES} wake clips of your voice; found {len(pos_clips)}. "
            "Run `uv run jarvis clips record`.")
        return 1
    out(f"Reading {len(pos_clips)} wake clips and {len(neg_clips)} other clips...")
    gains: tuple[float, ...] = (-6.0, 0.0, 6.0)
    noises: tuple[float | None, ...] = (None, 25.0, 12.0)
    pos = [(i, w) for i, c in enumerate(pos_clips)
           for w in fire_windows(cfg, c, read_wav(c.path()), gains, noises)]
    neg = [(i, w) for i, c in enumerate(neg_clips) for w in fire_windows(cfg, c, read_wav(c.path()))]
    if len(pos) < MIN_POSITIVES:
        out("Your wake clips barely woke the detector, so there's nothing to learn from. Run `jarvis wake bench`.")
        return 1
    # Clips that never score above the floor can't fire in real use, so they need no voice check.
    out(f"Training windows: {len(pos)} of you, {len(neg)} from other clips.")

    # Held-out check: train on 4/5 of the clips, test on the rest.
    rng = np.random.default_rng(0)
    fold_of = rng.integers(0, 5, len(pos_clips))
    X = np.array([w for _, w in pos] + [w for _, w in neg])
    y = np.array([1] * len(pos) + [0] * len(neg))
    owner = np.array([fold_of[i] for i, _ in pos] + [rng.integers(0, 5) for _ in neg])
    test = owner == 0
    if test.sum() == 0 or (y[test] == 1).sum() == 0:
        test = np.zeros(len(y), bool)
    if test.any():
        head = train_head(X[~test], y[~test], hidden=16, epochs=40, pos_weight=2.0)
        p = predict(head, X[test])
        recall = float(np.mean(p[y[test] == 1] >= cfg.wake.verifier_threshold))
        rejects = float(np.mean(p[y[test] == 0] < cfg.wake.verifier_threshold)) if (y[test] == 0).any() else float("nan")
        out(f"Held-out check at threshold {cfg.wake.verifier_threshold}: keeps {recall:.0%} of your wake windows, "
            f"turns away {rejects:.0%} of the other-clip windows.")
        if recall < MIN_RECALL:
            out(f"That's under {MIN_RECALL:.0%}, so I won't install it: it would make Jarvis miss you. "
                "Record more clips (different distances and volumes) and try again.")
            return 1
    head = train_head(X, y, hidden=16, epochs=40, pos_weight=2.0)
    head.info = {"clips_positive": len(pos_clips), "clips_other": len(neg_clips)}
    head.save(VERIFIER_PATH)
    out(f"Saved your voice check to {VERIFIER_PATH}. It stays on this PC (models/ is git-ignored).")
    out("Run `uv run jarvis wake bench` to see it in action.")
    return 0


__all__ = ["run_bench", "train_verifier", "Head"]
