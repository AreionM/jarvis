"""The numbers behind the recap, gathered while Jarvis runs (a background thread, a few
milliseconds a minute) and kept in state/briefing/stats.json for [briefing] keep_days days.

- play time: Steam keeps only lifetime totals, so a snapshot each hour lets the recap work out
  hours per day (today's total minus yesterday's).
- temperatures: GPU and CPU peaks per day and per hour (LibreHardwareMonitor or HWiNFO, the same
  sources as "what's my GPU temp"). Nothing is recorded if neither is running.
- songs: Spotify only remembers your last 50 plays, so they are collected every 30 minutes.

Everything else in the recap (what you asked, wake misfires, restarts) is read from logs/.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import Counter
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from ..config import LOG_DIR
from .store import BRIEFING_DIR, read_json, write_json

log = logging.getLogger(__name__)

STATS_FILE = BRIEFING_DIR / "stats.json"


def _day(t: datetime) -> str:
    return t.strftime("%Y-%m-%d")


class Stats:
    """state/briefing/stats.json, read and written under one lock."""

    def __init__(self, path: Path = STATS_FILE, keep_days: int = 30):
        self.path, self.keep_days = path, keep_days
        self._lock = threading.Lock()
        self._data: dict[str, Any] | None = None

    def data(self) -> dict[str, Any]:
        with self._lock:
            if self._data is None:
                d = read_json(self.path, {})
                self._data = d if isinstance(d, dict) else {}
                for key in ("playtime", "names", "health"):
                    self._data.setdefault(key, {})
                self._data.setdefault("plays", [])
                self._data.setdefault("sessions", [])
            return self._data

    def snapshot(self) -> dict[str, Any]:
        """A copy for readers on other threads (the recap), taken under the lock."""
        d = self.data()
        with self._lock:
            return json.loads(json.dumps(d))

    def save(self, today: date) -> None:
        d = self.data()
        with self._lock:
            cutoff = (today - timedelta(days=self.keep_days + 1)).isoformat()
            for key in ("playtime", "health"):
                d[key] = {k: v for k, v in d[key].items() if k >= cutoff}
            d["plays"] = [p for p in d["plays"] if p.get("at", "") >= cutoff][-5000:]
            d["sessions"] = [x for x in d["sessions"] if x.get("end", "") >= cutoff][-2000:]
            write_json(self.path, d)

    # -- recording -------------------------------------------------------------------------------

    def snapshot_playtime(self, now: datetime, minutes: dict[str, int], names: dict[str, str]) -> None:
        d = self.data()
        with self._lock:
            d["playtime"][_day(now)] = {k: v for k, v in minutes.items() if v}
            d["names"].update(names)

    def record_game(self, now: datetime, app: str | None, name: str = "", gap_s: float = 180) -> bool:
        """Note that `app` is running at `now` (None: no game). A session grows while the same game
        keeps being seen; a gap longer than gap_s (Jarvis off, PC asleep) starts a new one.
        Returns True if anything changed."""
        d = self.data()
        stamp = now.isoformat(timespec="seconds")
        with self._lock:
            sessions = d["sessions"]
            last = sessions[-1] if sessions else None
            if app is None:
                return False
            if last and last.get("app") == app:
                try:
                    gap = (now - datetime.fromisoformat(last["end"])).total_seconds()
                except (KeyError, ValueError):
                    gap = gap_s + 1
                if 0 <= gap <= gap_s:
                    last["end"] = stamp
                    return True
            sessions.append({"app": app, "name": name, "start": stamp, "end": stamp})
            if name:
                d["names"][app] = name
            return True

    def record_temps(self, now: datetime, gpu: float | None, cpu: float | None) -> None:
        d = self.data()
        with self._lock:
            day = d["health"].setdefault(_day(now), {})
            for kind, value in (("gpu", gpu), ("cpu", cpu)):
                if value is None or not 0 < value < 150:
                    continue
                v = round(value)
                day[f"{kind}_peak"] = max(day.get(f"{kind}_peak", 0), v)
                hours = day.setdefault(f"{kind}_hours", {})
                hours[str(now.hour)] = max(hours.get(str(now.hour), 0), v)

    def record_plays(self, items: list[dict[str, Any]]) -> int:
        """Merge Spotify recently-played items ({played_at, track}); returns how many were new."""
        d = self.data()
        with self._lock:
            have = {p.get("id") for p in d["plays"]}
            new = 0
            for it in items:
                t = it.get("track") or {}
                at = str(it.get("played_at") or "")
                if not at or at in have or not t.get("name"):
                    continue
                try:  # Spotify gives UTC; keep local time so days line up with the rest
                    local = datetime.fromisoformat(at.replace("Z", "+00:00")).astimezone().replace(tzinfo=None)
                except ValueError:
                    continue
                artists = ", ".join(a.get("name", "") for a in t.get("artists") or [])
                d["plays"].append({"id": at, "at": local.isoformat(timespec="seconds"), "track": t["name"], "artist": artists,
                                   "ms": int(t.get("duration_ms") or 0)})
                have.add(at)
                new += 1
            d["plays"] = sorted(d["plays"], key=lambda p: p["at"])
            return new


class Sampler:
    """Runs the recording on a timer while Jarvis runs. Each source is optional."""

    def __init__(self, stats: Stats, *, temps: Callable[[], tuple[float | None, float | None]] | None = None,
                 playtime: Callable[[], tuple[dict[str, int], dict[str, str]]] | None = None,
                 plays: Callable[[], list[dict[str, Any]]] | None = None,
                 game: Callable[[], tuple[str, str] | None] | None = None, now=datetime.now):
        self.stats, self._temps, self._playtime, self._plays, self._now = stats, temps, playtime, plays, now
        self._game = game  # (app_id, name) of the game running now, or None
        self.stop = threading.Event()
        self._next = {"temps": 0.0, "playtime": 0.0, "plays": 0.0}
        self._temps_fail = 0

    def start(self) -> threading.Thread:
        t = threading.Thread(target=self.run, name="briefing-stats", daemon=True)
        t.start()
        return t

    def tick(self, mono: float) -> None:
        now = self._now()
        dirty = False
        if self._temps and mono >= self._next["temps"]:
            try:
                gpu, cpu = self._temps()
                self._temps_fail = 0 if gpu is not None or cpu is not None else self._temps_fail + 1
                self.stats.record_temps(now, gpu, cpu)
                dirty = True
            except Exception as e:
                self._temps_fail += 1
                log.debug("Temperatures: %s", e)
            # No sensor source: look again every 2 minutes instead of every minute, so a monitor
            # started later is picked up soon.
            self._next["temps"] = mono + (60 if self._temps_fail < 3 else 120)
        if self._playtime and mono >= self._next["playtime"]:
            try:
                minutes, names = self._playtime()
                self.stats.snapshot_playtime(now, minutes, names)
                dirty = True
            except Exception as e:
                log.debug("Play time snapshot: %s", e)
            self._next["playtime"] = mono + 3600
        if self._game:  # every tick (30 s): which game is running, for exact play time
            try:
                g = self._game()
                if self.stats.record_game(now, g[0] if g else None, g[1] if g else ""):
                    dirty = dirty or mono >= self._next.get("game_save", 0.0)
            except Exception as e:
                log.debug("Running game: %s", e)
            if dirty:
                self._next["game_save"] = mono + 300  # sessions are saved every 5 minutes at most
        if self._plays and mono >= self._next["plays"]:
            try:
                if self.stats.record_plays(self._plays()):
                    dirty = True
            except Exception as e:
                log.debug("Spotify plays: %s", e)
            self._next["plays"] = mono + 1800
        if dirty:
            try:
                self.stats.save(now.date())
            except OSError as e:
                log.warning("Couldn't save briefing stats: %s", e)

    def run(self) -> None:
        while not self.stop.is_set():
            self.tick(time.monotonic())
            self.stop.wait(30)


# -- the recap ------------------------------------------------------------------------------------

def session_minutes(stats: dict[str, Any], day: date) -> dict[str, int] | None:
    """{app_id: minutes} from the game sessions Jarvis saw on `day` (split at midnight); None when
    Jarvis wasn't watching that day at all (no sessions recorded yet, or none from before it)."""
    sessions = stats.get("sessions") or []
    if not sessions or sessions[0].get("start", "9999") >= (day + timedelta(days=1)).isoformat():
        return None
    lo = datetime.combine(day, datetime.min.time())
    hi = lo + timedelta(days=1)
    out: dict[str, float] = {}
    for x in sessions:
        try:
            a, b = datetime.fromisoformat(x["start"]), datetime.fromisoformat(x["end"])
        except (KeyError, ValueError):
            continue
        secs = (min(b, hi) - max(a, lo)).total_seconds()
        if secs > 0:
            out[x["app"]] = out.get(x["app"], 0) + secs / 60
    return {k: round(v) for k, v in out.items() if round(v) > 0}


