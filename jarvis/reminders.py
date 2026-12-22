"""Reminders you ask Jarvis for ("remind me to call the bank at ten"). Kept on this PC in
state/reminders.json. A reminder with a time is said out loud when it comes due; one without a
time ("remind me to return the mic stand") just waits on the briefing until you say it's done.

Claude turns the spoken time into a local date and time (it gets the current date and time with
every command), so this file only ever sees "2026-12-22T10:00" or "2026-12-24"."""

from __future__ import annotations

import json
import logging
import re
import threading
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from .config import PROJECT_ROOT
from .tools.base import Result, ToolError

log = logging.getLogger(__name__)

MAX_OPEN = 100
MAX_LEN = 160
KEEP_DONE_DAYS = 30
_STOP = {"the", "a", "an", "to", "my", "me", "i", "about", "remind", "reminder", "that", "for", "of", "it", "is"}


@dataclass
class Reminder:
    id: int
    text: str
    # "2026-12-22T10:00" (a time: said out loud when due), "2026-12-24" (a day) or "" (no date).
    when: str = ""
    made: str = ""
    source: str = "voice"  # later also "discord"
    said: bool = False  # announced when it came due
    done: str = ""  # when it was marked done or cancelled ("" while open)

    @property
    def due(self) -> datetime | None:
        """The moment it is due: its time, or the start of its day, or None."""
        if not self.when:
            return None
        try:
            if "T" in self.when:
                return datetime.fromisoformat(self.when).replace(tzinfo=None)
            return datetime.combine(date.fromisoformat(self.when), datetime.min.time())
        except ValueError:
            return None

    @property
    def has_time(self) -> bool:
        return "T" in self.when


def parse_when(when: str, now: datetime) -> str:
    """Normalise Claude's date/time to "YYYY-MM-DDTHH:MM", "YYYY-MM-DD" or "". A time that has
    already passed today with no date means the next day ("at nine" said at ten at night)."""
    when = (when or "").strip()
    if not when:
        return ""
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", when)  # a bare time
    if m:
        t = now.replace(hour=int(m[1]), minute=int(m[2]), second=0, microsecond=0)
        if t <= now:
            t += timedelta(days=1)
        return t.strftime("%Y-%m-%dT%H:%M")
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", when):
            return date.fromisoformat(when).isoformat()
        t = datetime.fromisoformat(when.replace("Z", "")).replace(tzinfo=None)
        return t.strftime("%Y-%m-%dT%H:%M")
    except ValueError as e:
        raise ToolError("I didn't get when that should be.") from e


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _STOP}


def say_clock(t: datetime) -> str:
    """ "10 AM", "6:30 PM" (easy for every voice to say)."""
    h = t.hour % 12 or 12
    half = "AM" if t.hour < 12 else "PM"
    return f"{h} {half}" if t.minute == 0 else f"{h}:{t:%M} {half}"


def spoken_time(r: Reminder, now: datetime) -> str:
    """ "at 10 AM", "tomorrow at 6:30 PM", "on Thursday", "" """
    due = r.due
    if due is None:
        return ""
    days = (due.date() - now.date()).days
    clock = say_clock(due) if r.has_time else ""
    if days == 0:
        day = "today" if not clock else ""
    elif days == 1:
        day = "tomorrow"
    elif 1 < days < 7:
        day = f"on {due:%A}"
    else:
        day = f"on {due:%d %B}".replace(" 0", " ")
    return " ".join(x for x in (day, f"at {clock}" if clock else "") if x)


