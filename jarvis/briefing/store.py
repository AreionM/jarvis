"""Where the briefing keeps things: state/briefing/ on this PC (git ignores state/).

- issues/<date>.json and <date>.html: past briefings, kept [briefing] keep_days days.
- stats.json: what the recap needs and nothing else can tell later (daily play-time snapshots,
  temperature peaks, songs played), sampled while Jarvis runs.
- offer.json: which day the briefing was last offered, so it is offered once a day.
"""

from __future__ import annotations

import json
import threading
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from ..config import PROJECT_ROOT

BRIEFING_DIR = PROJECT_ROOT / "state" / "briefing"
_lock = threading.Lock()


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, data: Any) -> None:
    with _lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        for attempt in range(5):  # Windows refuses while another thread has the file open
            try:
                tmp.replace(path)
                return
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.05)


def prune_issues(folder: Path, keep_days: int, today: date) -> int:
    """Delete issues older than keep_days. Returns how many files went."""
    cutoff = (today - timedelta(days=keep_days)).isoformat()
    gone = 0
    for f in folder.glob("*.*"):
        if f.suffix in (".json", ".html") and f.stem[:10] < cutoff and f.stem[:4].isdigit():
            try:
                f.unlink()
                gone += 1
            except OSError:
                pass
    return gone
