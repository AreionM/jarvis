"""The briefing page: one self-contained HTML file per issue (page.html with the issue's JSON
inside), shown in its own window on the second screen.

While Jarvis runs, the page is served from 127.0.0.1 on a random port behind a random token, so
its buttons can ask Jarvis to read the briefing out and open stories in your normal browser.
Without Jarvis (`jarvis briefing open`), the same page opens straight from the file.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import webbrowser
from collections.abc import Callable, Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .store import BRIEFING_DIR, read_json

log = logging.getLogger(__name__)

TEMPLATE = Path(__file__).with_name("page.html")
WINDOW_PROFILE = BRIEFING_DIR / "window"
_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}(?:-weekly)?$")


def issue_names(folder: Path) -> list[str]:
    """Saved issues, oldest first ("2026-12-21", "2026-12-21-weekly", ...)."""
    return sorted(p.stem for p in folder.glob("*.json") if _NAME.match(p.stem))


def nav_for(name: str, names: list[str]) -> dict[str, Any]:
    nav: dict[str, Any] = {}
    if name in names:
        i = names.index(name)
        if i > 0:
            nav["prev"] = {"href": names[i - 1] + ".html", "label": _label(names[i - 1])}
        if i + 1 < len(names):
            nav["next"] = {"href": names[i + 1] + ".html", "label": _label(names[i + 1])}
    return nav


def _label(name: str) -> str:
    y, m, d = name[:10].split("-")
    return f"{d}.{m}" + (" WK" if name.endswith("weekly") else "")


def render(issue: dict[str, Any], nav: dict[str, Any] | None = None, server: str = "") -> str:
    data = json.dumps({"issue": issue, "nav": nav or {}, "server": server}, ensure_ascii=False)
    # Inside <script>: "</script>" or "<!--" in a news title must not end the block early.
    data = data.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    data = data.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return TEMPLATE.read_text(encoding="utf-8").replace("__BRIEFING_DATA__", data)


def write_html(issue_path: Path) -> Path:
    """The file version of an issue, beside its JSON, with links to its neighbours."""
    issue = read_json(issue_path, None)
    if not isinstance(issue, dict):
        raise FileNotFoundError(issue_path)
    folder = issue_path.parent
    names = issue_names(folder)
    out = issue_path.with_suffix(".html")
    out.write_text(render(issue, nav_for(issue_path.stem, names)), encoding="utf-8")
    # The neighbour before it gains a "next" link.
    i = names.index(issue_path.stem) if issue_path.stem in names else -1
    if i > 0:
        prev = folder / f"{names[i - 1]}.json"
        prev_issue = read_json(prev, None)
        if isinstance(prev_issue, dict):
            prev.with_suffix(".html").write_text(render(prev_issue, nav_for(names[i - 1], names)), encoding="utf-8")
    return out


def _urls(value: Any) -> set[str]:
    if isinstance(value, dict):
        return set().union(*(_urls(v) for v in value.values())) if value else set()
    if isinstance(value, list):
        return set().union(*(_urls(v) for v in value)) if value else set()
    return {value} if isinstance(value, str) and value.startswith("https://") else set()


class _QuietServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address) -> None:
        """A window closing mid-request (WinError 10053/10054) is normal; anything else is logged."""
        err = sys.exc_info()[1]
        if isinstance(err, ConnectionError):
            return
        log.warning("Briefing page server: %r", err)


class PageServer:
    """127.0.0.1 only, random port, every path behind a random token. Serves the saved issues
    and takes three requests from the page: read (say the briefing), open (a story's https link
    that is in an issue, in your default browser) and close."""

    def __init__(self, folder: Path, on_read: Callable[[], None], on_open: Callable[[str], Any] = webbrowser.open):
        self.folder, self.on_read, self.on_open = folder, on_read, on_open
        self.token = secrets.token_urlsafe(18)
        self._httpd: ThreadingHTTPServer | None = None

    @property
    def port(self) -> int:
        return self._httpd.server_address[1] if self._httpd else 0

    def url(self, name: str = "") -> str:
        return f"http://127.0.0.1:{self.port}/{self.token}/{name + '.html' if name else ''}"

    def start(self) -> PageServer:
        if self._httpd is not None:
            return self
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                log.debug("briefing page: " + fmt, *args)

            def _route(self) -> tuple[str, dict[str, list[str]]] | None:
                if self.headers.get("Host") != f"127.0.0.1:{outer.port}":  # no DNS rebinding
                    return None
                u = urlparse(self.path)
                prefix = f"/{outer.token}/"
                if not u.path.startswith(prefix):
                    return None
                return u.path[len(prefix):], parse_qs(u.query)

            def _send(self, code: int, body: bytes = b"", kind: str = "text/plain; charset=utf-8") -> None:
                self.send_response(code)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                r = self._route()
                if r is None:
                    return self._send(404)
                path, _ = r
                names = issue_names(outer.folder)
                name = path[:-5] if path.endswith(".html") else (names[-1] if path == "" and names else "")
                if not _NAME.match(name) or name not in names:
                    return self._send(404, b"No briefing yet.")
                issue = read_json(outer.folder / f"{name}.json", None)
                if not isinstance(issue, dict):
                    return self._send(404)
                page = render(issue, nav_for(name, names), server=f"/{outer.token}")
                self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")

            def do_POST(self) -> None:  # noqa: N802
                r = self._route()
                if r is None:
                    return self._send(404)
                path, query = r
                if path == "read":
                    threading.Thread(target=outer.on_read, name="briefing-read", daemon=True).start()
                    return self._send(204)
                if path == "open":
                    url = (query.get("url") or [""])[0]
                    if not url.startswith("https://") or url not in outer.known_urls():
                        return self._send(403)
                    outer.on_open(url)
                    return self._send(204)
                if path == "close":
                    return self._send(204)
                return self._send(404)

        self._httpd = _QuietServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        threading.Thread(target=self._httpd.serve_forever, name="briefing-page", daemon=True).start()
        return self

    def known_urls(self) -> set[str]:
        urls: set[str] = set()
        for name in issue_names(self.folder)[-10:]:
            urls |= _urls(read_json(self.folder / f"{name}.json", {}))
        return urls

    def close(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None


# -- the window ------------------------------------------------------------------------------------

def monitors() -> list[dict[str, Any]]:
    """Each screen's work area (without the taskbar) in pixels: [{x, y, w, h, primary}]."""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD)]

    found: list[dict[str, Any]] = []
    proc = ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT),
                              wintypes.LPARAM)

    def each(hmon, hdc, rect, data) -> int:
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            r = info.rcWork
            found.append({"x": r.left, "y": r.top, "w": r.right - r.left, "h": r.bottom - r.top,
                          "primary": bool(info.dwFlags & 1)})
        return 1

    user32 = ctypes.windll.user32
    user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]
    user32.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), proc, wintypes.LPARAM]
    try:
        user32.EnumDisplayMonitors(None, None, proc(each), 0)
    except Exception as e:
        log.debug("Couldn't list screens: %s", e)
    return found


