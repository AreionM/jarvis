"""Replay your recorded clips through the real wake word, recorder and (optionally) Whisper.

`jarvis wake bench`: does each clip wake Jarvis? Reports per kind, phrase and
style, with thresholds swept so you can see the trade-off. No microphone needed.
`jarvis replay`: for the "hey Jarvis, <command>" clips, cuts the audio where the
wake word fired (as the live loop does), transcribes the rest and checks that
the router picks the right tool.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .audio import FRAME_SAMPLES
from .clips import Clip, load_manifest, read_wav
from .config import Config
from .wake import Detection, WakeWord, from_config

LEAD_S = 1.0  # silence before the clip, like the quiet before a real "hey Jarvis"
TAIL_S = 1.5


@dataclass
class ClipResult:
    clip: Clip
    detection: Detection | None
    peaks: dict[str, float] = field(default_factory=dict)  # highest score per detector, before any voice check
    fired_at: int | None = None  # frame index when the detection was decided

    @property
    def woke(self) -> bool:
        return self.detection is not None


def frames_of(audio: np.ndarray, lead_s: float = LEAD_S, tail_s: float = TAIL_S) -> list[np.ndarray]:
    padded = np.concatenate([np.zeros(int(lead_s * 16000), np.int16), audio, np.zeros(int(tail_s * 16000), np.int16)])
    n = len(padded) // FRAME_SAMPLES
    return [padded[i * FRAME_SAMPLES:(i + 1) * FRAME_SAMPLES] for i in range(n)]


def run_clip(wake: WakeWord, clip: Clip, audio: np.ndarray) -> ClipResult:
    """Feed the clip frame by frame, exactly like the live loop. The first wake is kept; peaks cover the whole clip."""
    wake.reset()
    result = ClipResult(clip, None)
    for i, frame in enumerate(frames_of(audio)):
        scores = wake.scores(frame)
        for name, s in scores.items():
            result.peaks[name] = max(result.peaks.get(name, 0.0), s)
        if result.detection is None:
            det = wake.step(scores, frame)
            if det is not None:
                result.detection, result.fired_at = det, i
                # keep going: the peaks of every detector over the whole clip feed the threshold sweep
    return result


def apply_gain(audio: np.ndarray, gain_db: float = 0.0, normalize_to_db: float | None = None) -> np.ndarray:
    """Louder (or quieter) audio, clipping like a real mic would. normalize_to_db: scale the clip's
    peak to that level instead (an upper bound on what automatic leveling could do)."""
    a = audio.astype(np.float64)
    if normalize_to_db is not None:
        peak = float(np.abs(a).max())
        if peak > 0:
            a *= 32768 * 10 ** (normalize_to_db / 20) / peak
    return np.clip(a * 10 ** (gain_db / 20), -32768, 32767).astype(np.int16)


def replay_clips(cfg: Config, clips: list[Clip], root: Path | None = None,
                 progress: Callable[[int, int], None] = lambda i, n: None,
                 gain_db: float = 0.0, normalize_to_db: float | None = None) -> list[ClipResult]:
    wake = from_config(cfg.wake, cooldown_s=0)
    results = []
    for i, clip in enumerate(clips):
        audio = apply_gain(read_wav(clip.path(root)), gain_db, normalize_to_db)
        results.append(run_clip(wake, clip, audio))
        progress(i + 1, len(clips))
    return results


HEY_PREFIXES = ("hey ", "okay ", "ok ", "yo ")


def says_hey(clip: Clip) -> bool:
    return clip.text.lower().startswith(HEY_PREFIXES)


def sweep(results: list[ClipResult], detector: str, thresholds: list[float]) -> list[tuple[float, float, float]]:
    """(threshold, share of wake clips that would wake, share of other clips that would wake), ignoring
    the voice check and the other detector. "hey Jarvis" clips count for hey_jarvis; every wake clip for
    the bare detector."""
    pos = [r.peaks.get(detector, 0.0) for r in results
           if r.clip.wakes and (detector == "jarvis" or says_hey(r.clip))]
    neg = [r.peaks.get(detector, 0.0) for r in results if not r.clip.wakes]
    out = []
    for t in thresholds:
        out.append((t, sum(p >= t for p in pos) / len(pos) if pos else 0.0,
                    sum(p >= t for p in neg) / len(neg) if neg else 0.0))
    return out


def format_report(results: list[ClipResult], cfg: Config) -> str:
    if not results:
        return "No clips found. Record some with `uv run jarvis clips record`."
    lines = []
    wake_clips = [r for r in results if r.clip.wakes]
    other = [r for r in results if not r.clip.wakes]
    hit = sum(r.woke for r in wake_clips)
    false = sum(r.woke for r in other)
    lines.append(f"Clips: {len(wake_clips)} should wake, {len(other)} should not.")
    if wake_clips:
        lines.append(f"  woke on {hit}/{len(wake_clips)} wake clips ({hit / len(wake_clips):.0%})")
    if other:
        lines.append(f"  woke on {false}/{len(other)} clips that should NOT wake ({false / len(other):.0%})")

    def breakdown(title: str, key: Callable[[ClipResult], str], subset: list[ClipResult]) -> None:
        groups: dict[str, list[ClipResult]] = defaultdict(list)
        for r in subset:
            groups[key(r) or "?"].append(r)
        if len(groups) < 2:
            return
        lines.append(f"\nWake clips by {title}:")
        for k, rs in sorted(groups.items()):
            lines.append(f"  {k:<16} {sum(r.woke for r in rs):>3}/{len(rs):<3} woke")

    def phrase(r: ClipResult) -> str:
        t = r.clip.text.lower().split(",")[0].strip()
        return t if t else "?"

    breakdown("phrase", phrase, wake_clips)
    breakdown("style", lambda r: r.clip.style, wake_clips)

    misses = [r for r in wake_clips if not r.woke]
    if misses:
        lines.append("\nMissed (best score of each detector):")
        for r in misses[:12]:
            peaks = ", ".join(f"{k} {v:.2f}" for k, v in r.peaks.items())
            lines.append(f"  {r.clip.file} {r.clip.text!r} {r.clip.style}: {peaks}")
    bad = [r for r in other if r.woke]
    if bad:
        lines.append("\nWoke when it shouldn't:")
        for r in bad[:12]:
            d = r.detection
            assert d is not None
            lines.append(f"  {r.clip.file} {r.clip.text!r}: {d.phrase} {d.peak:.2f}")

    for name, thr in ((cfg.wake.model, cfg.wake.threshold), ("jarvis", cfg.wake.bare_threshold)):
        if name == "jarvis" and not cfg.wake.bare_jarvis:
            continue
        lines.append(f"\n{name}: threshold sweep (current {thr})   wake clips / other clips that cross it")
        for t, p, n in sweep(results, name, [0.2, 0.3, 0.35, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]):
            mark = "  <- now" if abs(t - thr) < 1e-9 else ""
            lines.append(f"  {t:.2f}   {p:>5.0%} / {n:>4.0%}{mark}")
    peaks_pos = [r.peaks.get(cfg.wake.model, 0) for r in wake_clips if says_hey(r.clip)]
    if peaks_pos:
        lines.append(f"\n{cfg.wake.model} peak on its own phrases: median {statistics.median(peaks_pos):.2f}, "
                     f"lowest {min(peaks_pos):.2f}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Commands through the whole pipeline
# ---------------------------------------------------------------------------


def command_audio(result: ClipResult, audio: np.ndarray) -> np.ndarray | None:
    """The audio the live loop would record: what was heard while the wake score peaked, then the rest."""
    if result.detection is None or result.fired_at is None:
        return None
    frames = frames_of(audio)
    rest = frames[result.fired_at + 1:]
    return np.concatenate(result.detection.frames + rest) if (result.detection.frames or rest) else None


def run_replay(cfg: Config, root: Path | None = None, use_claude: bool = False, out: Callable[[str], None] = print) -> int:
    from .evalset import CASES, judge
    from .router import fast_path
    from .stt import load_transcriber

    clips = [c for c in load_manifest(root) if c.kind == "commands"]
    if not clips:
        out("No command clips. Record some with `uv run jarvis clips record`.")
        return 1
    wake = from_config(cfg.wake, cooldown_s=0)
    stt = load_transcriber(cfg.stt, out=out)
    by_text = {c.text: c for c in CASES}
    passed = total = missed = 0
    for clip in clips:
        audio = read_wav(clip.path(root))
        r = run_clip(wake, clip, audio)
        case = by_text.get(clip.extra.get("case", ""))
        if not r.woke:
            missed += 1
            out(f"  NOWAKE {clip.text!r}")
            continue
        rec = command_audio(r, audio)
        text, secs = stt.transcribe(rec) if rec is not None and len(rec) > 1600 else ("", 0.0)
        call = fast_path(text) if text else None
        verdict = ""
        if case is not None and call is not None:
            ok = judge(case, [call])
            total += 1
            passed += ok
            verdict = "PASS" if ok else "FAIL"
        elif case is not None and use_claude:
            verdict = "claude?"  # kept simple: Claude routing is covered by eval-router
        else:
            verdict = "no fast path" if case is not None else "-"
        out(f"  {verdict:<12} wanted {clip.extra.get('case', clip.text)!r}  heard {text!r}  ({secs:.1f}s)")
    out(f"\nWake missed on {missed}/{len(clips)}. Of the commands the fast path handles: {passed}/{total} right.")
    return 0 if missed == 0 and passed == total else 1
