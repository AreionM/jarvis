"""`jarvis bench`: how fast and how light Jarvis is on this PC, against budgets.

Two parts:
- the synthetic bench loads the real models and times them on fixed audio, so
  runs can be compared after every change (results go to logs/bench.jsonl);
- `--log` summarises the per-stage timings of real commands from
  logs/commands.jsonl.

Budgets are for the Ryzen 7 5700X while a game runs. A result over budget is a
regression to look at, not a crash: the command still exits 1 so scripts notice.
"""

from __future__ import annotations

import json
import statistics
import subprocess
import time
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

from .config import LOG_DIR, PROJECT_ROOT, Config

BENCH_LOG = LOG_DIR / "bench.jsonl"

# name: (budget, unit, what it means)
BUDGETS: dict[str, tuple[float, str, str]] = {
    "startup_s": (20.0, "s", "load wake word, VAD and speech recognition"),
    "wake_frame_ms": (6.0, "ms", "wake word on one 80 ms frame"),
    "vad_frame_ms": (3.0, "ms", "speech detector on one 80 ms frame (only while recording)"),
    "idle_cpu_pct": (2.0, "%", "whole-CPU use while waiting for the wake word"),
    "ram_mb": (1500.0, "MB", "memory with everything loaded"),
    "stt_s": (0.5, "s", "speech recognition on a short spoken command (Parakeet; Whisper small.en takes ~1.9 s)"),
    "route_ms": (5.0, "ms", "fast-path routing of one typed command"),
    "tts_s": (1.5, "s", "the chosen voice making a short reply (cloud voices include the round trip)"),
    "after_speech_s": (1.2, "s", "end-of-speech wait + speech recognition + routing, for a fast-path command"),
}

ROUTE_PHRASES = ["skip this song", "pause", "turn it up", "mute my mic", "switch to headphones",
                 "what's playing", "launch helldivers", "play my liked songs"]


@dataclass
class BenchResult:
    values: dict[str, float] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def over_budget(self) -> list[str]:
        return [k for k, v in self.values.items() if k in BUDGETS and v > BUDGETS[k][0]]


def _per_call_ms(fn: Callable[[], Any], n: int) -> float:
    """Median milliseconds per call, after a short warm-up."""
    for _ in range(min(5, n)):
        fn()
    times = []
    for _ in range(n):
        t = time.perf_counter()
        fn()
        times.append(time.perf_counter() - t)
    return statistics.median(times) * 1000


def _test_frames(n: int, seed: int = 0) -> list[np.ndarray]:
    """Room-noise-like frames: quiet pink-ish noise, the common case while idle."""
    rng = np.random.default_rng(seed)
    noise = np.cumsum(rng.normal(0, 1, n * 1280)).astype(np.float64)
    noise -= np.convolve(noise, np.ones(64) / 64, mode="same")  # remove drift
    noise = (noise / (np.abs(noise).max() + 1e-9) * 600).astype(np.int16)
    return [noise[i * 1280:(i + 1) * 1280] for i in range(n)]


def tts_time(cfg: Config) -> tuple[float, str]:
    """Seconds for the voice you'd actually hear to make a short reply, after one warm-up."""
    from .speech import Speaker

    speaker = Speaker(cfg.replies)
    speaker.synthesize("Warming up.")
    t = time.perf_counter()
    speaker.synthesize("Playing your liked songs.")
    return time.perf_counter() - t, speaker.last_used


