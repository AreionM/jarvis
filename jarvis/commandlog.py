"""Append-only log of every command, one JSON object per line.

Kept from day one so later habit features (v1.3) have real history to learn from.
Lives in logs/, which git ignores, and never leaves the PC.
"""

from __future__ import annotations

import json
from datetime import datetime


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")
from pathlib import Path
from typing import Any

from .config import LOG_DIR


class CommandLog:
    def __init__(self, path: Path = LOG_DIR / "commands.jsonl"):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, **fields: Any) -> None:
        # A caller may pass ts= to stamp when the command happened rather than when it was logged.
        entry = {"ts": now(), **fields}
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
