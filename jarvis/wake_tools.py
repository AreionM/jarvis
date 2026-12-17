"""`jarvis wake bench | train`: measure the wake word on your clips and train on your voice.

`wake train` makes two things from your clips, each only if its held-out check passes:
- your own "Jarvis" detector (`models/wake/personal.npz`): the bundled one is fine-tuned on your
  wake clips, so "Jarvis", "okay Jarvis" and "yo Jarvis" work on your mic and voice;
- a voice check (`models/wake/verifier.npz`) that turns away other voices, only when there is
  enough other speech in your clips to learn from.
"""

from __future__ import annotations

import dataclasses
import re
import zlib
from collections.abc import Callable
from functools import partial

import numpy as np

from .audio import FRAME_SAMPLES
from .clips import CLIPS_DIR, Clip, load_manifest, read_wav
from .config import Config
from .replay import ClipResult, frames_of, replay_clips, says_hey
from .replay import format_report as _format_report
from .wake import BARE_JARVIS_HEAD, PERSONAL_HEAD, VERIFIER_PATH, Head, WakeWord, from_config
from .wake_train import predict, train_head

MIN_POSITIVES = 20
MIN_RECALL = 0.95  # held-out share of your wake clips the voice check must keep
MIN_OTHER_CLIPS = 6  # other-speech clips needed to trust the false-wake check
MIN_ORDINARY_CLIPS = 4  # of which at least this many are not deliberate sound-alikes
MIN_OTHER_SECONDS = 240.0  # ordinary speech and room sound needed to measure false wakes per hour
MAX_FALSE_PER_HOUR = 6.0
REFRACTORY_STEPS = 19  # a false wake can't repeat within ~1.5 s (80 ms steps)
MIN_NEGATIVE_WINDOWS = 30  # other speech needed before a voice check can learn anything
PERSONAL_MIN_RECALL = 0.85
FRAME_S = FRAME_SAMPLES / 16000
# Words in the "must not wake" prompts that are deliberately close to "Jarvis". Waking on these is
# expected (the stock model does too), so they are reported but don't fail the false-wake gate.
ALIKE = re.compile(r"\b(jar\w*|trav\w*|harv\w*|serv\w*|nerv\w*|marv\w*|dav\w*|garv\w*|jarv\w*)", re.I)


def is_sound_alike(text: str) -> bool:
    return bool(ALIKE.search(text))


GAIN_SETTINGS: list[tuple[str, float, float | None]] = [
    ("-6 dB", -6.0, None), ("as recorded", 0.0, None), ("+6 dB", 6.0, None), ("+12 dB", 12.0, None),
    ("+18 dB", 18.0, None), ("leveled to -6 dBFS", 0.0, -6.0), ("leveled to -12 dBFS", 0.0, -12.0),
]


def gain_table(cfg: Config, clips: list[Clip], out: Callable[[str], None] = print) -> None:
    """Does a louder (or leveled) signal wake Jarvis on more of your clips? One row per setting."""
    out("Would boosting the audio going into the wake word help? Each row replays all clips with that change.\n")
    out(f"{'setting':<22}{'wake clips':>12}{'hey/okay':>10}{'Jarvis alone':>14}{'false wakes':>13}")
    for label, gain, norm in GAIN_SETTINGS:
        results = replay_clips(cfg, clips, gain_db=gain, normalize_to_db=norm)
        wake_r = [r for r in results if r.clip.wakes]
        other = [r for r in results if not r.clip.wakes]
        hey = [r for r in wake_r if says_hey(r.clip)]
        bare = [r for r in wake_r if not says_hey(r.clip)]

        def rate(rs: list[ClipResult]) -> str:
            return f"{sum(r.woke for r in rs) / len(rs):.0%}" if rs else "-"

        out(f"{label:<22}{rate(wake_r):>12}{rate(hey):>10}{rate(bare):>14}{rate(other):>13}")


