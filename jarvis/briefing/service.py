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
        self._build_lock = threading.Lock()
        self._building = False
        self._last_build_failed = 0.0
        self._hold_checked = 0.0
        self._held = False
        self.sampler: Sampler | None = None
        self.offer_file = offer_file
        self._offered_day: str | None = None

    # -- stats ---------------------------------------------------------------------------------------

    def start(self) -> None:
        """Start the stats sampler (temperatures, play time, songs) for the recap."""
        tb = self.toolbox

        def temps() -> tuple[float | None, float | None]:
            out: list[float | None] = []
            for kind in ("gpu", "cpu"):
                try:
                    out.append(tb.pc._temp(kind).data.get("temp_c"))
                except ToolError:
                    out.append(None)
            return out[0], out[1]

        def playtime() -> tuple[dict[str, int], dict[str, str]]:
            steam = tb.steam
            return steam.playtime_minutes(), {str(g.app_id): g.name for g in steam.games()}

        def plays() -> list[dict[str, Any]]:
            sp = tb.spotify
            return sp.recently_played(50) if sp.is_connected() else []

        self.sampler = Sampler(self.stats, temps=temps, playtime=playtime, plays=plays, now=self._now)
        self.sampler.start()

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
                          discord=getattr(tb, "discord_link", None))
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
        write_json(self.offer_file, {"offered": self._offered_day, "answer": answer})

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
        if wait:  # the command line: place the window before the process ends
            return self._open(self.page_url(issue), self.b.screen, wait=True)
        return self._open(self.page_url(issue), self.b.screen)

    # -- the tool ----------------------------------------------------------------------------------------

    def __call__(self, action: str) -> Result:
        if not self.b.enabled:
            raise ToolError("Briefings are turned off in the settings.")
        if action not in ("read", "open", "both", "weekly", "refresh"):
            raise ToolError(f"Unknown briefing action {action!r}.")
        kind = "weekly" if action == "weekly" else None
        issue = self.current(kind=kind, rebuild=action == "refresh")
        if action in ("open",):
            self.open_page(issue)
            return Result.done("It's on your screen.", news=False)
        text = issue["spoken"]
        if action in ("both", "weekly", "refresh"):
            self.open_page(issue)
            text += " " + ON_SCREEN
        if issue["date"] == self._now().date().isoformat():
            self.mark_offered("asked")  # asked for it, so no need to offer it today
        return Result.done(text, news=True, always_speak=True)
