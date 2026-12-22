"""Music and video playing in a browser (YouTube and the like), through Windows media controls.

Windows lists every app that shows "now playing" controls. Browsers are among them, so the title,
channel, position and play/pause/skip of a YouTube tab come from there, with no account and no
browser add-on. Windows doesn't say which site it is, so the card is labelled by `label`.
Volume is the browser's own volume in the Windows mixer (the audio session of its process).
"""

from __future__ import annotations

import asyncio
import logging
import re
import sys
import time
from collections.abc import Callable
from typing import Any

from .. import comthread
from ..comthread import ComThread
from .base import ToolError

log = logging.getLogger(__name__)

BROWSERS = ("chrome", "msedge", "edge", "firefox", "brave", "opera", "vivaldi", "arc", "zen", "thorium")
PLAYING, PAUSED = 4, 5  # GlobalSystemMediaTransportControlsSessionPlaybackStatus


def is_browser(app_id: str) -> bool:
    return any(b in app_id.lower() for b in BROWSERS)


def pick_session(sessions: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The browser session to show: one that is playing, else the first browser session with a title."""
    mine = [s for s in sessions if is_browser(s["app"]) and s.get("title")]
    for s in mine:
        if s["status"] == PLAYING:
            return s
    return mine[0] if mine else None


APP_NAMES = (("operagx", "OPERA GX"), ("opera", "OPERA"), ("msedge", "EDGE"), ("edge", "EDGE"), ("chrome", "CHROME"),
             ("firefox", "FIREFOX"), ("brave", "BRAVE"), ("vivaldi", "VIVALDI"), ("arc", "ARC"), ("zen", "ZEN"))


def app_name(app_id: str) -> str:
    low = app_id.lower()
    return next((name for key, name in APP_NAMES if key in low), "BROWSER")


_PAGE_SUFFIXES = (" - YouTube Music", " - YouTube")
_BROWSER_SUFFIXES = (" - Opera", " - Google Chrome", " - Microsoft Edge", " - Mozilla Firefox", " - Brave",
                     " - Vivaldi", " - Opera GX", " - Chromium")


def page_title(window_title: str) -> str | None:
    """The video title in a browser window title ("Video - YouTube - Opera"), or None for other pages."""
    t = re.sub(r"^\(\d+\)\s*", "", window_title.strip())  # "(17) " unread-notification count
    for suffix in _BROWSER_SUFFIXES:
        if t.endswith(suffix):
            t = t[: -len(suffix)].strip()
            break
    for suffix in _PAGE_SUFFIXES:
        if t.endswith(suffix):
            return t[: -len(suffix)].strip() or None
    return None


def reconcile(s: dict[str, Any], window_titles: list[str]) -> dict[str, Any]:
    """Browsers sometimes keep the title and channel of another video of the queue in their media
    controls while the timeline is the real video's. When no YouTube window is titled like the media
    controls say, but exactly one is, believe the window: its title, no channel, no stale thumbnail."""
    if s.get("status") != PLAYING:  # a paused or background session is not what the window shows
        return s
    pages = [p for p in (page_title(w) for w in window_titles) if p]
    if not pages or s.get("title") in pages or len(set(pages)) != 1:
        return s
    return {**s, "title": pages[0], "artist": "", "art": None}


def _browser_windows(app_id: str) -> list[str]:
    """Titles of the visible top-level windows of the browser a media session belongs to."""
    import ctypes
    from ctypes import wintypes

    import psutil

    want = {"opera": "opera.exe", "chrome": "chrome.exe", "msedge": "msedge.exe", "edge": "msedge.exe",
            "firefox": "firefox.exe", "brave": "brave.exe", "vivaldi": "vivaldi.exe"}
    exe = next((v for k, v in want.items() if k in app_id.lower()), None)
    if exe is None:
        return []
    user32 = ctypes.windll.user32
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    titles: list[str] = []
    names: dict[int, str] = {}  # pid -> process name, looked up once per process

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n:
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value not in names:
                    try:
                        names[pid.value] = psutil.Process(pid.value).name().lower()
                    except psutil.Error:
                        names[pid.value] = ""
                if names[pid.value] == exe:
                    buf = ctypes.create_unicode_buffer(n + 1)
                    user32.GetWindowTextW(hwnd, buf, n + 1)
                    titles.append(buf.value)
        return True

    user32.EnumWindows(each, 0)
    return titles


def card(s: dict[str, Any], label: str) -> dict[str, Any]:
    """The now-playing message for the tile."""
    return {
        "title": s["title"], "artist": s.get("artist", ""), "album": "", "art_url": s.get("art"),
        "progress_ms": int(s.get("position_ms", 0)), "duration_ms": int(s.get("duration_ms", 0)),
        "is_playing": s["status"] == PLAYING, "volume_pct": s.get("volume_pct"),
        "source": "browser", "source_label": label.upper(), "source_app": app_name(s["app"]),
    }


ART_MAX_BYTES = 200_000


async def _thumbnail(info: Any) -> str | None:
    """The tab's thumbnail (YouTube gives the video's) as a data: URL, or None."""
    import base64

    from winrt.windows.storage.streams import Buffer, DataReader

    if info.thumbnail is None:
        return None
    stream = await info.thumbnail.open_read_async()
    size = int(stream.size)
    if not 0 < size <= ART_MAX_BYTES:
        return None
    kind = stream.content_type or "image/jpeg"
    if kind not in ("image/jpeg", "image/png", "image/webp"):
        return None
    buf = Buffer(size)
    await stream.read_async(buf, size, 0)
    data = bytearray(size)
    DataReader.from_buffer(buf).read_bytes(data)
    return f"data:{kind};base64," + base64.b64encode(bytes(data)).decode()


_art_cache: dict[str, str | None] = {}


async def _sessions() -> tuple[Any, list[dict[str, Any]]]:
    from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as Manager

    mgr = await Manager.request_async()
    out = []
    for s in mgr.get_sessions():
        app = s.source_app_user_model_id or ""
        if not is_browser(app):
            continue
        info = await s.try_get_media_properties_async()
        if info is None:
            continue
        pb, tl = s.get_playback_info(), s.get_timeline_properties()
        key = f"{app}|{info.title}|{info.artist}"
        if key not in _art_cache:
            if len(_art_cache) > 20:
                _art_cache.clear()
            try:
                _art_cache[key] = await _thumbnail(info)
            except Exception as e:
                log.debug("Browser thumbnail: %s", e)
                _art_cache[key] = None
        row = {"art": _art_cache[key],
            "app": app, "title": info.title, "artist": info.artist or info.album_artist,
            "status": int(pb.playback_status), "session": s,
            "position_ms": tl.position.total_seconds() * 1000,
            "duration_ms": max(0.0, (tl.end_time - tl.start_time).total_seconds() * 1000),
        }
        try:
            row = reconcile(row, _browser_windows(app))
        except Exception as e:
            log.debug("Browser window titles: %s", e)
        out.append(row)
    return mgr, out


def _run(coro):
    return asyncio.run(coro)


def browser_volume_sessions():
    """The Windows mixer entries of running browsers, on every active output device (a browser can play
    to a device that isn't the default one, such as a Voicemeeter input). Sessions that are playing
    win; idle ones (left on a device the browser no longer uses) only count when none is playing."""
    import comtypes
    from pycaw.pycaw import AudioUtilities, IAudioSessionControl2, IAudioSessionManager2
    from pycaw.utils import AudioSession

    active, idle = [], []
    devices = AudioUtilities.GetDeviceEnumerator().EnumAudioEndpoints(0, 1)  # eRender, DEVICE_STATE_ACTIVE
    for i in range(devices.GetCount()):
        try:
            mgr = devices.Item(i).Activate(IAudioSessionManager2._iid_, comtypes.CLSCTX_ALL, None)
            sessions = mgr.QueryInterface(IAudioSessionManager2).GetSessionEnumerator()
            count = sessions.GetCount()
        except Exception as e:  # one odd device shouldn't hide the others
            log.debug("Mixer device %s: %s", i, e)
            continue
        for j in range(count):
            try:
                s = AudioSession(sessions.GetSession(j).QueryInterface(IAudioSessionControl2))
                state = s.State  # 0 inactive, 1 active, 2 expired
                if state == 2:
                    continue
                p = s.Process
                if p is not None and is_browser(p.name()):
                    (active if state == 1 else idle).append(s)
            except Exception as e:  # a process that ended, or one we may not look at
                log.debug("Mixer session: %s", e)
    return active or idle


VOLUME_CACHE_S = 5.0  # the mixer is asked at most this often for the card's volume


class BrowserMedia:
    """Everything here that touches Windows (media controls, the mixer) runs on the shared COM
    thread (`jarvis/comthread.py`), so no COM object is ever made or freed on another thread."""

    def __init__(self, label: str = "YouTube", sessions: Callable[[], list[dict[str, Any]]] | None = None,
                 volume_sessions: Callable[[], list[Any]] = browser_volume_sessions,
                 com: ComThread | None = None, clock: Callable[[], float] = time.monotonic):
        self.label = label
        self._live = sessions is None
        self._sessions = sessions or (lambda: _run(_sessions())[1])
        self._volume_sessions = volume_sessions
        self._com = com or comthread.shared()
        self._clock = clock
        self._volume_cache: tuple[float, int | None] | None = None

    def available(self) -> bool:
        return sys.platform == "win32"

    def snapshot(self) -> dict[str, Any] | None:
        """What the browser is playing, or None. Never raises: a missing piece is just no card."""
        if not self.available():
            return None
        try:
            return self._com.run(self._snapshot)
        except Exception as e:
            log.debug("Browser media: %s", e)
            return None

    def _snapshot(self) -> dict[str, Any] | None:
        s = pick_session(self._sessions())
        if s is None:
            return None
        out = card(s, self.label)  # plain values only: the session object stays on this thread
        del s
        out["volume_pct"] = self._volume()
        return out

    def control(self, action: str) -> None:
        if action not in ("play", "pause", "next", "previous"):
            raise ToolError(f"Unknown media action {action!r}.")
        try:
            self._com.run(lambda: self._control(action), collect=True)
        except ToolError:
            raise
        except Exception as e:
            log.warning("Browser media control failed: %s", e)
            raise ToolError("I couldn't control the browser's media.") from e

    def _control(self, action: str) -> None:
        if self._live:  # fetch and use the session in one event loop
            if not _run(_control(action)):
                raise ToolError("Nothing is playing in your browser.")
            return
        s = pick_session(self._sessions())
        if s is None:
            raise ToolError("Nothing is playing in your browser.")
        _run(_await(_op(s["session"], action)))

    def volume(self, fresh: bool = False) -> int | None:
        """The browser's mixer volume in percent. `fresh`: ask the mixer even if the last answer is recent."""
        try:
            return self._com.run(lambda: self._volume(fresh))
        except Exception:
            return None

    def _volume(self, fresh: bool = False) -> int | None:
        now = self._clock()
        if not fresh and self._volume_cache is not None and now - self._volume_cache[0] < VOLUME_CACHE_S:
            return self._volume_cache[1]
        vols = []
        try:
            for s in self._volume_sessions():
                try:
                    vols.append(s.SimpleAudioVolume.GetMasterVolume())
                except Exception as e:  # one session gone shouldn't hide the others
                    log.debug("Browser session volume: %s", e)
        except Exception:
            vols = []
        if self._live:
            comthread.collect_here()  # the mixer objects are garbage now: free them on this thread
        got = round(max(vols) * 100) if vols else None
        self._volume_cache = (now, got)
        return got

    def set_volume(self, percent: int) -> int:
        percent = max(0, min(100, int(percent)))
        try:
            return self._com.run(lambda: self._set_volume(percent))
        except ToolError:
            raise
        except Exception as e:
            raise ToolError("I can't reach the browser's volume.") from e

    def _set_volume(self, percent: int) -> int:
        try:
            sessions = self._volume_sessions()
        except Exception as e:
            raise ToolError("I can't reach the browser's volume.") from e
        if not sessions:
            raise ToolError("The browser isn't making sound, so I can't set its volume yet.")
        failed = 0
        for s in sessions:
            try:
                s.SimpleAudioVolume.SetMasterVolume(percent / 100, None)
            except Exception as e:
                failed += 1
                log.debug("Browser session volume: %s", e)
        if failed == len(sessions):
            raise ToolError("I can't reach the browser's volume.")
        if self._live:
            del sessions, s
            comthread.collect_here()
        self._volume_cache = (self._clock(), percent)
        return percent


def _op(session, action: str):
    return {"play": session.try_play_async, "pause": session.try_pause_async,
            "next": session.try_skip_next_async, "previous": session.try_skip_previous_async}[action]()


async def _await(op):
    return await op


async def _control(action: str) -> bool:
    _, sessions = await _sessions()
    s = pick_session(sessions)
    if s is None:
        return False
    await _op(s["session"], action)
    return True