def pick_screen(screens: list[dict[str, Any]], which: str) -> dict[str, Any] | None:
    if not screens:
        return None
    primary = next((s for s in screens if s["primary"]), screens[0])
    if which == "second":
        others = [s for s in screens if s is not primary]
        if others:  # a portrait screen reads the page best; else the biggest
            return max(others, key=lambda s: (s["h"] > s["w"], s["w"] * s["h"]))
    return primary


# Browsers that can show a page as a plain app window (Chromium's --app). Edge comes with Windows
# but can be removed, so the others are tried too. Before any of them, the desktop tile can show
# the page in a WebView2 window of its own (set_window_host).
APP_BROWSERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("edge", ("Microsoft/Edge/Application/msedge.exe",)),
    ("chrome", ("Google/Chrome/Application/chrome.exe",)),
    ("brave", ("BraveSoftware/Brave-Browser/Application/brave.exe",)),
    ("vivaldi", ("Vivaldi/Application/vivaldi.exe",)),
    ("chromium", ("Chromium/Application/chrome.exe",)),
)  # Not Opera/Opera GX: they ignore --app (checked on the PC) and open a full browser window.
_EXE_NAMES = {"edge": "msedge", "chrome": "chrome", "brave": "brave", "vivaldi": "vivaldi"}


