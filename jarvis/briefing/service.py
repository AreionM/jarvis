"""The briefing while Jarvis runs: builds the day's issue ahead of time, decides when to offer it
("Your briefing's ready"), serves and opens the page, and keeps the recap's stats.

Offer rule: the first time you're at the PC on a new day (keyboard or mouse used in the last
minute, after [briefing] offer_from_hour), once a day. It waits while a Steam game runs or an app
in [briefing] call_apps is using the microphone (a Discord call), then asks when that ends.
"""

from __future__ import annotations

import logging
import sys
import threading
import time
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from typing import Any

from ..config import LOG_DIR, Config
from ..tools.base import Result, ToolError
from .build import ISSUES_DIR, ON_SCREEN, Sources, build, is_weekly, save_issue
from .page import PageServer, open_window, write_html
from .stats import Sampler, Stats
from .store import BRIEFING_DIR, read_json, write_json

log = logging.getLogger(__name__)

OFFER_FILE = BRIEFING_DIR / "offer.json"
ACTIVE_S = 60.0  # input this recent means you're at the PC
FRESH_S = 3 * 3600  # an issue older than this is rebuilt when asked for


def idle_seconds() -> float:
    """Seconds since the last keyboard or mouse input on this PC (Windows). 0 elsewhere."""
    if sys.platform != "win32":
        return 0.0
    import ctypes
    from ctypes import wintypes

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

    info = LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        return 0.0
    now = ctypes.windll.kernel32.GetTickCount() & 0xFFFFFFFF
    return ((now - info.dwTime) & 0xFFFFFFFF) / 1000.0


def apps_using_mic() -> list[str]:
    """Programs using the microphone right now, from Windows' privacy records (the same list that
    shows the mic icon in the taskbar): their .exe names, lower case."""
    if sys.platform != "win32":
        return []
    import winreg

    base = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"
    using: list[str] = []

    def walk(path: str) -> None:
        try:
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, path)
        except OSError:
            return
        with key:
            i = 0
            while True:
                try:
                    sub = winreg.EnumKey(key, i)
                except OSError:
                    break
                i += 1
                try:
                    with winreg.OpenKey(key, sub) as k:
                        stop, _ = winreg.QueryValueEx(k, "LastUsedTimeStop")
                        start, _ = winreg.QueryValueEx(k, "LastUsedTimeStart")
                except OSError:
                    continue
                if stop == 0 and start:
                    using.append(sub.replace("#", "\\").rsplit("\\", 1)[-1].lower())

    walk(base)
    walk(base + r"\NonPackaged")
    return using


_SOURCE_NAMES = {"weather": "the weather", "games": "Steam", "news": "the news feeds", "discord": "Discord"}


def _and(items: Any) -> str:
    xs = list(items)
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " or " + xs[-1]