class Reminders:
    def __init__(self, path: Path = PROJECT_ROOT / "state" / "reminders.json", now=datetime.now):
        self.path = path
        self._now = now
        self._lock = threading.Lock()
        self._items: list[Reminder] | None = None
        self._stamp: tuple[int, int] | None = None  # (mtime_ns, size) of the file we last read or wrote
        self._unread = False  # the file exists but couldn't be read

    # -- storage ---------------------------------------------------------------

    def _file_stamp(self) -> tuple[int, int] | None:
        try:
            st = self.path.stat()
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def _load(self) -> list[Reminder]:
        # Another process (`jarvis do`, the CLI) may have changed the file: read it again then.
        stamp = self._file_stamp()
        if self._items is None or stamp != self._stamp:
            if stamp is None:  # no file yet
                self._items, self._stamp, self._unread = [], None, False
                return self._items
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                fields = set(Reminder.__dataclass_fields__)
                self._items = [Reminder(**{k: v for k, v in r.items() if k in fields}) for r in raw
                               if isinstance(r, dict) and r.get("text")]
                self._stamp, self._unread = stamp, False
            except (OSError, ValueError, TypeError, AttributeError) as e:
                # Busy (another process mid-write) or damaged: keep what we had, try again next time,
                # and don't write over a file we couldn't read.
                log.warning("Couldn't read %s: %s", self.path, e)
                self._unread = True
                if self._items is None:
                    self._items = []
        return self._items

    def _save(self) -> None:
        # Uses the list the caller just changed; reloading here would drop that change.
        if self._unread:
            raise ToolError("I couldn't read your reminders file, so I left it alone.")
        items = self._items or []
        cutoff = (self._now() - timedelta(days=KEEP_DONE_DAYS)).isoformat(timespec="seconds")
        self._items = [r for r in items if not r.done or r.done >= cutoff]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps([asdict(r) for r in self._items], ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)
        self._stamp = self._file_stamp()

    # -- reading -----------------------------------------------------------------

    def open(self) -> list[Reminder]:
        """Open reminders, soonest first; ones without a date last."""
        with self._lock:
            items = [r for r in self._load() if not r.done]
        far = datetime.max
        return sorted(items, key=lambda r: (r.due or far, r.id))

    def done_since(self, since: datetime) -> list[Reminder]:
        with self._lock:
            start = since.isoformat(timespec="seconds")
            return [r for r in self._load() if r.done and r.done >= start]

    def coming_due(self) -> list[Reminder]:
        """Timed reminders whose moment has come and that haven't been said yet."""
        now = self._now()
        with self._lock:
            return [r for r in self._load() if not r.done and not r.said and r.has_time and r.due and r.due <= now]

    def mark_said(self, ids: list[int]) -> None:
        with self._lock:
            for r in self._load():
                if r.id in ids:
                    r.said = True
            self._save()

    # -- the tool ------------------------------------------------------------------

    def __call__(self, action: str, text: str = "", when: str = "") -> Result:
        if action == "add":
            return self.add(text, when)
        if action == "list":
            return self.describe()
        if action == "done":
            return self.finish(text)
        raise ToolError(f"Unknown reminder action {action!r}.")

    def add(self, text: str, when: str = "", source: str = "voice") -> Result:
        text = " ".join(text.split()).strip(" .")
        text = re.sub(r"^(?:to|that)\s+", "", text, flags=re.IGNORECASE)
        if len(text) < 2:
            raise ToolError("What should I remind you about?")
        if len(text) > MAX_LEN:
            raise ToolError("That's too long for a reminder. Keep it short.")
        now = self._now()
        at = parse_when(when, now)
        with self._lock:
            items = self._load()
            if sum(1 for r in items if not r.done) >= MAX_OPEN:
                raise ToolError("You have too many reminders. Clear some first.")
            r = Reminder(id=max((x.id for x in items), default=0) + 1, text=text, when=at,
                         made=now.isoformat(timespec="seconds"), source=source)
            items.append(r)
            self._save()
        said = spoken_time(r, now)
        return Result.done(f"I'll remind you {said}." if said else "Noted. It'll be on your briefing.", news=True)

    def finish(self, what: str) -> Result:
        want = _words(what)
        with self._lock:
            items = [r for r in self._load() if not r.done]
            scored = sorted(((len(want & _words(r.text)), -r.id, r) for r in items), key=lambda t: t[:2], reverse=True)
            if not items:
                raise ToolError("You don't have any reminders.")
            if want and (not scored or scored[0][0] == 0):
                raise ToolError("I can't find a reminder like that.")
            r = scored[0][2] if want else items[-1]
            r.done = self._now().isoformat(timespec="seconds")
            self._save()
        return Result.done(f"Done: {r.text}.", news=True)

    def describe(self) -> Result:
        items = self.open()
        if not items:
            return Result.done("You have no reminders.", news=True)
        now = self._now()
        said = [f"{r.text} {spoken_time(r, now)}".strip() for r in items[:4]]
        more = f", and {len(items) - 4} more" if len(items) > 4 else ""
        return Result.done("Reminders: " + "; ".join(said) + more + ".", news=True)
