"""A tiny Chrome DevTools Protocol client (stdlib only): enough to drive the tile's WebView2 page."""
from __future__ import annotations

import base64
import json
import os
import socket
import struct
import urllib.request


class CDP:
    def __init__(self, ws_url: str):
        host_port, path = ws_url[len("ws://"):].split("/", 1)
        host, port = host_port.split(":")
        self.s = socket.create_connection((host, int(port)), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall((f"GET /{path} HTTP/1.1\r\nHost: {host_port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            head += self.s.recv(1)
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise RuntimeError(f"CDP handshake failed: {head[:80]!r}")
        self.n = 0
        self.events: list[dict] = []

    def _recv_exact(self, n: int) -> bytes:
        b = b""
        while len(b) < n:
            c = self.s.recv(n - len(b))
            if not c:
                raise ConnectionError("CDP closed")
            b += c
        return b

    def _frame(self) -> str:
        data = b""
        while True:
            b1, b2 = self._recv_exact(2)
            ln = b2 & 0x7F
            if ln == 126:
                ln = struct.unpack(">H", self._recv_exact(2))[0]
            elif ln == 127:
                ln = struct.unpack(">Q", self._recv_exact(8))[0]
            payload = self._recv_exact(ln)
            op = b1 & 0x0F
            if op == 9:  # ping
                self._send(payload, 10)
                continue
            if op == 8:
                raise ConnectionError("CDP closed")
            data += payload
            if b1 & 0x80:
                return data.decode("utf8", "replace")

    def _send(self, payload: bytes, op: int = 1) -> None:
        mask = os.urandom(4)
        n = len(payload)
        head = bytes([0x80 | op])
        head += bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n) if n < 65536 else bytes([0x80 | 127]) + struct.pack(">Q", n)
        self.s.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def call(self, method: str, **params):
        self.n += 1
        mid = self.n
        self._send(json.dumps({"id": mid, "method": method, "params": params}).encode())
        while True:
            m = json.loads(self._frame())
            if m.get("id") == mid:
                if "error" in m:
                    raise RuntimeError(f"{method}: {m['error']}")
                return m.get("result", {})
            if "method" in m:
                self.events.append(m)

    def eval(self, expr: str, await_promise: bool = True):
        r = self.call("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=await_promise)
        if "exceptionDetails" in r:
            raise RuntimeError(f"JS error: {r['exceptionDetails'].get('text')} {r['exceptionDetails'].get('exception', {}).get('description', '')}")
        return r["result"].get("value")

    def drain(self) -> list[dict]:
        """Collect events that arrived while idle (console messages, exceptions)."""
        self.s.settimeout(0.05)
        try:
            while True:
                self.events.append(json.loads(self._frame()))
        except TimeoutError:
            pass
        finally:
            self.s.settimeout(10)
        out, self.events = self.events, []
        return out


def targets(port: int) -> list[dict]:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=5) as r:
        return json.loads(r.read())


def connect_main(port: int) -> CDP:
    for t in targets(port):
        if t.get("type") == "page" and t.get("url", "").endswith(("index.html", "/")) and "console" not in t["url"] and "notice" not in t["url"]:
            return CDP(t["webSocketDebuggerUrl"])
    raise RuntimeError("main page target not found")