class BriefingService:
    def __init__(self, cfg: Config, toolbox: Any, *, serve: bool = True, now: Callable[[], datetime] = datetime.now,
                 idle: Callable[[], float] = idle_seconds, mic_users: Callable[[], list[str]] = apps_using_mic,
                 folder: Path = ISSUES_DIR, opener: Callable[..., str] = open_window,
                 offer_file: Path = OFFER_FILE, stats: Stats | None = None):
        self.cfg, self.b = cfg, cfg.briefing
        self.toolbox = toolbox
        self.folder = folder
        self._now, self._idle, self._mic_users, self._open = now, idle, mic_users, opener
        self.stats = stats or Stats(keep_days=self.b.keep_days)
        self.serve = serve
        self.server: PageServer | None = None
        self.on_read: Callable[[], None] = lambda: None  # the voice loop reads it out
        # The tile's briefing button: on_status(ready, seen) when today's issue appears or is seen.
        self.on_status: Callable[[bool, bool], None] = lambda ready, seen: None
        self._build_lock = threading.Lock()
        self._building = False
        self._last_build_failed = 0.0
        self._hold_checked = 0.0
        self._held = False
        self.sampler: Sampler | None = None
        self.offer_file = offer_file
        self._offered_day: str | None = None

    # -- stats ---------------------------------------------------------------------------------------

    def _read_temps(self) -> tuple[float | None, float | None]:
        """GPU and CPU degrees C now, from the same source as "what's my GPU temp" (None if off)."""
        out: list[float | None] = []
        for kind in ("gpu", "cpu"):
            try:
                out.append(self.toolbox.pc._temp(kind).data.get("temp_c"))
            except ToolError:
                out.append(None)
        return out[0], out[1]

    def start(self) -> None:
        """Start the stats sampler (temperatures, play time, songs) for the recap."""
        tb = self.toolbox
        temps = self._read_temps

        def playtime() -> tuple[dict[str, int], dict[str, str]]:
            steam = tb.steam
            return steam.playtime_minutes(), {str(g.app_id): g.name for g in steam.games()}

        def plays() -> list[dict[str, Any]]:
            sp = tb.spotify
            return sp.recently_played(50) if sp.is_connected() else []

        def game() -> tuple[str, str] | None:
            g = tb.steam.running()
            return (str(g.app_id), g.name) if g else None

        self.sampler = Sampler(self.stats, temps=temps, playtime=playtime, plays=plays, game=game, now=self._now)
        self.sampler.start()
        self.publish_status()

    def stop(self) -> None:
        if self.sampler:
            self.sampler.stop.set()
        if self.server:
            self.server.close()

    # -- issues ----------------------------------------------------------------------------------------

    def _issue_path(self, day: date, kind: str) -> Path:
        return self.folder / f"{day.isoformat()}{'-weekly' if kind == 'weekly' else ''}.json"

    def kind_for(self, day: date) -> str:
        return "weekly" if is_weekly(self.b, day) else "daily"

    def current(self, max_age_s: float = FRESH_S, kind: str | None = None, rebuild: bool = False) -> dict[str, Any]:
        """Today's issue. One that exists is returned at once (a stale one is refreshed in the
        background for next time), so the voice loop never waits on the internet for it; only
        with none yet (or `rebuild`) is it built now, which takes a few seconds at most."""
        now = self._now()
        kind = kind or self.kind_for(now.date())
        issue = read_json(self._issue_path(now.date(), kind), None)
        if not rebuild and isinstance(issue, dict):
            try:
                age = (now - datetime.fromisoformat(issue["made"])).total_seconds()
            except (KeyError, ValueError):
                age = 1e9
            if age >= max_age_s:
                self.prepare(kind)
            return issue
        return self._build(kind)

    def _build(self, kind: str) -> dict[str, Any]:
        with self._build_lock:
            tb = self.toolbox
            try:
                steam = tb.steam
            except Exception as e:  # no Steam on this PC
                log.info("Briefing without Steam: %s", e)
                steam = None
            src = Sources(steam=steam, reminders=tb.reminders, stats=self.stats, log_dir=LOG_DIR,
                          discord=getattr(tb, "discord_link", None), temps=self._read_temps)
            started = time.monotonic()
            issue = build(self.b, src, now=self._now(), kind=kind)
            try:
                path = save_issue(issue, self.folder, self.b.keep_days)
            except OSError as e:  # the page server reading it at that moment, say: still usable
                log.warning("Couldn't save the briefing: %s", e)
                return issue
            try:
                write_html(path)
            except OSError as e:
                log.warning("Couldn't write the briefing page: %s", e)
            log.info("Briefing (%s) built in %.1f s; %s offline", kind, time.monotonic() - started,
                     ", ".join(issue["errors"]) or "nothing")
            self.publish_status()
            return issue

    def prepare(self, kind: str | None = None) -> None:
        """Build today's issue in the background (the offer waits for it)."""
        if self._building or time.monotonic() - self._last_build_failed < 600:
            return
        self._building = True

        def work() -> None:
            try:
                self._build(kind or self.kind_for(self._now().date()))
            except Exception:
                log.exception("Briefing build failed")
                self._last_build_failed = time.monotonic()
            finally:
                self._building = False

        threading.Thread(target=work, name="briefing-build", daemon=True).start()

    # -- when to offer ---------------------------------------------------------------------------------

    def offered_today(self) -> bool:
        if self._offered_day is None:  # read once; after that this process keeps it
            self._offered_day = str(read_json(self.offer_file, {}).get("offered") or "")
        return self._offered_day == self._now().date().isoformat()

    def mark_offered(self, answer: str = "") -> None:
        self._offered_day = self._now().date().isoformat()
        rec = read_json(self.offer_file, {})
        rec = rec if isinstance(rec, dict) else {}
        write_json(self.offer_file, {**rec, "offered": self._offered_day, "answer": answer})

    # -- the tile's button: is there one today, and has it been seen ---------------------------------

    def status(self) -> tuple[bool, bool]:
        today = self._now().date()
        ready = any(self._issue_path(today, k).exists() for k in ("daily", "weekly"))
        rec = read_json(self.offer_file, {})
        seen = isinstance(rec, dict) and rec.get("seen") == today.isoformat()
        return ready, seen

    def mark_seen(self) -> None:
        rec = read_json(self.offer_file, {})
        rec = rec if isinstance(rec, dict) else {}
        today = self._now().date().isoformat()
        if rec.get("seen") != today:
            write_json(self.offer_file, {**rec, "seen": today})
        self.publish_status()

    def publish_status(self) -> None:
        try:
            self.on_status(*self.status())
        except Exception as e:  # the tile is extra
            log.debug("Briefing status: %s", e)

    def held(self) -> bool:
        """In a game or a call? Checked at most every 20 s (it reads the registry)."""
        mono = time.monotonic()
        if mono - self._hold_checked < 20:
            return self._held
        self._hold_checked = mono
        held = False
        if self.b.hold_in_game:
            try:
                held = self.toolbox.steam.running() is not None
            except Exception:
                pass
        if not held and self.b.hold_in_call:
            try:
                users = self._mic_users()
                held = any(app in u for u in users for app in (a.lower() for a in self.b.call_apps))
            except Exception as e:
                log.debug("Mic users: %s", e)
        self._held = held
        return held

    def should_offer(self) -> bool:
        """Cheap; called about once a second by the voice loop while it's idle."""
        day = self._now().date()
        if day != getattr(self, "_status_day", day):  # new day: yesterday's tile dot goes out
            self.publish_status()
        self._status_day = day
        if not (self.b.enabled and self.b.offer):
            return False
        now = self._now()
        if now.hour < self.b.offer_from_hour or self.offered_today():
            return False
        if self._idle() > ACTIVE_S or self.held():
            return False
        path = self._issue_path(now.date(), self.kind_for(now.date()))
        if not path.exists():
            self.prepare()
            return False
        return True

    # -- the page ----------------------------------------------------------------------------------------

    def page_url(self, issue: dict[str, Any]) -> str:
        name = self._issue_path(date.fromisoformat(issue["date"]), issue["kind"]).stem
        if self.serve:
            if self.server is None:
                self.server = PageServer(self.folder, on_read=lambda: self.on_read()).start()
            return self.server.url(name)
        return (self.folder / f"{name}.html").resolve().as_uri()

    def open_page(self, issue: dict[str, Any] | None = None, wait: bool = False) -> str:
        issue = issue or self.current()
        if issue.get("date") == self._now().date().isoformat():
            self.mark_seen()
        if wait:  # the command line: place the window before the process ends
            return self._open(self.page_url(issue), self.b.screen, wait=True)
        return self._open(self.page_url(issue), self.b.screen)

    # -- the tool ----------------------------------------------------------------------------------------

    # -- one part only ("any news on Helldivers?", "anything on sale?") ------------------------------

    def answer(self, topic: str, game: str = "") -> Result:
        """A short answer about one part of the briefing, from today's issue (or the live source)."""
        from .build import _clean_title, profane, speakable

        issue = self.current()
        games = issue.get("games") or {}
        if topic == "sales":
            wl = games.get("wishlist")
            if wl is None:
                return Result.done("I can't see your Steam wishlist. Its game details need to be public.", news=True)
            sales = wl.get("sales") or []
            if not sales:
                return Result.done("Nothing on your wishlist is on sale.", news=True)
            first = ", ".join(f"{speakable(x['name'])} at {x['pct']} percent off" for x in sales[:2])
            more = f", and {len(sales) - 2} more" if len(sales) > 2 else ""
            return Result.done(f"On sale from your wishlist: {first}{more}.", news=True)
        if topic == "headlines":
            stories = [x for x in ((issue.get("news") or {}).get("stories") or []) if not profane(x["title"])]
            if not stories:
                return Result.done("No fresh headlines.", news=True)
            return Result.done("Top headlines: " + "; ".join(_clean_title(x["title"], 70) for x in stories[:3]) + ".",
                               news=True)
        # game_news
        items = games.get("news") or []
        if game:
            name = self._match_game(game, [n["game"] for n in items])
            items = [n for n in items if n["game"] == name] if name else []
            if not items:
                items = self._live_game_news(game)
                if items is None:
                    return Result.done(f"I couldn't find {game} in your Steam library.", news=True)
        if not items:
            return Result.done(f"No new posts for {speakable(game)} lately." if game else "No news for your games lately.",
                               news=True)
        n = items[0]
        title = "" if profane(n["title"]) else ": " + _clean_title(n["title"], 80)
        kind = "patch notes" if n.get("patch") else "news"
        others = sorted({speakable(x["game"]) for x in items} - {speakable(n["game"])})
        more = f" Also news for {' and '.join(others[:2])}." if not game and others else ""
        return Result.done(f"{speakable(n['game'])} has {kind}{title}.{more}", news=True)

    @staticmethod
    def _match_game(query: str, names: list[str]) -> str | None:
        from ..fuzzy import best_match

        hit = best_match(query, sorted(set(names)), min_score=0.6) if names else None
        return hit[0] if hit else None

    def _live_game_news(self, query: str) -> list[dict[str, Any]] | None:
        """News for an installed game that isn't in today's issue (not played lately). None: not installed."""
        import httpx

        from . import steamfeed

        try:
            steam = self.toolbox.steam
            g = steam.find(query)
        except ToolError:
            return None
        except Exception as e:
            log.info("No Steam for game news: %s", e)
            return None
        with httpx.Client(timeout=8.0, follow_redirects=True) as client:
            try:
                news = steamfeed.game_news(int(g.app_id), client, self._now().timestamp() - 14 * 86400)
            except (httpx.HTTPError, ValueError) as e:
                raise ToolError("I can't reach Steam's news right now.") from e
        return [{**n, "game": g.name} for n in news]

    def __call__(self, action: str, game: str = "") -> Result:
        if not self.b.enabled:
            raise ToolError("Briefings are turned off in the settings.")
        if action in ("game_news", "sales", "headlines"):
            return self.answer(action, game)
        if action not in ("read", "open", "both", "weekly", "refresh"):
            raise ToolError(f"Unknown briefing action {action!r}.")
        kind = "weekly" if action == "weekly" else None
        issue = self.current(kind=kind, rebuild=action == "refresh")
        if action == "refresh":  # rebuilt from fresh data: update the page, don't read it all out
            self.open_page(issue)
            missed = [x for x in issue.get("errors") or [] if x in _SOURCE_NAMES]
            note = f", but I couldn't reach {_and(_SOURCE_NAMES[x] for x in missed)}" if missed else ""
            return Result.done(f"Done, it's updated{note}.", news=True)
        if action in ("open",):
            self.open_page(issue)
            return Result.done("It's on your screen.", news=False)
        text = issue["spoken"]
        if action in ("both", "weekly", "refresh"):
            self.open_page(issue)
            text += " " + ON_SCREEN
        if issue["date"] == self._now().date().isoformat():
            self.mark_offered("asked")  # asked for it, so no need to offer it today
            self.mark_seen()
        return Result.done(text, news=True, always_speak=True)