def played_last(stats: dict[str, Any], end: date, days: int = 30) -> tuple[dict[str, int], str]:
    """({app_id: minutes} over the `days` days before `end`, the first day Jarvis tracked play
    time, or "" if it never has). Days before tracking started count as nothing, so the caller
    should say "since <date>" until a full span exists."""
    snaps = stats.get("playtime") or {}
    starts = [k for k in snaps] + [x.get("start", "")[:10] for x in stats.get("sessions") or [] if x.get("start")]
    since = min(starts) if starts else ""
    span = [end - timedelta(days=i) for i in range(days, 0, -1)]
    total: dict[str, int] = {}
    for minutes in played_per_day(stats, span).values():
        for app, m in minutes.items():
            total[app] = total.get(app, 0) + m
    return total, since


def played_per_day(stats: dict[str, Any], days: list[date]) -> dict[str, dict[str, int]]:
    """{day: {app_id: minutes played that day}}: the larger of Steam's play-time difference
    between daily snapshots and the sessions Jarvis saw. A day with neither has no number
    (unknown, not zero)."""
    snaps = stats.get("playtime") or {}
    out: dict[str, dict[str, int]] = {}
    for d in days:
        seen = session_minutes(stats, d)
        if seen:  # a day Jarvis wasn't running stays unknown rather than zero
            out[d.isoformat()] = dict(seen)
        today, before = snaps.get(d.isoformat()), None
        for back in range(1, 4):  # Jarvis may not have run every day: the last snapshot before it
            before = snaps.get((d - timedelta(days=back)).isoformat())
            if before is not None:
                break
        if today is None or before is None:
            continue
        diff = {a: m - before.get(a, 0) for a, m in today.items() if m - before.get(a, 0) > 0}
        merged = out.setdefault(d.isoformat(), {})
        for a, m in diff.items():
            merged[a] = max(merged.get(a, 0), m)
    return out


