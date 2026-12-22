"""The link between Jarvis and the desktop tile (see docs/tile-design.md).

Newline-delimited JSON over TCP on 127.0.0.1, on a random port. Jarvis owns
everything; the tile only shows what it is told and sends a few requests.

- Jarvis starts the tile and writes one line on the tile's stdin:
  {"port": <int>, "token": "<random>"}. The token is never written to a file.
- The tile's first line must be {"type": "hello", "token": "..."}; anything
  else, or a wrong token, closes the connection.
- After hello the tile gets {"type": "welcome", ...} and then every buffered
  event (the last RING_SIZE), so a tile that starts late or reconnects is
  up to date at once.
- Events (Jarvis -> tile): {"type": "event", "seq": n, "ts": "...",
  "kind": "state" | "command" | "reply" | "now_playing" | "steam" | "level"
  | "notice" | "settings", ...}.
- Requests (tile -> Jarvis): {"type": "request", "id": n, "name": "...",
  "args": {...}}, answered with {"type": "response", "id": n, "ok": bool,
  "result" or "error"}. Only names registered with `handle()` are accepted.

Nothing here knows about the voice loop: `jarvis/tile.py` wires it up.
"""

from __future__ import annotations

import collections
import hmac
import json
import logging
import queue
import secrets
import socket
import threading
from collections.abc import Callable
from typing import Any

from . import commandlog

log = logging.getLogger(__name__)

RING_SIZE = 200
MAX_LINE = 64 * 1024  # bytes; a longer line closes the connection
MAX_CLIENTS = 4  # the tile, its console, and slack for a reconnect race
HELLO_TIMEOUT_S = 5.0
# Events that only matter while they are fresh are not kept for late joiners. `tile` events are
# commands to the window (hide, layout, step): replayed after a reconnect they would act again.
EPHEMERAL = {"level", "readout", "now_playing", "tile", "briefing"}
# Of those, the latest one of each kind is still sent to a tile that joins.
LATEST = {"readout", "now_playing", "briefing"}
SEND_QUEUE = 500  # messages waiting for a slow tile before it is dropped

Handler = Callable[[dict[str, Any]], Any]


class RequestError(Exception):
    """Raised by a handler to answer with ok=false and a plain-words message."""


