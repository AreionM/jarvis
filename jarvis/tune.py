"""Tuning from your own history in logs/commands.jsonl.

`jarvis tune wake`: compares wake-word scores of real commands with likely
false triggers (nothing said, nothing understood) and suggests a threshold.
`jarvis tune mishears`: game names Jarvis couldn't find, with a suggested
[games.aliases] line for each.
"""

from __future__ import annotations

import json
import statistics
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from .config import LOG_DIR
from .fuzzy import best_match


def read_log(path: Path = LOG_DIR / "commands.jsonl") -> list[dict]:
    if not path.exists():
        return []
    entries = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return entries


def _is_false_trigger(e: dict) -> bool:
    return e.get("outcome") == "no_speech" or e.get("route") == "empty" or (
        e.get("route") == "claude" and not e.get("tools") and e.get("reply") == "Didn't catch that."
    )


def _is_real(e: dict) -> bool:
    return bool(e.get("tools")) and e.get("route") in ("fast", "claude", "offline")


@dataclass
class WakeAdvice:
    real: list[float]
    false: list[float]
    current: float
    suggested: float | None
    note: str


def _pct(values: list[float], q: float) -> float:
    values = sorted(values)
    i = min(len(values) - 1, max(0, round(q * (len(values) - 1))))
    return values[i]


def advise_wake(entries: Iterable[dict], current: float, model: str = "hey_jarvis") -> WakeAdvice:
    """Suggests [wake] threshold from the scores of the main detector only (the bare "Jarvis"
    detector has its own threshold). Older entries have no wake_phrase and count as the main one."""
    real, false = [], []
    for e in entries:
        score = e.get("wake_score")
        if not isinstance(score, (int, float)):
            continue  # typed command or hotkey
        if e.get("wake_phrase", model) != model:
            continue
        if e.get("outcome") == "wake_rejected" or _is_false_trigger(e):
            false.append(float(score))
        elif _is_real(e):
            real.append(float(score))
    if len(real) < 5:
        return WakeAdvice(real, false, current, None, "Not enough commands yet; use Jarvis for a few days first.")
    if not false:
        return WakeAdvice(real, false, current, None, "No false triggers logged. If it misses you, lower the threshold.")
    low_real = _pct(real, 0.05)  # nearly all real commands score above this
    high_false = _pct(false, 0.9)  # most false triggers score below this
    if high_false < low_real:
        suggested = round((high_false + low_real) / 2, 2)
        note = "Real commands and false triggers are well separated."
    else:
        # Overlap: favour not missing real commands, but cut the worst false triggers.
        suggested = round(max(current, statistics.median(false)), 2)
        note = ("Real commands and false triggers overlap, so no threshold removes them all. "
                "Consider a different mic position or the Discord mute option.")
    suggested = min(max(suggested, 0.2), 0.95)
    return WakeAdvice(real, false, current, suggested, note)


@dataclass
class Mishear:
    heard: str
    count: int
    guess: str | None


def find_mishears(entries: Iterable[dict], game_names: list[str]) -> list[Mishear]:
    heard: Counter[str] = Counter()
    for e in entries:
        for t in e.get("tools") or []:
            if t.get("tool") == "launch_game" and not t.get("ok"):
                name = str((t.get("args") or {}).get("name", "")).strip().lower()
                if name:
                    heard[name] += 1
    out = []
    for name, count in heard.most_common():
        guess = best_match(name, game_names, min_score=0.4)
        out.append(Mishear(name, count, guess[0] if guess else None))
    return out


def print_wake(advice: WakeAdvice) -> None:
    print(f"Real commands: {len(advice.real)}, likely false triggers: {len(advice.false)}")
    if advice.real:
        print(f"  real scores:  min {min(advice.real):.2f}, median {statistics.median(advice.real):.2f}")
    if advice.false:
        print(f"  false scores: median {statistics.median(advice.false):.2f}, max {max(advice.false):.2f}")
    print(advice.note)
    if advice.suggested is not None and advice.suggested != advice.current:
        print(f"Suggestion: in config.toml set [wake] threshold = {advice.suggested} (now {advice.current}).")
    elif advice.suggested is not None:
        print(f"The current threshold ({advice.current}) looks right.")


def print_mishears(found: list[Mishear]) -> None:
    if not found:
        print("No failed game launches logged.")
        return
    print("Game names Jarvis couldn't find. Add the ones you meant to [games.aliases] in config.toml:\n")
    for m in found:
        line = f'"{m.heard}" = "{m.guess}"' if m.guess else f'"{m.heard}" = "<which game?>"'
        print(f"  {line}    # heard {m.count}x")
