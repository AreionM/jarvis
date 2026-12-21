"""Your own routines: one phrase runs several tool calls in order.

In config.toml:

    [routines]
    "game time" = [
      { tool = "open_app", name = "discord" },
      { tool = "launch_game", name = "Helldivers 2" },
    ]

Say "game time", "run game time", "start game time mode" and so on. Steps use the same
tools Claude has (see `jarvis tool`). A step that needs a spoken yes (shutdown, closing an
app) stops the routine there and asks; put it last.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .router import Call, clean

_PREFIX = re.compile(r"^(?:(?:run|start|do|activate|begin|trigger)\s+)?(?:the\s+|my\s+)?")
_SUFFIX = re.compile(r"\s+(?:routine|mode|please)$")


# Steps that stop to ask for a spoken yes.
ASKS = {("pc", "shutdown"), ("pc", "restart"), ("pc", "quit_game")}


@dataclass(frozen=True)
class Routine:
    name: str
    steps: tuple[Call, ...]


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", clean(text).lower()).split())


def parse_routines(raw: dict[str, Any]) -> dict[str, Routine]:
    """Check the [routines] section; raises ValueError with a plain message on a mistake."""
    routines: dict[str, Routine] = {}
    for name, steps in raw.items():
        key = _norm(name)
        if not key:
            raise ValueError("A routine needs a name.")
        if key in routines:
            raise ValueError(f'Two routines are both called "{key}".')
        if not isinstance(steps, list) or not steps:
            raise ValueError(f'Routine "{name}" must be a list of steps like {{ tool = "open_app", name = "discord" }}.')
        calls = []
        for step in steps:
            if not isinstance(step, dict) or not isinstance(step.get("tool"), str):
                raise ValueError(f'Every step in routine "{name}" needs a tool = "..." entry.')
            args = {k: v for k, v in step.items() if k not in ("tool", "confirmed")}
            calls.append(Call(step["tool"], args))
        for call in calls[:-1]:
            if (call.name, call.args.get("action")) in ASKS or call.name == "close_app":
                raise ValueError(f'In routine "{name}", {call.name} asks for a yes, so it must be the last step.')
        routines[key] = Routine(name, tuple(calls))
    return routines


def find_routine(text: str, routines: dict[str, Routine]) -> Routine | None:
    """The routine a whole command names, or None."""
    if not routines:
        return None
    t = _norm(text)
    if t in routines:  # the exact name always wins, even if it starts with "run" or ends in "mode"
        return routines[t]
    t = _PREFIX.sub("", t)
    t = _SUFFIX.sub("", t)
    t = _SUFFIX.sub("", t)
    return routines.get(t)
