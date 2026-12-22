"""Discord's local RPC over IPC: the same pipe the Discord desktop app opens for games.

Frames are `<opcode:u32 little endian><length:u32><JSON>` (docs.discord.com/developers/topics/rpc).
This file is only the wire: a transport (a Windows named pipe, or a socket in tests), the handshake,
requests matched to answers by nonce, and events handed to a callback. What to do with them lives
in `discordlink.py`.

Not yet proven against a real Discord client: written from the documentation and tested against a
fake one.
"""

from __future__ import annotations

import json
import logging
import socket
import struct
import sys
import threading
import time
import uuid
from collections.abc import Callable
from typing import Any, Protocol

log = logging.getLogger(__name__)

HANDSHAKE, FRAME, CLOSE, PING, PONG = range(5)
MAX_FRAME = 1 << 20  # Discord's own limit is far lower; anything bigger is a broken stream
PIPE_COUNT = 10  # discord-ipc-0 .. discord-ipc-9 (a second Discord, such as Canary, takes the next one)


class RpcError(Exception):
    """Discord answered a command with an error, or the connection is gone."""

    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


class Transport(Protocol):
    def read(self, n: int) -> bytes: ...
    def write(self, data: bytes) -> None: ...
    def close(self) -> None: ...


class PipeTransport:
    """A Windows named pipe opened like a file."""

    def __init__(self, path: str):
        self._f = open(path, "r+b", buffering=0)  # noqa: SIM115 (closed in close())
        self._lock = threading.Lock()
        self._closed = False

    def read(self, n: int) -> bytes:
        """Waits by polling PeekNamedPipe: a blocking read on this synchronous handle would hold up
        every write (Windows runs one call at a time per handle), so a request could never be sent."""
        if sys.platform != "win32":
            return self._f.read(n)
        import ctypes
        import msvcrt
        from ctypes import wintypes

        handle = msvcrt.get_osfhandle(self._f.fileno())
        avail = wintypes.DWORD()
        while not self._closed:
            if not ctypes.windll.kernel32.PeekNamedPipe(handle, None, 0, None, ctypes.byref(avail), None):
                return b""  # the other end is gone
            if avail.value:
                return self._f.read(min(n, avail.value))
            time.sleep(0.02)
        return b""

    def write(self, data: bytes) -> None:
        with self._lock:
            self._f.write(data)

    def close(self) -> None:
        self._closed = True
        try:
            self._f.close()
        except OSError:
            pass


class SocketTransport:
    """For tests (and Linux or macOS): a connected socket."""

    def __init__(self, sock: socket.socket):
        self._s = sock
        self._lock = threading.Lock()

    def read(self, n: int) -> bytes:
        try:
            return self._s.recv(n)
        except OSError:
            return b""

    def write(self, data: bytes) -> None:
        with self._lock:
            self._s.sendall(data)

    def close(self) -> None:
        try:
            self._s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._s.close()


def open_pipe(count: int = PIPE_COUNT) -> Transport:
    """Open the first Discord pipe that exists. Raises RpcError when Discord isn't running."""
    for i in range(count):
        try:
            return PipeTransport(rf"\\?\pipe\discord-ipc-{i}")
        except OSError:
            continue
    raise RpcError("Discord isn't running.")


def encode(op: int, payload: dict[str, Any]) -> bytes:
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return struct.pack("<II", op, len(body)) + body