def speech_sample(cfg: Config) -> tuple[np.ndarray, str]:
    """A short spoken command at 16 kHz: Piper if the voice is there, else noise."""
    from .audio import SAMPLE_RATE

    try:
        from .speech import Speaker

        speaker = Speaker(cfg.replies)
        if speaker.available():
            audio, rate = speaker.synthesize("Hey Jarvis, skip this song.")
            if len(audio):
                from scipy.signal import resample_poly

                g = np.gcd(SAMPLE_RATE, rate)
                audio16 = resample_poly(audio, SAMPLE_RATE // g, rate // g)
                return (np.clip(audio16, -1, 1) * 32767).astype(np.int16), "Piper voice"
    except Exception as e:  # bench should still run without a voice
        return _noise_clip(), f"noise (no voice: {e})"
    return _noise_clip(), "noise (no Piper voice downloaded)"


def _noise_clip(seconds: float = 2.0) -> np.ndarray:
    rng = np.random.default_rng(1)
    return (rng.normal(0, 2000, int(16000 * seconds))).astype(np.int16)


def run_bench(cfg: Config, quick: bool = False, out: Callable[[str], None] = print) -> BenchResult:
    """Loads the real models. quick skips Whisper (no download needed)."""
    import psutil

    from .audio import SpeechDetector
    from .router import fast_path
    from .wake import from_config

    res = BenchResult()
    proc = psutil.Process()
    t0 = time.perf_counter()
    out("Loading wake word and speech detector...")
    wake = from_config(cfg.wake)
    vad = SpeechDetector(cfg.record.vad_threshold)
    stt = None
    if not quick:
        out("Loading speech recognition (a first Whisper run downloads it, which makes startup_s look slow once)...")
        from .stt import load_transcriber

        stt = load_transcriber(cfg.stt, out=out)
        res.notes.append(f"Speech recognition: {stt.label}.")
    res.values["startup_s"] = time.perf_counter() - t0

    frames = _test_frames(150)
    it = iter(frames * 10)
    res.values["wake_frame_ms"] = _per_call_ms(lambda: wake.score(next(it)), 100)
    it2 = iter(frames * 10)
    res.values["vad_frame_ms"] = _per_call_ms(lambda: vad.is_speech(next(it2)), 100)

    # Idle CPU: CPU time (all threads) spent on 10 s of audio, as a share of the whole machine.
    cpu0 = proc.cpu_times()
    for f in frames[:125]:
        wake.score(f)
    cpu1 = proc.cpu_times()
    used = (cpu1.user - cpu0.user) + (cpu1.system - cpu0.system)
    res.values["idle_cpu_pct"] = used / 10.0 / (psutil.cpu_count() or 1) * 100

    phrases = iter(ROUTE_PHRASES * 50)
    res.values["route_ms"] = _per_call_ms(lambda: fast_path(next(phrases)), 200)

    if stt is not None:
        audio, source = speech_sample(cfg)
        res.notes.append(f"Whisper timed on {len(audio) / 16000:.1f} s of {source}.")
        stt.transcribe(audio)  # warm-up
        times = [stt.transcribe(audio)[1] for _ in range(3)]
        res.values["stt_s"] = statistics.median(times)
        res.values["after_speech_s"] = (cfg.record.end_silence_s + res.values["stt_s"]
                                        + res.values["route_ms"] / 1000)
    try:
        tts_s, used_voice = tts_time(cfg)
        res.values["tts_s"] = tts_s
        res.notes.append(f"Reply voice timed with {used_voice}.")
    except Exception as e:  # no voice installed or the cloud is unreachable: not a bench failure
        res.notes.append(f"Reply voice not timed: {e}")
    res.values["ram_mb"] = proc.memory_info().rss / 1e6
    res.notes.append(f"{psutil.cpu_count()} logical CPUs; speech recognition on {cfg.stt.cpu_threads} threads.")
    return res


def _git_commit() -> str | None:
    try:
        r = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=PROJECT_ROOT, capture_output=True,
                           text=True, timeout=5, check=False)
        return r.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def save(res: BenchResult, path: Path = BENCH_LOG, quick: bool = False) -> dict | None:
    """Appends this run; returns the previous run of the same kind, for comparison."""
    previous = None
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if entry.get("quick", False) == quick:
                previous = entry
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {"ts": datetime.now().astimezone().isoformat(timespec="seconds"), "commit": _git_commit(),
             "quick": quick, "values": {k: round(v, 4) for k, v in res.values.items()}}
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
    return previous


def format_result(res: BenchResult, previous: dict | None = None) -> str:
    lines = [f"{'measure':<16}{'value':>9}    {'budget':>7}    {'':<4}{'last run':>10}  what"]
    prev = (previous or {}).get("values", {})
    for name, (budget, unit, what) in BUDGETS.items():
        if name not in res.values:
            continue
        v = res.values[name]
        mark = "OVER" if v > budget else "ok"
        last = f"{prev[name]:.2f}" if name in prev else "-"
        lines.append(f"{name:<16}{v:>9.2f} {unit:<2} {budget:>7.1f} {unit:<2} {mark:<4}{last:>10}  {what}")
    lines += res.notes
    over = res.over_budget()
    lines.append("All within budget." if not over else f"Over budget: {', '.join(over)}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Real commands from commands.jsonl
# ---------------------------------------------------------------------------

STAGE_ORDER = ["record", "stt", "brain", "tools", "after_speech", "reply", "total"]


def summarise_log(entries: Iterable[dict]) -> dict[str, dict[str, list[float]]]:
    """route -> stage -> seconds, from entries that have timings."""
    out: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for e in entries:
        t = e.get("timings")
        if not isinstance(t, dict):
            continue
        route = e.get("route") or e.get("outcome") or "?"
        for stage, v in t.items():
            if isinstance(v, (int, float)):
                out[route][stage].append(float(v))
    return out


def _p(values: list[float], q: float) -> float:
    s = sorted(values)
    return s[min(len(s) - 1, round(q * (len(s) - 1)))]


def format_log_summary(summary: dict[str, dict[str, list[float]]]) -> str:
    if not summary:
        return "No timed commands in logs/commands.jsonl yet. Use Jarvis by voice for a while first."
    lines = []
    for route, stages in sorted(summary.items()):
        n = max(len(v) for v in stages.values())
        lines.append(f"{route} ({n} commands)          median      p90")
        names = [s for s in STAGE_ORDER if s in stages] + sorted(set(stages) - set(STAGE_ORDER))
        for s in names:
            v = stages[s]
            lines.append(f"  {s:<20}{statistics.median(v):>8.2f}s {_p(v, 0.9):>8.2f}s")
    return "\n".join(lines)