class _Client:
    """One connected tile. Sends go through a queue and a writer thread, so a stalled
    tile can never block the voice loop that publishes."""

    def __init__(self, sock: socket.socket):
        self.sock = sock
        self.alive = True
        self.can: set[str] = set()  # what this tile says it can do (hello's "can" list)
        self.queue: queue.Queue[bytes | None] = queue.Queue(maxsize=SEND_QUEUE)
        threading.Thread(target=self._write, name="tilebus-writer", daemon=True).start()

    def send(self, msg: dict[str, Any]) -> bool:
        if not self.alive:
            return False
        data = (json.dumps(msg, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            self.queue.put_nowait(data)
            return True
        except queue.Full:
            log.warning("Tile link: the tile isn't reading; dropping it")
            self.close()
            return False

    def _write(self) -> None:
        while self.alive:
            data = self.queue.get()
            if data is None:
                break
            try:
                self.sock.sendall(data)
            except OSError:
                self.alive = False
                break

    def close(self) -> None:
        self.alive = False
        try:
            self.queue.put_nowait(None)
        except queue.Full:
            pass
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


class TileBus:
    """Serves the tile link. Thread-safe: publish() may be called from any thread."""

    def __init__(self, host: str = "127.0.0.1", port: int = 0, token: str | None = None):
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise ValueError("The tile link only listens on this PC")
        self.host = host
        self.token = token or secrets.token_urlsafe(32)
        self._ring: collections.deque[dict[str, Any]] = collections.deque(maxlen=RING_SIZE)
        self._latest: dict[str, dict[str, Any]] = {}
        self._seq = 0
        self._lock = threading.Lock()
        self._clients: list[_Client] = []
        self._handlers: dict[str, Handler] = {}
        # Optional: called with ("out" | "in", message) for a test log. Never sees the token.
        self.on_traffic: Callable[[str, dict[str, Any]], None] | None = None
        self._server = socket.create_server((host, port))
        self._server.settimeout(0.5)
        self.port: int = self._server.getsockname()[1]
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.handle("ping", lambda args: {"pong": True})

    # -- setup ------------------------------------------------------------------

    def handle(self, name: str, fn: Handler) -> None:
        """Register a request the tile may send. Anything not registered is refused."""
        self._handlers[name] = fn

    def launch_line(self) -> str:
        """The line to write on the tile's stdin when starting it."""
        return json.dumps({"port": self.port, "token": self.token}) + "\n"

    def start(self) -> TileBus:
        self._thread = threading.Thread(target=self._accept_loop, name="tilebus", daemon=True)
        self._thread.start()
        return self

    def close(self) -> None:
        self._stop.set()
        try:
            self._server.close()
        except OSError:
            pass
        with self._lock:
            clients, self._clients = self._clients, []
        for c in clients:
            c.close()
        if self._thread:
            self._thread.join(timeout=2)

    def __enter__(self) -> TileBus:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- events -----------------------------------------------------------------

    def publish(self, kind: str, **data: Any) -> dict[str, Any]:
        """Send an event to every connected tile and keep it for late joiners."""
        with self._lock:
            self._seq += 1
            event = {"type": "event", "seq": self._seq, "ts": commandlog.now(), "kind": kind, **data}
            self._trace("out", event)
            if kind not in EPHEMERAL:
                self._ring.append(event)
            elif kind in LATEST:
                self._latest[kind] = event
            clients = list(self._clients)
        for c in clients:
            if not c.send(event):
                self._drop(c)
        return event

    @property
    def connected(self) -> int:
        with self._lock:
            return len(self._clients)

    def recent(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._ring)

    # -- connections ------------------------------------------------------------

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                sock, _ = self._server.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            threading.Thread(target=self._serve, args=(sock,), name="tilebus-client", daemon=True).start()

    def _serve(self, sock: socket.socket) -> None:
        client = _Client(sock)
        try:
            sock.settimeout(HELLO_TIMEOUT_S)
            reader = sock.makefile("rb")
            first = reader.readline(MAX_LINE + 1)
            if not self._hello_ok(first):
                log.warning("Tile link: refused a connection without the right token")
                return
            client.can = self._hello_can(first)
            sock.settimeout(None)
            with self._lock:
                if len(self._clients) >= MAX_CLIENTS:
                    log.warning("Tile link: too many connections")
                    return
                self._clients.append(client)
                backlog = sorted([*self._ring, *self._latest.values()], key=lambda e: e["seq"])
                seq = self._seq
            client.send({"type": "welcome", "seq": seq, "version": 1})
            for event in backlog:
                client.send(event)
            while client.alive and not self._stop.is_set():
                line = reader.readline(MAX_LINE + 1)
                if not line:
                    break
                if len(line) > MAX_LINE:
                    log.warning("Tile link: line too long, closing")
                    break
                self._request(client, line)
        except (OSError, ValueError) as e:
            log.info("Tile link connection ended: %s", e)
        finally:
            self._drop(client)

    def _hello_ok(self, line: bytes) -> bool:
        if not line or len(line) > MAX_LINE:
            return False
        try:
            msg = json.loads(line)
        except ValueError:
            return False
        if not isinstance(msg, dict) or msg.get("type") != "hello":
            return False
        token = msg.get("token")
        return isinstance(token, str) and hmac.compare_digest(token.encode(), self.token.encode())

    @staticmethod
    def _hello_can(line: bytes) -> set[str]:
        """Optional features a newer tile announces in its hello: {"can": ["open_page"]}."""
        try:
            can = json.loads(line).get("can")
        except (ValueError, AttributeError):
            return set()
        return {c for c in can if isinstance(c, str) and len(c) < 40} if isinstance(can, list) else set()

    def can(self, feature: str) -> bool:
        """True if a connected tile announced `feature` in its hello."""
        with self._lock:
            return any(feature in c.can for c in self._clients)

    def _request(self, client: _Client, line: bytes) -> None:
        try:
            msg = json.loads(line)
        except ValueError:
            client.send({"type": "response", "id": None, "ok": False, "error": "Not JSON"})
            return
        if not isinstance(msg, dict) or msg.get("type") != "request":
            client.send({"type": "response", "id": None, "ok": False, "error": "Expected a request"})
            return
        self._trace("in", msg)
        rid = msg.get("id")
        name = msg.get("name")
        args = msg.get("args") or {}
        fn = self._handlers.get(name) if isinstance(name, str) else None
        if fn is None or not isinstance(args, dict):
            client.send({"type": "response", "id": rid, "ok": False, "error": f"Unknown request: {name}"})
            return
        try:
            result = fn(args)
        except RequestError as e:
            client.send({"type": "response", "id": rid, "ok": False, "error": str(e)})
            return
        except Exception:
            log.exception("Tile request %s failed", name)
            client.send({"type": "response", "id": rid, "ok": False, "error": "Something went wrong"})
            return
        self._trace("out", {"type": "response", "id": rid, "name": name, "ok": True})
        client.send({"type": "response", "id": rid, "ok": True, "result": result})

    def _trace(self, direction: str, msg: dict[str, Any]) -> None:
        if self.on_traffic is None or msg.get("kind") == "level":
            return
        try:
            self.on_traffic(direction, msg)
        except Exception:
            log.debug("Tile traffic log failed", exc_info=True)

    def _drop(self, client: _Client) -> None:
        with self._lock:
            if client in self._clients:
                self._clients.remove(client)
        client.close()


def history_page(path: Any, before: str | None = None, limit: int = 50) -> dict[str, Any]:
    """Older log entries for the tile's scrollable log, newest first.

    Returns {"items": [...], "more": bool}. `before` is an ISO timestamp from
    the oldest row the tile already shows. Reads the file from the end in
    blocks, so a long history costs little.
    """
    from pathlib import Path

    limit = max(1, min(int(limit), 200))
    p = Path(path)
    if not p.exists():
        return {"items": [], "more": False}
    items: list[dict[str, Any]] = []
    more = False
    for line in _lines_backwards(p):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or "ts" not in entry:
            continue
        if before is not None and str(entry["ts"]) >= before:
            continue
        if len(items) == limit:
            more = True
            break
        items.append(_history_row(entry))
    return {"items": items, "more": more}


HISTORY_FIELDS = ("ts", "text", "route", "tool", "ok", "result", "reply", "outcome", "spoken", "followup")


def _history_row(entry: dict[str, Any]) -> dict[str, Any]:
    """Only what the log rows show: no usage, scores or timings detail."""
    row = {k: entry[k] for k in HISTORY_FIELDS if k in entry}
    total = (entry.get("timings") or {}).get("after_speech") if isinstance(entry.get("timings"), dict) else None
    if total is not None:
        row["seconds"] = total
    return row


def _lines_backwards(path: Any, block: int = 64 * 1024):
    with open(path, "rb") as f:
        f.seek(0, 2)
        pos = f.tell()
        rest = b""
        while pos > 0:
            step = min(block, pos)
            pos -= step
            f.seek(pos)
            chunk = f.read(step) + rest
            lines = chunk.split(b"\n")
            rest = lines[0]
            for line in reversed(lines[1:]):
                if line.strip():
                    yield line.rstrip(b"\r").decode("utf-8", errors="replace")
        if rest.strip():
            yield rest.rstrip(b"\r").decode("utf-8", errors="replace")