def _read_exact(t: Transport, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = t.read(n - len(buf))
        if not chunk:
            raise RpcError("Discord closed the connection.")
        buf += chunk
    return buf


def read_frame(t: Transport) -> tuple[int, dict[str, Any]]:
    op, length = struct.unpack("<II", _read_exact(t, 8))
    if length > MAX_FRAME:
        raise RpcError("Discord sent a frame that is too large.")
    raw = _read_exact(t, length) if length else b"{}"
    try:
        data = json.loads(raw)
    except ValueError as e:
        raise RpcError("Discord sent something that isn't JSON.") from e
    return op, data if isinstance(data, dict) else {}


class RpcClient:
    """One connection. `connect` does the handshake; `request` waits for the answer."""

    def __init__(self, transport: Transport, on_event: Callable[[str, dict[str, Any]], None] | None = None,
                 on_close: Callable[[str], None] | None = None):
        self.t = transport
        self.on_event = on_event or (lambda evt, data: None)
        self.on_close = on_close or (lambda why: None)
        self._pending: dict[str, tuple[threading.Event, list[dict[str, Any]]]] = {}
        self._lock = threading.Lock()
        self._reader: threading.Thread | None = None
        self.closed = threading.Event()
        self.ready: dict[str, Any] = {}
        self._ready: tuple[threading.Event, list[dict[str, Any]]] | None = None

    def connect(self, client_id: str, timeout: float = 5.0) -> dict[str, Any]:
        """Handshake; returns the READY data (it names the signed-in Discord user)."""
        try:
            self.t.write(encode(HANDSHAKE, {"v": 1, "client_id": client_id}))
        except (OSError, ValueError) as e:
            self.close()
            raise RpcError("Discord closed the connection.") from e
        ready = threading.Event()
        box: list[dict[str, Any]] = []
        self._ready = (ready, box)
        self._reader = threading.Thread(target=self._read_loop, name="discord-rpc", daemon=True)
        self._reader.start()
        if not ready.wait(timeout):
            self.close()
            raise RpcError("Discord didn't answer the handshake.")
        if not box:
            self.close()
            raise RpcError("Discord refused the handshake.")
        self.ready = box[0]
        return self.ready

    def request(self, cmd: str, args: dict[str, Any] | None = None, evt: str | None = None,
                timeout: float = 10.0) -> dict[str, Any]:
        """Send a command, return its `data`. Raises RpcError on an ERROR answer, a timeout or a closed link."""
        if self.closed.is_set():
            raise RpcError("Discord isn't connected.")
        nonce = uuid.uuid4().hex
        done = threading.Event()
        box: list[dict[str, Any]] = []
        with self._lock:
            self._pending[nonce] = (done, box)
        msg: dict[str, Any] = {"cmd": cmd, "nonce": nonce, "args": args or {}}
        if evt:
            msg["evt"] = evt
        try:
            try:
                self.t.write(encode(FRAME, msg))
            except (OSError, ValueError) as e:
                self._shutdown("Discord closed the connection.")
                raise RpcError("Discord disconnected.") from e
            if not done.wait(timeout):
                raise RpcError(f"Discord didn't answer {cmd}.")
        finally:
            with self._lock:
                self._pending.pop(nonce, None)
        if not box:
            raise RpcError("Discord disconnected.")
        reply = box[0]
        if reply.get("evt") == "ERROR":
            d = reply.get("data") or {}
            raise RpcError(str(d.get("message", "Discord refused that.")), d.get("code"))
        return reply.get("data") or {}

    def subscribe(self, evt: str, args: dict[str, Any] | None = None) -> None:
        self.request("SUBSCRIBE", args, evt=evt)

    def close(self) -> None:
        self._shutdown("closed")
        self.t.close()

    # -- reader -------------------------------------------------------------------------------------

    def _read_loop(self) -> None:
        why = "Discord closed the connection."
        try:
            while not self.closed.is_set():
                op, data = read_frame(self.t)
                if op == PING:
                    self.t.write(encode(PONG, data))
                elif op == CLOSE:
                    why = str(data.get("message") or "Discord closed the connection.")
                    break
                elif op == FRAME:
                    self._frame(data)
        except (RpcError, OSError, ValueError) as e:
            why = str(e) or why
        self._shutdown(why)

    def _frame(self, data: dict[str, Any]) -> None:
        if data.get("cmd") == "DISPATCH":
            evt = str(data.get("evt", ""))
            if evt == "READY":
                assert self._ready is not None
                ready, box = self._ready
                box.append(data.get("data") or {})
                ready.set()
                return
            try:
                self.on_event(evt, data.get("data") or {})
            except Exception:
                log.exception("Discord event %s failed", evt)
            return
        nonce = data.get("nonce")
        with self._lock:
            waiting = self._pending.get(nonce) if isinstance(nonce, str) else None
        if waiting:
            waiting[1].append(data)
            waiting[0].set()

    def _shutdown(self, why: str) -> None:
        if self.closed.is_set():
            return
        self.closed.set()
        with self._lock:
            waiters = list(self._pending.values())
        for ev, _box in waiters:  # unblock anyone waiting; they see an empty box
            ev.set()
        if self._ready:
            self._ready[0].set()
        self.on_close(why)