def run_bench(cfg: Config, out: Callable[[str], None] = print, gain: bool = False,
              verifier_threshold: float | None = None) -> int:
    clips = load_manifest()
    if not clips:
        out(f"No clips in {CLIPS_DIR}. Record some with `uv run jarvis clips record`.")
        return 1
    if gain:
        gain_table(cfg, clips, out)
        return 0
    if verifier_threshold is not None:
        cfg = dataclasses.replace(cfg, wake=dataclasses.replace(cfg.wake, verifier_threshold=verifier_threshold))
        out(f"Voice check threshold set to {verifier_threshold} for this run only (0 = never turns a wake down).")
    out(f"Replaying {len(clips)} clips through the wake word (settings from config.toml)...")
    results = replay_clips(cfg, clips, progress=lambda i, n: None)
    out(_format_report(results, cfg))
    return 0


# ---------------------------------------------------------------------------
# Feature windows from clips
# ---------------------------------------------------------------------------


def clip_windows(wake: WakeWord, audio: np.ndarray, lead_s: float = 1.5, tail_s: float = 1.6
                 ) -> tuple[np.ndarray, np.ndarray, float, float]:
    """(features per frame, frame end times, speech start, speech end), for the whole padded clip."""
    wake.reset()
    a = np.concatenate([np.zeros(int(lead_s * 16000), np.int16), audio, np.zeros(int(tail_s * 16000), np.int16)])
    n = len(a) // FRAME_SAMPLES
    feats, ends, level = [], [], []
    for i in range(n):
        frame = a[i * FRAME_SAMPLES:(i + 1) * FRAME_SAMPLES]
        wake._model.predict(frame)
        if i >= 20:  # the models need about 1.6 s of history before the window is meaningful
            feats.append(wake.features().astype(np.float32).copy())
            ends.append((i + 1) * FRAME_S)
        level.append(float(np.sqrt(np.mean(frame.astype(np.float64) ** 2))))
    lv = np.array(level)
    loud = np.where(lv >= max(lv.max() * 0.1, 30.0))[0]
    start = float(loud[0] * FRAME_S) if len(loud) else 0.0
    end = float((loud[-1] + 1) * FRAME_S) if len(loud) else 0.0
    return np.array(feats), np.array(ends), start, end


def augment(audio: np.ndarray, rng: np.random.Generator, n: int) -> list[np.ndarray]:
    """The clip itself plus n variations: speed, level, a little noise."""
    from scipy.signal import resample_poly

    out = [audio]
    for _ in range(n):
        a = audio.astype(np.float64)
        if rng.random() < 0.6:
            a = resample_poly(a, 10, int(rng.choice([9, 11])))
        a *= 10 ** (rng.uniform(-8, 6) / 20)
        if rng.random() < 0.7:
            sig = np.sqrt(np.mean(a**2)) + 1e-9
            a = a + rng.normal(0, sig / 10 ** (rng.uniform(10, 30) / 20), len(a))
        out.append(np.clip(a, -32768, 32767).astype(np.int16))
    return out


