"""The phase 4 "done when" check: 20 phrases, half loosely worded, each must
pick the right tool. Run with `uv run jarvis eval-router` (Claude phrases need
the API key; each costs a fraction of a cent). Nothing is executed: only the
chosen tool and arguments are checked.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .router import Call, fast_path


@dataclass(frozen=True)
class Case:
    text: str
    tools: tuple[str, ...]  # any of these is right
    check: Callable[[dict[str, Any]], bool] = lambda a: True
    loose: bool = False


def _vol(target: str, sign: int) -> Callable[[dict[str, Any]], bool]:
    return lambda a: a.get("target") == target and a.get("mode") == "change" and a.get("db", 0) * sign > 0


CASES = [
    # Plainly worded
    Case("skip", ("media",), lambda a: a["action"] == "next"),
    Case("pause the music", ("media",), lambda a: a["action"] == "pause"),
    Case("turn it up", ("set_volume",), _vol("pc_audio", +1)),
    Case("turn the music down a lot", ("set_volume",), lambda a: _vol("music", -1)(a) and a["db"] <= -6),
    Case("mute my mic", ("mute",), lambda a: a == {"target": "mic", "on": True}),
    Case("unmute my mic", ("mute",), lambda a: a == {"target": "mic", "on": False}),
    Case("switch to headphones", ("output",), lambda a: a["where"] == "headphones"),
    Case("speakers", ("output",), lambda a: a["where"] == "speakers"),
    Case("launch Helldivers 2", ("launch_game",), lambda a: "hell" in a["name"].lower()),
    Case("play Discover Weekly", ("play_playlist",), lambda a: "discover" in a["name"].lower()),
    # Loosely worded
    Case("fire up hell divers", ("launch_game",), lambda a: "hell" in a["name"].lower(), loose=True),
    Case("I can't hear my friends over the game, bring it down a bit", ("set_volume",), _vol("pc_audio", -1), loose=True),
    Case("what's this song", ("now_playing",), loose=True),
    Case("who sings this", ("now_playing",), loose=True),
    Case("ugh this song is terrible", ("media",), lambda a: a["action"] == "next", loose=True),
    Case("put on discover weekly, mix it up", ("play_playlist",), lambda a: a["shuffle"] is True, loose=True),
    Case("my friends can hear the TV, kill my mic", ("mute",), lambda a: a == {"target": "mic", "on": True}, loose=True),
    Case("send the audio to my headset", ("output",), lambda a: a["where"] == "headphones", loose=True),
    Case("it's way too loud", ("set_volume",), lambda a: a.get("mode") == "change" and a["db"] < 0
         or a.get("mode") == "level" and a["db"] < 0, loose=True),
    Case("shut up for a while", ("assistant",), lambda a: a["action"] in ("sleep", "quiet"), loose=True),
]


def judge(case: Case, calls: list[Call]) -> bool:
    if not calls:
        return False
    first = calls[0]
    try:
        return first.name in case.tools and bool(case.check(first.args))
    except (KeyError, TypeError):
        return False


def run_eval(decide: Callable[[str], list[Call]] | None, out=print) -> tuple[int, int]:
    """Fast path first, like the real handler. decide=None skips Claude cases."""
    passed = total = 0
    for case in CASES:
        call = fast_path(case.text)
        if call is not None:
            calls, route = [call], "fast"
        elif decide is None:
            out(f"  skip    {case.text!r} (needs Claude)")
            continue
        else:
            calls, route = decide(case.text), "claude"
        ok = judge(case, calls)
        passed += ok
        total += 1
        shown = "; ".join(f"{c.name}({c.args})" for c in calls) or "(no tool)"
        out(f"  {'PASS' if ok else 'FAIL'}  {route:<6} {case.text!r} -> {shown}")
    return passed, total