def _norm_command(text: str) -> str:
    t = re.sub(r"[^a-z0-9' ]+", " ", text.lower())
    t = re.sub(r"^(?:hey |ok |okay )?jarvis\b", " ", t)
    return " ".join(t.split())


def commands_between(path: Path, start: datetime, end: datetime) -> dict[str, Any]:
    """What you asked Jarvis: count, the most asked, what failed, and false wakes."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()[-20000:]
    except OSError:
        lines = []
    asked: Counter[str] = Counter()
    total = failed = misfires = 0
    for line in lines:
        try:
            e = json.loads(line)
            when = datetime.fromisoformat(e["ts"]).replace(tzinfo=None)
        except (ValueError, KeyError, TypeError):
            continue
        if not start <= when < end:
            continue
        if e.get("outcome") == "no_speech" or e.get("route") == "empty":
            misfires += 1  # woke but nothing (or only chatter) followed
            continue
        if e.get("outcome") == "wake_rejected" or e.get("route") == "confirm" or not e.get("text"):
            continue
        total += 1
        if e.get("outcome") == "failed":
            failed += 1
        asked[_norm_command(e["text"])] += 1
    return {"total": total, "failed": failed, "misfires": misfires,
            "top": [{"text": t, "n": n} for t, n in asked.most_common(5) if t]}


def restarts_between(log_dir: Path, start: datetime, end: datetime) -> int:
    """Times the watchdog had to bring Jarvis back (from logs/jarvis.log*)."""
    n = 0
    for f in sorted(log_dir.glob("jarvis.log*")):
        try:
            for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
                if "Jarvis stopped unexpectedly" not in line:
                    continue
                try:
                    when = datetime.strptime(line[:19], "%Y-%m-%d %H:%M:%S")
                except ValueError:
                    continue
                if start <= when < end:
                    n += 1
        except OSError:
            continue
    return n


def recap(stats: dict[str, Any], start: datetime, end: datetime, log_dir: Path = LOG_DIR,
          game_names: dict[str, str] | None = None) -> dict[str, Any]:
    """The recap for [start, end): play time per day and per game, songs, commands, PC health."""
    days = [start.date() + timedelta(days=i) for i in range((end.date() - start.date()).days or 1)]
    per_day = played_per_day(stats, days)
    names = {**(stats.get("names") or {}), **(game_names or {})}
    by_game: Counter[str] = Counter()
    for minutes in per_day.values():
        for app, m in minutes.items():
            by_game[app] += m
    daily = [{"date": d.isoformat(), "minutes": sum(per_day[d.isoformat()].values()) if d.isoformat() in per_day else None}
             for d in days]
    lo, hi = start.isoformat(timespec="seconds"), end.isoformat(timespec="seconds")
    plays = [p for p in stats.get("plays") or [] if lo <= p.get("at", "") < hi]
    songs = Counter((p["track"], p.get("artist", "")) for p in plays)
    health_days = [(stats.get("health") or {}).get(d.isoformat()) or {} for d in days]
    peaks = {k: max((h.get(f"{k}_peak", 0) for h in health_days), default=0) or None for k in ("gpu", "cpu")}

    def hourly(kind: str) -> list[int | None]:
        last = health_days[-1] if health_days else {}
        hours = last.get(f"{kind}_hours") or {}
        return [hours.get(str(h)) for h in range(24)]

    return {
        "from": start.isoformat(timespec="minutes"), "to": end.isoformat(timespec="minutes"),
        "played_min": sum(by_game.values()) if per_day else None,
        "daily": daily,
        "games": [{"app_id": a, "name": names.get(a, f"App {a}"), "minutes": m} for a, m in by_game.most_common(6)],
        "songs_n": len(plays), "songs_min": round(sum(p.get("ms", 0) for p in plays) / 60000),
        "top_songs": [{"track": t, "artist": a, "n": n} for (t, a), n in songs.most_common(5)],
        "commands": commands_between(log_dir / "commands.jsonl", start, end),
        "restarts": restarts_between(log_dir, start, end),
        "gpu_peak": peaks["gpu"], "cpu_peak": peaks["cpu"],
        "gpu_hours": hourly("gpu"), "cpu_hours": hourly("cpu"),
    }
