"""Wake-word detection: "hey Jarvis" (and "okay/yo Jarvis"), optionally bare "Jarvis",
optionally checked against your own voice.

Pieces:
- openWakeWord's built-in `hey_jarvis` model. It also fires on "okay Jarvis"
  and "yo Jarvis" (measured on synthetic voices; see docs/wake-word.md).
- An optional small extra detector for "Jarvis" on its own, trained here on
  synthetic voices (jarvis/wake_data/). It reads the same openWakeWord
  features, so it costs a fraction of a millisecond per frame.
- An optional personal verifier, trained on clips of you with
  `jarvis wake train`: once a detector fires, it must also sound like you.

Each detector has its own threshold. When one crosses it, Jarvis waits up to
`peak_frames` more frames (80 ms each) for the score to peak, then decides and
reports the peak. Frames heard while waiting are handed to the recorder so the
start of a fast command isn't lost.

Heads and verifiers are plain numpy (`.npz`: mean, std, W0, b0, W1, b1, ...),
not pickles, so loading one can't run code.
"""

from __future__ import annotations

import logging
import warnings
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .config import MODELS_DIR

log = logging.getLogger(__name__)

PACKAGE_DATA = Path(__file__).resolve().parent / "wake_data"
BARE_JARVIS_HEAD = PACKAGE_DATA / "jarvis_bare_v1.npz"
VERIFIER_PATH = MODELS_DIR / "wake" / "verifier.npz"  # yours, git-ignored
PERSONAL_HEAD = MODELS_DIR / "wake" / "personal.npz"  # your own "Jarvis" detector, git-ignored
FEATURE_FRAMES = 16  # openWakeWord embedding frames per window (about 1.3 s)


class Head:
    """A small dense network over one window of openWakeWord features: relu layers, sigmoid out."""

    def __init__(self, mean: np.ndarray, std: np.ndarray, layers: list[tuple[np.ndarray, np.ndarray]],
                 info: dict | None = None):
        self.mean, self.std, self.layers = mean, std, layers
        self.info = info or {}

    @classmethod
    def load(cls, path: Path) -> Head:
        with np.load(path, allow_pickle=False) as z:
            layers = []
            i = 0
            while f"W{i}" in z:
                layers.append((z[f"W{i}"].astype(np.float32), z[f"b{i}"].astype(np.float32)))
                i += 1
            info = {k[5:]: z[k].item() for k in z.files if k.startswith("info_")}
            return cls(z["mean"].astype(np.float32), z["std"].astype(np.float32), layers, info)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        arrays: dict[str, np.ndarray] = {"mean": self.mean, "std": self.std}
        for i, (w, b) in enumerate(self.layers):
            arrays[f"W{i}"], arrays[f"b{i}"] = w, b
        for k, v in self.info.items():
            arrays[f"info_{k}"] = np.array(v)
        np.savez(path, **arrays)  # type: ignore[arg-type]

    def __call__(self, features: np.ndarray) -> float:
        x = (features.reshape(-1).astype(np.float32) - self.mean) / self.std
        for i, (w, b) in enumerate(self.layers):
            x = x @ w + b
            if i < len(self.layers) - 1:
                x = np.maximum(x, 0)
        return float(1 / (1 + np.exp(-x[0])))


@dataclass
class Detection:
    phrase: str  # which detector fired: "hey_jarvis" or "jarvis"
    score: float  # first frame over the threshold
    peak: float  # highest score while deciding
    verifier: float | None = None  # personal verifier score, when one is in use
    frames: list[np.ndarray] = field(default_factory=list)  # audio heard while waiting for the peak


@dataclass
class _Pending:
    phrase: str
    score: float
    peak: float
    features: np.ndarray
    frames: list[np.ndarray]
    waited: int = 0


