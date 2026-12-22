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
from collections.abc import Callable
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

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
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


def find_edge() -> str | None:
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if base:
            p = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if p.is_file():
                return str(p)
    return shutil.which("msedge")


def window_command(edge: str, url: str, screen: dict[str, Any] | None, profile: Path = WINDOW_PROFILE) -> list[str]:
    """Edge in app mode: a plain window with no tabs or address bar, using its own small profile
    (so it doesn't touch your browsing), placed on the chosen screen."""
    cmd = [edge, f"--app={url}", f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check",
           "--disable-features=Translate"]
    if screen:
        w = min(screen["w"], max(720, round(screen["h"] * 0.5625))) if screen["w"] > screen["h"] else screen["w"]
        cmd += [f"--window-position={screen['x']},{screen['y']}", f"--window-size={w},{screen['h']}"]
    return cmd


def open_window(url: str, which: str = "second", popen=subprocess.Popen) -> str:
    """Show the page. Returns how: "edge" or "browser"."""
    edge = find_edge()
    if edge:
        try:
            screen = pick_screen(monitors(), which)
            popen(window_command(edge, url, screen), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return "edge"
        except OSError as e:
            log.warning("Couldn't open the briefing window: %s", e)
    webbrowser.open(url)
    return "browser"
