"""`jarvis voice compare`: every voice you can use, saying the same lines, as WAV files plus a
page with play buttons so you can listen side by side. Writes to voice-samples/ (git-ignored)."""

from __future__ import annotations

import html
import time
import wave
from collections.abc import Callable
from pathlib import Path

import numpy as np

from .config import PROJECT_ROOT, Config
from .tts import CLOUD_ENGINES, PRESETS, Choice, TTSError, make_engine

SAMPLES_DIR = PROJECT_ROOT / "voice-samples"

LINES = [
    "Good evening. All systems are running.",
    "Playing Discover Weekly.",
    "Launching Helldivers 2. Have fun.",
    "Spotify wasn't open, so I started it. Playing your liked songs.",
]

# British voices first: that's the one Aaron is leaning towards.
LOCAL_CANDIDATES = [Choice(*PRESETS[n]) for n in ("george", "daniel", "lewis", "fable", "alan")]


def candidates(cfg: Config) -> list[Choice]:
    out = list(LOCAL_CANDIDATES)
    for engine in CLOUD_ENGINES:
        out.append(Choice(engine, cfg.replies.voice_for(engine)))
    return out


def write_wav(path: Path, audio: np.ndarray, rate: int) -> None:
    pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())


def run(cfg: Config, out: Callable[[str], None] = print, folder: Path = SAMPLES_DIR, factory=make_engine) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    rows: list[tuple[Choice, list[str] | None, str]] = []
    for choice in candidates(cfg):
        engine = factory(choice.engine, choice.voice, cfg.replies)
        problem = engine.problem()
        if problem:
            out(f"  skipped {choice.label}: {problem}")
            rows.append((choice, None, problem))
            continue
        name = choice.label.replace(" ", "_")
        files, stats = [], []
        try:
            for i, line in enumerate(LINES, 1):
                t = time.perf_counter()
                audio, rate = engine.synthesize(line)
                took = time.perf_counter() - t
                write_wav(folder / f"{name}_{i}.wav", audio, rate)
                files.append(f"{name}_{i}.wav")
                stats.append((took, len(audio) / rate))
        except TTSError as e:
            out(f"  failed {choice.label}: {e}")
            rows.append((choice, None, str(e)))
            continue
        first = stats[0][0]
        rtf = sum(s[0] for s in stats) / max(sum(s[1] for s in stats), 1e-9)
        out(f"  {choice.label}: first line ready in {first:.2f}s, speaks {1 / rtf:.1f}x faster than real time")
        rows.append((choice, files, f"first line {first:.2f}s · {1 / rtf:.1f}x real time"))
    page = folder / "index.html"
    page.write_text(_page(rows), encoding="utf-8")
    return page


def _page(rows) -> str:
    head = "".join(f"<th>{html.escape(line)}</th>" for line in LINES)
    body = []
    for choice, files, note in rows:
        cells = "".join(f'<td><audio controls preload="none" src="{f}"></audio></td>' for f in files) if files else \
            f'<td colspan="{len(LINES)}" class="na">{html.escape(note)}</td>'
        speed = f"<br><small>{html.escape(note)}</small>" if files else ""
        body.append(f"<tr><th>{html.escape(choice.label)}{speed}</th>{cells}</tr>")
    return (
        "<!doctype html><meta charset=utf-8><title>Jarvis voices</title>"
        "<style>body{font:15px system-ui;margin:2rem;background:#111;color:#eee}table{border-collapse:collapse}"
        "th,td{padding:.5rem .8rem;border-bottom:1px solid #333;text-align:left;vertical-align:top}"
        ".na{color:#999}small{color:#999;font-weight:400}audio{width:230px}</style>"
        f"<h1>Jarvis voices</h1><table><tr><th></th>{head}</tr>{''.join(body)}</table>"
    )