class WakeWord:
    def __init__(self, model_name: str, threshold: float, cooldown_s: float, *,
                 bare_head: Head | None = None, bare_threshold: float = 0.5,
                 verifier: Head | None = None, verifier_threshold: float = 0.5,
                 peak_frames: int = 2, frame_s: float = 0.08):
        import openwakeword

        if model_name not in openwakeword.models:
            raise ValueError(
                f"Unknown wake word model {model_name!r}. Built in: {', '.join(openwakeword.models)}"
            )
        path = openwakeword.models[model_name]["model_path"]
        with warnings.catch_warnings():
            # openWakeWord asks for CUDA first; on an AMD PC that only produces a warning.
            warnings.filterwarnings("ignore", message=".*CUDAExecutionProvider.*")
            self._model = openwakeword.Model(wakeword_model_paths=[path])
        self._label = next(iter(self._model.models))
        self.model_name = model_name
        self.threshold = threshold
        self.bare_head = bare_head
        self.bare_threshold = bare_threshold
        self.verifier = verifier
        self.verifier_threshold = verifier_threshold
        self.peak_frames = peak_frames
        self._cooldown_frames = int(cooldown_s / frame_s)
        self._ignore = 0
        self._pending: _Pending | None = None
        self.rejected = 0  # detections the verifier turned down (for logs and tuning)
        # Called with (phrase, peak, verifier score) when the voice check turns a wake down.
        self.on_reject: Callable[[str, float, float], None] = lambda phrase, peak, v: None
        # Called with the phrase on the first frame over the threshold, before the peak wait,
        # so the caller can act at once (mute the mic for Discord). It may still be turned down.
        self.on_candidate: Callable[[str], None] = lambda phrase: None

    @property
    def deciding(self) -> bool:
        """True while a possible wake is waiting for its score to peak."""
        return self._pending is not None

    # -- scoring --------------------------------------------------------------

    def features(self) -> np.ndarray:
        """The current window of openWakeWord features, shape (16, 96)."""
        return self._model.preprocessor.get_features(FEATURE_FRAMES)[0]

    def scores(self, frame: np.ndarray) -> dict[str, float]:
        """Feed one 80 ms frame; score of each detector."""
        out = {self.model_name: float(self._model.predict(frame)[self._label])}
        if self.bare_head is not None:
            out["jarvis"] = self.bare_head(self.features())
        return out

    def score(self, frame: np.ndarray) -> float:
        """Feed one frame; the highest score of any detector."""
        return max(self.scores(frame).values())

    def _threshold(self, phrase: str) -> float:
        return self.bare_threshold if phrase == "jarvis" else self.threshold

    # -- detection ------------------------------------------------------------

    def detect(self, frame: np.ndarray) -> Detection | None:
        """Feed one frame. Returns a Detection once one is decided, else None."""
        return self.step(self.scores(frame), frame)

    def step(self, scores: dict[str, float], frame: np.ndarray) -> Detection | None:
        """The decision half of detect(), for callers that already ran scores() on this frame."""
        if self._ignore > 0:
            self._ignore -= 1
            return None
        if self._pending is not None:
            return self._follow(scores, frame)
        fired = [(p, s) for p, s in scores.items() if s >= self._threshold(p)]
        if not fired:
            return None
        # Prefer the main model when both fire; its scores are the ones tuned over time.
        phrase, s = max(fired, key=lambda ps: (ps[0] != "jarvis", ps[1]))
        self._pending = _Pending(phrase, s, s, self.features(), [])
        try:
            self.on_candidate(phrase)
        except Exception:  # a hook must never break detection
            log.exception("on_candidate failed")
        if self.peak_frames <= 0:
            return self._decide()
        return None

    def _follow(self, scores: dict[str, float], frame: np.ndarray) -> Detection | None:
        p = self._pending
        assert p is not None
        p.frames.append(frame)
        p.waited += 1
        s = scores[p.phrase]
        if s > p.peak:
            p.peak, p.features = s, self.features()
        elif s < p.peak:  # past the peak: decide now
            return self._decide()
        if p.waited >= self.peak_frames:
            return self._decide()
        return None

    def _decide(self) -> Detection | None:
        p = self._pending
        assert p is not None
        self._pending = None
        v = None
        if self.verifier is not None:
            v = self.verifier(p.features)
            if v < self.verifier_threshold:
                self.rejected += 1
                log.info("Wake (%s %.2f) rejected by your voice check (%.2f)", p.phrase, p.peak, v)
                self.on_reject(p.phrase, p.peak, v)
                self._ignore = max(self._ignore, 12)  # about 1 s: one spoken phrase, one rejection
                return None
        return Detection(p.phrase, p.score, p.peak, v, p.frames)

    def start_cooldown(self) -> None:
        # The model's feature window still holds "jarvis" for a moment after it fires,
        # so keep feeding audio but ignore detections for a short while.
        self._model.reset()
        self._pending = None
        self._ignore = self._cooldown_frames

    def reset(self) -> None:
        """Forget everything heard so far, with no cooldown (between test clips)."""
        self._model.reset()
        self._pending = None
        self._ignore = 0


def from_config(wake_cfg, cooldown_s: float | None = None) -> WakeWord:
    """Build the detector described by [wake] in config.toml."""
    bare = None
    bare_threshold = wake_cfg.bare_threshold
    if PERSONAL_HEAD.exists() and not wake_cfg.bare_jarvis:
        log.info("Your trained detector is off because [wake] bare_jarvis = false.")
    if wake_cfg.bare_jarvis:
        bare = Head.load(BARE_JARVIS_HEAD)
        if PERSONAL_HEAD.exists():  # trained on your voice by `jarvis wake train`: replaces the bundled one
            try:
                mine = Head.load(PERSONAL_HEAD)
                mine(np.zeros((FEATURE_FRAMES, 96), np.float32))  # shape check
                bare, bare_threshold = mine, float(mine.info.get("threshold", bare_threshold))
            except Exception as e:
                log.warning("Ignoring your trained detector (%s): %s. Run `jarvis wake train` again.", PERSONAL_HEAD, e)
    verifier = None
    if wake_cfg.verifier:
        if VERIFIER_PATH.exists():
            try:
                verifier = Head.load(VERIFIER_PATH)
                verifier(np.zeros((FEATURE_FRAMES, 96), np.float32))  # shape check
            except Exception as e:  # a damaged file must not stop Jarvis from starting
                log.warning("Ignoring your voice check (%s): %s. Run `jarvis wake train` again.", VERIFIER_PATH, e)
                verifier = None
        else:
            log.info("No personal voice check yet (run `jarvis wake train`); any voice can wake Jarvis.")
    return WakeWord(
        wake_cfg.model, wake_cfg.threshold, wake_cfg.cooldown_s if cooldown_s is None else cooldown_s,
        bare_head=bare, bare_threshold=bare_threshold,
        verifier=verifier, verifier_threshold=wake_cfg.verifier_threshold,
        peak_frames=wake_cfg.peak_frames,
    )