def personal_dataset(cfg: Config, clips: list[Clip], n_aug: int = 5, seed: int = 0,
                     progress: Callable[[int, int], None] = lambda i, n: None
                     ) -> tuple[dict[str, list[tuple[int, np.ndarray]]], dict[int, float]]:
    """Windows grouped by role, each tagged with its clip index (so folds split by clip):
    pos = the moment "Jarvis" ends in a wake clip; hard = the same clip just before that
    (the "hey" or "okay" alone); neg = silence around it; other = every window of your other speech
    (what training sees); other_eval = the same windows of the unaltered clip in time order (what the
    false-wakes-per-hour check scores). Also returns the seconds of audio per clip."""
    wake = from_config(cfg.wake, cooldown_s=0)
    rng = np.random.default_rng(seed)
    data: dict[str, list[tuple[int, np.ndarray]]] = {"pos": [], "hard": [], "neg": [], "other": [], "other_eval": []}
    seconds: dict[int, float] = {}
    for ci, clip in enumerate(clips):
        raw = read_wav(clip.path())
        seconds[ci] = len(raw) / 16000
        # long room recordings need no variations: there is plenty of them
        n_var = n_aug if clip.kind == "wake" else (0 if seconds[ci] > 20 else max(1, n_aug // 2))
        for k, audio in enumerate(augment(raw, rng, n_var)):
            feats, ends, start, end = clip_windows(wake, audio)
            if len(feats) == 0:
                continue
            if clip.kind == "wake":
                for f, t in zip(feats, ends, strict=True):
                    if end - 0.1 <= t <= end + 0.35:
                        data["pos"].append((ci, f))
                    elif start + 0.15 <= t < end - 0.35 and clip.text.lower().strip(" .!?,") != "jarvis":
                        data["hard"].append((ci, f))
                    elif t > end + 1.3 or t < start:
                        data["neg"].append((ci, f))
            else:
                for f in feats[::2]:
                    data["other"].append((ci, f))
                if k == 0:
                    data["other_eval"].extend((ci, f) for f in feats)
        progress(ci + 1, len(clips))
    return data, seconds


def _outside_fold(fold_of: np.ndarray, fold: int, clip_index: int) -> bool:
    return bool(fold_of[clip_index] != fold)


def _stack(items: list[tuple[int, np.ndarray]]) -> tuple[np.ndarray, np.ndarray]:
    return np.array([f for _, f in items]), np.array([c for c, _ in items])


def _clip_scores(head: Head, items: list[tuple[int, np.ndarray]]) -> dict[int, float]:
    """Highest score per clip."""
    if not items:
        return {}
    X, c = _stack(items)
    p = predict(head, X)
    best: dict[int, float] = {}
    for ci, pi in zip(c, p, strict=True):
        best[int(ci)] = max(best.get(int(ci), 0.0), float(pi))
    return best


def _fit(data: dict[str, list[tuple[int, np.ndarray]]], keep: Callable[[int], bool], init: Head,
         epochs: int = 30, seed: int = 0) -> Head:
    sel = {k: [(c, f) for c, f in v if keep(c)] for k, v in data.items()}
    roles = ("pos", "hard", "neg", "other")  # other_eval is only for scoring
    X = np.array([f for k in roles for _, f in sel[k]])
    y = np.array([1] * len(sel["pos"]) + [0] * sum(len(sel[k]) for k in roles[1:]))
    return train_head(X, y, epochs=epochs, lr=1e-3, pos_weight=2.0, seed=seed, init=init)


def count_false_wakes(curves: list[np.ndarray], threshold: float, refractory: int = REFRACTORY_STEPS) -> int:
    """False wakes in score curves (one per clip, one score per 80 ms step): a crossing counts once,
    and can't repeat within `refractory` steps, like the live cooldown."""
    events = 0
    for curve in curves:
        wait = 0
        for score in curve:
            if wait > 0:
                wait -= 1
            elif score >= threshold:
                events += 1
                wait = refractory
    return events


def choose_threshold(pos: list[float], curves: list[np.ndarray], seconds: float,
                     max_per_hour: float = MAX_FALSE_PER_HOUR) -> tuple[float, float, float]:
    """Lowest threshold (0.3 to 0.95) whose false wakes per hour on your other audio is within the limit,
    as (threshold, recall on pos, false wakes per hour). Lower thresholds are less likely to miss you."""
    last = (0.95, 0.0, 0.0)
    for t in np.arange(0.30, 0.96, 0.05):
        rec = float(np.mean([p >= t for p in pos])) if pos else 0.0
        per_hour = count_false_wakes(curves, float(t)) / max(seconds, 1.0) * 3600
        last = (float(round(t, 2)), rec, per_hour)
        if per_hour <= max_per_hour:
            return last
    return last


def train_personal(cfg: Config, clips: list[Clip], out: Callable[[str], None] = print,
                   folds: int = 5, max_false_per_hour: float = MAX_FALSE_PER_HOUR) -> bool:
    """Fine-tune the bundled "Jarvis" detector on your wake clips. Installs it only if clips it
    wasn't trained on still wake it. Returns whether it was installed."""
    wake_idx = [i for i, c in enumerate(clips) if c.kind == "wake" and c.text.lower().rstrip(".!? ").endswith("jarvis")]
    other_idx = [i for i, c in enumerate(clips) if c.kind == "other"]
    ordinary = [i for i in other_idx if not is_sound_alike(clips[i].text)]
    if len(wake_idx) < MIN_POSITIVES:
        out(f"Need at least {MIN_POSITIVES} clips of you saying a wake phrase; found {len(wake_idx)}.")
        return False
    if len(other_idx) < MIN_OTHER_CLIPS or len(ordinary) < MIN_ORDINARY_CLIPS:
        out(f"Need at least {MIN_OTHER_CLIPS} clips of things that must NOT wake Jarvis (normal talk, "
            f"sound-alikes; at least {MIN_ORDINARY_CLIPS} ordinary) to check it doesn't wake by itself; "
            f"found {len(other_idx)}, {len(ordinary)} ordinary. Record more.")
        return False
    out(f"Your detector: {len(wake_idx)} wake clips, {len(other_idx)} other clips. Reading them (a minute or two)...")
    use = [clips[i] for i in wake_idx + other_idx]
    data, seconds = personal_dataset(cfg, use)
    n_wake = len(wake_idx)
    ordinary_use = [i for i, c in enumerate(use) if c.kind == "other" and not is_sound_alike(c.text)]
    other_seconds = sum(seconds[i] for i in ordinary_use)
    if other_seconds < MIN_OTHER_SECONDS:
        out(f"Your ordinary other clips add up to only {other_seconds:.0f} seconds; I need at least "
            f"{MIN_OTHER_SECONDS:.0f} to measure how often it would wake by itself. Run "
            "`uv run jarvis clips ambient` (5 minutes of you talking and the room as it normally is), then try again.")
        return False
    out(f"Windows: {len(data['pos'])} 'Jarvis' endings, {len(data['hard'])} partial phrases, "
        f"{len(data['neg']) + len(data['other'])} other. Other audio: {other_seconds / 60:.1f} minutes.")
    base = Head.load(BARE_JARVIS_HEAD)

    # Held-out check: each fold trains without some clips and scores them.
    rng = np.random.default_rng(1)
    fold_of = rng.permutation(len(use)) % folds
    pos_scores: list[float] = []
    hard_scores: list[float] = []
    curves: dict[int, np.ndarray] = {}  # ordinary other clip -> score per 80 ms step, from the fold that held it out
    alike: dict[int, float] = {}
    for k in range(folds):
        held_out = k
        head = _fit(data, partial(_outside_fold, fold_of, held_out), base)
        held = {kind: [(c, f) for c, f in items if fold_of[c] == held_out] for kind, items in data.items()}
        got = _clip_scores(head, held["pos"])
        # a held-out wake clip that produced no window counts as a miss, not as missing data
        pos_scores += [got.get(c, 0.0) for c in range(len(wake_idx)) if fold_of[c] == held_out]
        hard_scores += list(_clip_scores(head, held["hard"]).values())
        if held["other_eval"]:
            X, c = _stack(held["other_eval"])
            p = predict(head, X)
            for ci in set(int(x) for x in c):
                curve = p[c == ci]
                if is_sound_alike(use[ci].text):
                    alike[ci] = float(curve.max())
                else:
                    curves[ci] = curve
    thr, rec, per_hour = choose_threshold(pos_scores, list(curves.values()), other_seconds, max_false_per_hour)
    early = float(np.mean([h >= thr for h in hard_scores])) if hard_scores else 0.0
    out(f"Held-out clips: at threshold {thr} it wakes on {rec:.0%} of your wake clips, and would wake by "
        f"itself about {per_hour:.1f} times an hour on your other audio ({early:.0%} of wake clips fire early, "
        "on just the 'hey' or 'okay').")
    if alike:
        fired = [use[ci].text for ci, sc in alike.items() if sc >= thr]
        out(f"Sound-alike clips ({len(alike)}): it fires on {len(fired)}"
            + (f" ({', '.join(repr(t) for t in fired)})" if fired else "")
            + ". Some of that is expected; the stock detector also fires on 'hey Travis'.")
    if rec < PERSONAL_MIN_RECALL or per_hour > max_false_per_hour:
        out(f"That's not good enough to install (need {PERSONAL_MIN_RECALL:.0%} or more of your wake clips and "
            f"{max_false_per_hour:.0f} or fewer false wakes an hour). Record more clips with different distances "
            "and speeds (`jarvis clips record --room`) and more ordinary audio (`jarvis clips ambient`), "
            "then run this again.")
        return False
    head = _fit(data, lambda c: True, base)
    head.info = {**base.info, "threshold": thr, "version": "personal", "clips_wake": n_wake,
                 "clips_other": len(other_idx), "heldout_recall": round(rec, 3), "heldout_false_per_hour": round(per_hour, 2)}
    head.save(PERSONAL_HEAD)
    out(f"Saved your detector to {PERSONAL_HEAD} (threshold {thr}; this replaces bare_threshold in config.toml).")
    return True


# ---------------------------------------------------------------------------
# Voice check
# ---------------------------------------------------------------------------


def fire_windows(cfg: Config, clip: Clip, audio: np.ndarray, floor: float = 0.05) -> list[np.ndarray]:
    """The feature window at the peak of each detector that scores above `floor`: what a voice check sees."""
    wake = from_config(cfg.wake, cooldown_s=0)
    wake.verifier = None
    rng = np.random.default_rng(zlib.crc32(clip.file.encode()))
    windows: list[np.ndarray] = []
    for gain, noise in ((0.0, None), (-6.0, None), (6.0, None), (0.0, 25.0), (0.0, 12.0)):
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


def train_verifier(cfg: Config, clips: list[Clip], out: Callable[[str], None] = print) -> bool:
    pos_clips = [c for c in clips if c.wakes]
    neg_clips = [c for c in clips if not c.wakes]
    pos = [(i, w) for i, c in enumerate(pos_clips) for w in fire_windows(cfg, c, read_wav(c.path()))]
    neg = [(i, w) for i, c in enumerate(neg_clips) for w in fire_windows(cfg, c, read_wav(c.path()))]
    if len(neg) < MIN_NEGATIVE_WINDOWS:
        out(f"Voice check: skipped. Only {len(neg)} moments in your other clips look anything like the wake word "
            f"(need {MIN_NEGATIVE_WINDOWS}), so there's nothing for it to learn to turn away. It needs clips of "
            "sound-alikes, or other people saying 'hey Jarvis'.")
        return False
    rng = np.random.default_rng(0)
    X = np.array([w for _, w in pos] + [w for _, w in neg])
    y = np.array([1] * len(pos) + [0] * len(neg))
    # hold out whole clips (their gain and noise variants stay together)
    pos_test = rng.random(len(pos_clips)) < 0.2
    neg_test = rng.random(len(neg_clips)) < 0.2
    test = np.array([bool(pos_test[i]) for i, _ in pos] + [bool(neg_test[i]) for i, _ in neg])
    head = train_head(X[~test], y[~test], hidden=16, epochs=40, pos_weight=2.0)
    p = predict(head, X[test])
    recall = float(np.mean(p[y[test] == 1] >= cfg.wake.verifier_threshold)) if (y[test] == 1).any() else 0.0
    out(f"Voice check held-out: keeps {recall:.0%} of your wake windows.")
    if recall < MIN_RECALL:
        out(f"Under {MIN_RECALL:.0%}, so it isn't installed: it would make Jarvis miss you.")
        return False
    train_head(X, y, hidden=16, epochs=40, pos_weight=2.0).save(VERIFIER_PATH)
    out(f"Saved your voice check to {VERIFIER_PATH}.")
    return True


def train_all(cfg: Config, out: Callable[[str], None] = print,
              max_false_per_hour: float = MAX_FALSE_PER_HOUR) -> int:
    clips = load_manifest()
    if len([c for c in clips if c.wakes]) < MIN_POSITIVES:
        out(f"Need at least {MIN_POSITIVES} wake clips of your voice in {CLIPS_DIR}. "
            "Run `uv run jarvis clips record`.")
        return 1
    ok = train_personal(cfg, clips, out, max_false_per_hour=max_false_per_hour)
    train_verifier(cfg, clips, out)
    if ok:
        out("Run `uv run jarvis wake bench` to see the difference.")
    return 0 if ok else 1


__all__ = ["run_bench", "train_all", "train_personal", "train_verifier", "choose_threshold"]
