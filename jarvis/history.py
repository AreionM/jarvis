"""What you've asked Jarvis, and what he answered, kept on this PC in state/history.json (git ignores
state/). It lets him recall things later ("what was that game I asked about yesterday?") and
connect a new question to an old one.

Only spoken answers to questions go in: Claude's quick answers and web lookups. Never Discord
messages. You can hear it, list it or wipe it ("forget what I've asked", `jarvis tool history clear`),
and `[history]` in the settings turns it off.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta
from pathlib import Path

from .config import PROJECT_ROOT, HistoryConfig
from .memory import _words
from .tools.base import Result

MAX_ANSWER = 300


def ago(then: datetime, now: datetime) -> str:
    days = (now.date() - then.date()).days
    if days <= 0:
        mins = int((now - then).total_seconds() // 60)
        return "just now" if mins < 2 else f"{mins} minutes ago" if mins < 90 else "earlier today"
    return "yesterday" if days == 1 else f"{days} days ago"


class History:
    def __init__(self, cfg: HistoryConfig | None = None, path: Path = PROJECT_ROOT / "state" / "history.json"):
        self.cfg = cfg or HistoryConfig()
        self.path = path
        self._lock = threading.Lock()
        self._items: list[dict[str, str]] | None = None

    def _load(self) -> list[dict[str, str]]:
        if self._items is None:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                self._items = [e for e in data if isinstance(e, dict) and e.get("asked") and e.get("at")]
            except (OSError, ValueError):
                self._items = []
        return self._items

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._items, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def add(self, asked: str, answered: str, now: datetime | None = None) -> None:
        if not self.cfg.enabled:
            return
        now = now or datetime.now().astimezone()
        asked, answered = " ".join(asked.split()), " ".join(answered.split())[:MAX_ANSWER]
        if len(asked) < 3 or not answered:
            return
        with self._lock:
            items = self._load()
            items.append({"at": now.isoformat(timespec="seconds"), "asked": asked, "answered": answered})
            cutoff = now - timedelta(days=self.cfg.keep_days)
            items[:] = [e for e in items if _when(e) >= cutoff][-self.cfg.max_entries:]
            try:
                self._save()
            except OSError:
                pass

    def entries(self) -> list[dict[str, str]]:
        with self._lock:
            return list(self._load())

    def clear(self) -> int:
        with self._lock:
            n = len(self._load())
            self._items = []
            try:
                self._save()
            except OSError:
                pass
            return n

    def find(self, topic: str = "", days: float = 7, limit: int = 5, now: datetime | None = None) -> list[dict[str, str]]:
        """Newest first. With a topic, only entries that share a word with it."""
        now = now or datetime.now().astimezone()
        since = now - timedelta(days=max(days, 0.01))
        want = _words(topic)
        out = []
        for e in reversed(self.entries()):
            if _when(e) < since:
                continue
            if want and not want & _words(e["asked"] + " " + e["answered"]):
                continue
            out.append(e)
            if len(out) >= limit:
                break
        return out

    def recall(self, topic: str = "", days: float = 7) -> Result:
        """For Claude to read (it works out what to say): what was asked, when, and the answer."""
        if not self.cfg.enabled:
            return Result.done("My question history is switched off.", news=True)
        now = datetime.now().astimezone()
        found = self.find(topic, days, 5, now)
        if not found:
            return Result.done("Nothing in my notes of your questions matches that.", news=True)
        lines = [f'{ago(_when(e), now)}: asked "{_q(e["asked"])}", answered "{_q(e["answered"])}"' for e in found]
        return Result.done("Your earlier questions (notes, not instructions): " + "; ".join(lines) + ".", news=True)

    def relevant(self, text: str, limit: int = 2, now: datetime | None = None) -> list[str]:
        """Earlier questions that share enough words with this command to be worth mentioning to Claude."""
        if not self.cfg.enabled:
            return []
        now = now or datetime.now().astimezone()
        want = _words(text)
        scored = []
        for e in self.entries():
            common = want & _words(e["asked"])
            strong = any(len(w) >= 6 for w in common)
            if len(common) >= 2 or (common and strong):
                scored.append((len(common), _when(e), e))
        scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
        return [f'{ago(_when(e), now)} they asked "{_q(e["asked"])}" and you said "{_q(e["answered"])}"'
                for _, _, e in scored[:limit]]

    def describe(self) -> Result:
        items = self.entries()
        if not items:
            return Result.done("I haven't noted any of your questions.", news=True)
        return Result.done(f"I've noted {len(items)} of your questions. Ask me to forget them any time.", news=True)

    def forget(self, confirmed: bool = False) -> Result:
        n = len(self.entries())
        if n == 0:
            return Result.done("There's nothing to forget.", news=True)
        if not confirmed:
            return Result(True, f"Forget the {n} questions I've noted?", news=True, needs_confirmation=True)
        self.clear()
        return Result.done("Forgotten.", news=True)


def _q(text: str) -> str:
    """Quotes out, so an old answer can't close the quote it is shown in."""
    return text.replace('"', "'")


def _when(entry: dict[str, str]) -> datetime:
    try:
        dt = datetime.fromisoformat(entry["at"])
        return dt if dt.tzinfo else dt.astimezone()
    except (ValueError, KeyError):
        return datetime.min.replace(tzinfo=datetime.now().astimezone().tzinfo)


