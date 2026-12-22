"""`jarvis setup`: the first-run setup screen, a page served from 127.0.0.1 and shown in an app
window (Edge or another Chromium browser; else a normal browser tab).

Safety: 127.0.0.1 only, a random port, every path behind a random token, the Host header must be
127.0.0.1:<port> (no DNS rebinding), and changes need a POST with a JSON body and the
X-Jarvis-Setup header, which a page on another site can't send without a preflight this server
never answers. Keys go in, never out: the page only learns whether each key is set.
"""

from __future__ import annotations

import json
import logging
import secrets
import subprocess
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from ..config import DEFAULT_CONFIG_PATH, PROJECT_ROOT
from .setup import Setup, SetupError

log = logging.getLogger(__name__)

PAGE = Path(__file__).with_name("page.html")
WINDOW_PROFILE = PROJECT_ROOT / "state" / "setup-window"
IDLE_EXIT_S = 120.0  # the page pings every 10 s; two quiet minutes means it was closed
MAX_BODY = 8192

# POST /api/<name> -> (Setup method, argument names it takes from the JSON body)
ACTIONS: dict[str, tuple[str, tuple[str, ...]]] = {
    "name": ("set_name", ("name",)),
    "mic": ("set_mic", ("device",)),
    "apps": ("add_apps", ("names",)),
    "voice": ("set_voice", ("engine",)),
    "voice_test": ("test_voice", ()),
    "key": ("set_key", ("name", "value")),
    "spotify_login": ("spotify_login", ()),
    "wake_test": ("wake_test", ()),
    "threshold": ("set_threshold", ("value",)),
    "mixer": ("set_mixer", ("ducking", "mic_mute")),
    "finish": ("finish", ("startup", "start_now")),
    "open_link": ("open_link", ("which",)),
}
# GET /api/<name>
READS = {"state": "state", "jobs": "job_states", "level": "level", "wake": "wake_status", "ping": None}


class SetupServer:
    def __init__(self, setup: Setup):
        self.setup = setup
        self.token = secrets.token_urlsafe(18)
        self.last_seen = time.monotonic()
        self._httpd: ThreadingHTTPServer | None = None

    @property
    def port(self) -> int:
        return self._httpd.server_address[1] if self._httpd else 0

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/{self.token}/"

    def page(self) -> bytes:
        return PAGE.read_text(encoding="utf-8").replace("__SETUP_TOKEN__", self.token).encode("utf-8")

    def handle(self, method: str, path: str, headers: Any, body: bytes) -> tuple[int, bytes, str]:
        """(status, body, content type) for one request. Separate from the HTTP plumbing for tests."""
        if headers.get("Host") != f"127.0.0.1:{self.port}":
            return 404, b"", "text/plain"
        prefix = f"/{self.token}/"
        if not path.startswith(prefix):
            return 404, b"", "text/plain"
        self.last_seen = time.monotonic()
        rest = path[len(prefix):].split("?", 1)[0]
        if method == "GET" and rest == "":
            return 200, self.page(), "text/html; charset=utf-8"
        if not rest.startswith("api/"):
            return 404, b"", "text/plain"
        name = rest[4:]
        try:
            if method == "GET" and name in READS:
                fn = READS[name]
                result = {"ok": True} if fn is None else getattr(self.setup, fn)()
            elif method == "POST" and name in ACTIONS:
                if headers.get("X-Jarvis-Setup") != "1" or "application/json" not in (headers.get("Content-Type") or ""):
                    return 403, b"", "text/plain"
                args = json.loads(body.decode("utf-8") or "{}") if body else {}
                if not isinstance(args, dict):
                    raise SetupError("Bad request.")
                fn, names = ACTIONS[name]
                result = getattr(self.setup, fn)(*(args.get(n) for n in names))
            else:
                return 404, b"", "text/plain"
        except SetupError as e:
            return 400, json.dumps({"ok": False, "error": str(e)}).encode(), "application/json"
        except Exception as e:  # never show a traceback on the page
            log.exception("Setup step %s failed", name)
            return 500, json.dumps({"ok": False, "error": f"That didn't work ({type(e).__name__})."}).encode(), \
                "application/json"
        return 200, json.dumps(result).encode("utf-8"), "application/json"

    def start(self) -> SetupServer:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                log.debug("setup page: " + fmt, *args)

            def _reply(self, code: int, body: bytes, kind: str) -> None:
                self.send_response(code)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                if kind.startswith("text/html"):
                    self.send_header("Content-Security-Policy",
                                     "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                                     "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; "
                                     "form-action 'none'; base-uri 'none'")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                self._reply(*outer.handle("GET", self.path, self.headers, b""))

            def do_POST(self) -> None:  # noqa: N802
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    return self._reply(400, b"", "text/plain")
                if not 0 <= length <= MAX_BODY:
                    return self._reply(413 if length > 0 else 400, b"", "text/plain")
                self._reply(*outer.handle("POST", self.path, self.headers, self.rfile.read(length)))

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        threading.Thread(target=self._httpd.serve_forever, name="setup-page", daemon=True).start()
        return self

    def stop(self) -> None:
        if self._httpd:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None


def open_window(url: str) -> str:
    """An app window (no tabs or address bar) if a Chromium browser is installed, else a tab."""
    from ..briefing.page import find_browser, window_command

    found = find_browser()
    if found:
        name, path = found
        cmd = window_command(path, url, None, profile=WINDOW_PROFILE) + ["--window-size=980,780"]
        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return name
        except OSError as e:
            log.warning("Couldn't open the setup window: %s", e)
    webbrowser.open(url)
    return "browser"


def run(config_path: Path | str = DEFAULT_CONFIG_PATH, window: bool = True, out=print) -> int:
    setup = Setup(config_path)
    server = SetupServer(setup).start()
    out(f"Jarvis setup is open: {server.url}")
    if window:
        open_window(server.url)
    try:
        while not setup.finished.is_set():
            if time.monotonic() - server.last_seen > IDLE_EXIT_S:
                out("The setup page was closed. Run `jarvis setup` (or Start > Jarvis setup) to come back.")
                break
            setup.finished.wait(1.0)
        else:
            time.sleep(3)  # let the page show its last screen
    except KeyboardInterrupt:
        pass
    finally:
        if setup.mic:
            setup.mic.stop()
        server.stop()
    return 0