def find_browser(env: Mapping[str, str] | None = None, which=shutil.which) -> tuple[str, str] | None:
    """(name, path) of the first installed browser that can open an app window."""
    env = os.environ if env is None else env  # os.environ itself: on Windows its keys ignore case
    bases = [env.get(k) for k in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
    for name, rels in APP_BROWSERS:
        for base in bases:
            if not base:
                continue
            for rel in rels:
                p = Path(base) / rel
                if p.is_file():
                    return name, str(p)
        exe = _EXE_NAMES.get(name)
        found = which(exe) if exe else None
        if found:
            return name, found
    return None


def window_rect(screen: dict[str, Any]) -> tuple[int, int, int, int]:
    """(x, y, w, h): the whole height of the screen; on a landscape screen a portrait-shaped column."""
    w = min(screen["w"], max(720, round(screen["h"] * 0.5625))) if screen["w"] > screen["h"] else screen["w"]
    return screen["x"], screen["y"], w, screen["h"]


def window_command(browser: str, url: str, screen: dict[str, Any] | None, profile: Path = WINDOW_PROFILE) -> list[str]:
    """The browser in app mode: a plain window with no tabs or address bar, using its own small
    profile (so it doesn't touch your browsing), placed on the chosen screen."""
    cmd = [browser, f"--app={url}", f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check",
           "--disable-features=Translate"]
    if screen:
        x, y, w, h = window_rect(screen)
        cmd += [f"--window-position={x},{y}", f"--window-size={w},{h}"]
    return cmd


PAGE_TITLE = "Jarvis briefing"


def _user32():
    """A private handle on user32: argtypes set here don't change other modules' calls."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [proc, wintypes.LPARAM]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_uint]
    return user32, proc


def briefing_windows(title: str = PAGE_TITLE) -> set[int]:
    """Visible top-level windows whose title starts with `title` (Windows only; else empty)."""
    if sys.platform != "win32":
        return set()
    import ctypes

    user32, proc = _user32()
    hits: set[int] = set()

    def each(hwnd, _lparam) -> bool:
        buf = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, buf, 256)
        if user32.IsWindowVisible(hwnd) and buf.value.startswith(title):
            hits.add(int(hwnd))
        return True

    try:
        user32.EnumWindows(proc(each), 0)
    except OSError as e:
        log.debug("Couldn't list windows: %s", e)
    return hits


def place_window(rect: tuple[int, int, int, int], skip: frozenset[int] = frozenset(), wait_s: float = 12.0,
                 title: str = PAGE_TITLE) -> bool:
    """Move the new briefing window to `rect` once it appears (windows in `skip` were already open
    before it). Browsers that ignore --window-position, or remember their last spot, end up in the
    right place anyway. Windows only."""
    if sys.platform != "win32":
        return False
    import time

    user32, _ = _user32()
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        new = briefing_windows(title) - skip
        if new:
            x, y, w, h = rect
            for hwnd in new:
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE: a maximized window ignores the move
                user32.SetWindowPos(hwnd, None, x, y, w, h, 0x0004 | 0x0010)  # NOZORDER | NOACTIVATE
            return True
        time.sleep(0.25)
    log.info("The briefing window didn't show up to be placed")
    return False


# Set while the desktop tile is connected: (url, screen) -> True if the tile showed the page.
_window_host: Callable[[str, str], bool] | None = None


def set_window_host(host: Callable[[str, str], bool] | None) -> None:
    global _window_host
    _window_host = host


def open_window(url: str, which: str = "second", popen=subprocess.Popen,
                browser: tuple[str, str] | None | bool = True, placer=place_window, wait: bool = False) -> str:
    """Show the page. Returns how: the app-window browser's name ("edge", "chrome", ...) or
    "browser" (a tab in your normal browser), or "tile" (a window of the desktop tile). With wait,
    returns only once the window is placed."""
    if _window_host is not None and url.startswith("http://127.0.0.1"):
        try:
            if _window_host(url, which):
                return "tile"
        except Exception as e:  # the tile went away: use a browser
            log.info("The tile couldn't show the briefing: %s", e)
    found = find_browser() if browser is True else browser or None
    if found:
        name, path = found
        try:
            screen = pick_screen(monitors(), which)
            before = frozenset(briefing_windows()) if screen else frozenset()
            popen(window_command(path, url, screen), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if screen and wait:  # the command line exits right after, so place it before returning
                placer(window_rect(screen), before)
            elif screen:
                threading.Thread(target=placer, args=(window_rect(screen), before), name="briefing-place",
                                 daemon=True).start()
            return name
        except OSError as e:
            log.warning("Couldn't open the briefing window: %s", e)
    webbrowser.open(url)
    return "browser"
