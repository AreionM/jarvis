"""Habits, from your own command history (logs/commands.jsonl): "play my usual" and
"launch what I played last". Plain counting, nothing learned or sent anywhere."""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime
from pathlib import Path

from .config import LOG_DIR
from .tools.base import ToolError


def period(hour: int) -> str:
    return "morning" if 5 <= hour < 12 else "afternoon" if 12 <= hour < 17 else "evening" if 17 <= hour < 22 else "night"


def _entries(path: Path):
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for line in lines:
        try:
            e = json.loads(line)
            when = datetime.fromisoformat(e["ts"])
        except (ValueError, KeyError, TypeError):
            continue
        for t in e.get("tools") or []:
            if isinstance(t, dict) and t.get("ok"):
                yield when, t.get("tool"), t.get("args") or {}


class Habits:
    def __init__(self, path: Path = LOG_DIR / "commands.jsonl", now=datetime.now):
        self.path, self._now = path, now

    def usual_playlist(self) -> str:
        """The playlist you play most, counting ones from this time of day double."""
        here = period(self._now().hour)
        counts: Counter[str] = Counter()
        for when, tool, args in _entries(self.path):
            name = str(args.get("name", "")).strip().lower()
            if tool == "play_playlist" and name:
                counts[name] += 2 if period(when.hour) == here else 1
        if not counts:
            raise ToolError("I don't know your usual yet. Play a playlist a few times first.")
        return counts.most_common(1)[0][0]

    def last_game(self) -> str:
        last = ""
        for _, tool, args in _entries(self.path):
            if tool == "launch_game" and args.get("name"):
                last = str(args["name"])
        if not last:
            raise ToolError("I haven't launched a game for you yet.")
        return last
