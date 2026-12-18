import json
import socket
import time

import pytest

from jarvis import tilebus
from jarvis.tilebus import RequestError, TileBus, history_page


class Tile:
    """A minimal test client speaking the tile's side of the link."""

    def __init__(self, bus: TileBus, token: str | None = None):
        self.sock = socket.create_connection(("127.0.0.1", bus.port), timeout=3)
        self.reader = self.sock.makefile("rb")
        self.send({"type": "hello", "token": bus.token if token is None else token})

    def send(self, msg) -> None:
        self.sock.sendall((json.dumps(msg) + "\n").encode())

    def recv(self):
        line = self.reader.readline()
        return json.loads(line) if line else None

    def until(self, pred, limit: int = 50):
        for _ in range(limit):
            msg = self.recv()
            if msg is None:
                return None
            if pred(msg):
                return msg
        raise AssertionError("message not seen")

    def request(self, name, args=None, rid=1):
        self.send({"type": "request", "id": rid, "name": name, "args": args or {}})
        return self.until(lambda m: m["type"] == "response" and m["id"] == rid)

    def close(self):
        self.reader.close()  # the file object holds the socket open too
        self.sock.close()


@pytest.fixture
def bus():
    b = TileBus().start()
    yield b
    b.close()


def wait_for(cond, timeout=2.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_only_listens_locally():
    with pytest.raises(ValueError):
        TileBus(host="0.0.0.0")


def test_launch_line_has_port_and_token(bus):
    data = json.loads(bus.launch_line())
    assert data == {"port": bus.port, "token": bus.token}
    assert len(bus.token) >= 32


def test_wrong_token_is_refused(bus):
    t = Tile(bus, token="nope")
    assert t.recv() is None  # connection closed, no welcome
    assert bus.connected == 0


def test_first_line_must_be_hello(bus):
    s = socket.create_connection(("127.0.0.1", bus.port), timeout=3)
    s.sendall(b'{"type":"request","id":1,"name":"ping"}\n')
    assert s.makefile("rb").readline() == b""
    s.close()


def test_welcome_then_backlog(bus):
    bus.publish("state", state="listening")
    bus.publish("command", text="skip")
    t = Tile(bus)
    welcome = t.recv()
    assert welcome["type"] == "welcome" and welcome["seq"] == 2
    first, second = t.recv(), t.recv()
    assert (first["kind"], first["state"]) == ("state", "listening")
    assert (second["kind"], second["text"]) == ("command", "skip")
    t.close()


def test_live_events_reach_tile(bus):
    t = Tile(bus)
    t.until(lambda m: m["type"] == "welcome")
    assert wait_for(lambda: bus.connected == 1)
    bus.publish("reply", text="Your top artist is M83.", spoken=False)
    msg = t.until(lambda m: m["type"] == "event")
    assert msg["kind"] == "reply" and msg["spoken"] is False and "ts" in msg
    t.close()


def test_ring_keeps_last_200_and_skips_levels(bus):
    for i in range(tilebus.RING_SIZE + 50):
        bus.publish("command", text=str(i))
    bus.publish("level", bands=[0.1] * 12)
    recent = bus.recent()
    assert len(recent) == tilebus.RING_SIZE
    assert recent[0]["text"] == "50"
    assert all(e["kind"] != "level" for e in recent)


def test_ping_and_unknown_request(bus):
    t = Tile(bus)
    assert t.request("ping")["result"] == {"pong": True}
    bad = t.request("run_shell", {"cmd": "x"}, rid=2)
    assert bad["ok"] is False and "Unknown request" in bad["error"]
    t.close()


def test_handler_errors_are_plain(bus):
    def fail(args):
        raise RequestError("Voicemeeter isn't running")

    def crash(args):
        raise RuntimeError("secret details")

    bus.handle("fail", fail)
    bus.handle("crash", crash)
    t = Tile(bus)
    assert t.request("fail")["error"] == "Voicemeeter isn't running"
    r = t.request("crash", rid=2)
    assert r["ok"] is False and "secret" not in r["error"]
    t.close()


def test_handler_gets_args(bus):
    got = []
    bus.handle("media", lambda args: got.append(args) or "ok")
    t = Tile(bus)
    assert t.request("media", {"action": "next"})["result"] == "ok"
    assert got == [{"action": "next"}]
    t.close()


def test_bad_json_keeps_connection(bus):
    t = Tile(bus)
    t.sock.sendall(b"not json\n")
    assert t.until(lambda m: m["type"] == "response")["ok"] is False
    assert t.request("ping", rid=5)["ok"] is True
    t.close()


def test_long_line_closes(bus, monkeypatch):
    monkeypatch.setattr(tilebus, "MAX_LINE", 100)
    t = Tile(bus)
    t.until(lambda m: m["type"] == "welcome")
    t.sock.sendall(b"x" * 300 + b"\n")
    assert t.until(lambda m: False, limit=500) is None
    assert wait_for(lambda: bus.connected == 0)


def test_disconnect_is_dropped(bus):
    t = Tile(bus)
    t.until(lambda m: m["type"] == "welcome")
    assert wait_for(lambda: bus.connected == 1)
    t.close()
    assert wait_for(lambda: bus.connected == 0)
    bus.publish("state", state="working")  # no error with nobody listening


def test_client_limit(bus):
    tiles = [Tile(bus) for _ in range(tilebus.MAX_CLIENTS)]
    for t in tiles:
        t.until(lambda m: m["type"] == "welcome")
    extra = Tile(bus)
    assert extra.recv() is None
    for t in tiles:
        t.close()


def write_log(path, n):
    with open(path, "w", encoding="utf-8") as f:
        for i in range(n):
            f.write(json.dumps({"ts": f"2026-12-17T21:{i // 60:02d}:{i % 60:02d}-06:00", "text": f"c{i}",
                                "usage": {"input_tokens": 5}, "timings": {"after_speech": 1.2}}) + "\n")
        f.write("garbage\n")


def test_history_newest_first_and_paged(tmp_path):
    p = tmp_path / "commands.jsonl"
    write_log(p, 120)
    page = history_page(p, limit=50)
    assert [r["text"] for r in page["items"][:2]] == ["c119", "c118"]
    assert page["more"] is True and len(page["items"]) == 50
    nxt = history_page(p, before=page["items"][-1]["ts"], limit=50)
    assert nxt["items"][0]["text"] == "c69"
    last = history_page(p, before=nxt["items"][-1]["ts"], limit=50)
    assert len(last["items"]) == 20 and last["more"] is False


def test_history_rows_are_trimmed(tmp_path):
    p = tmp_path / "commands.jsonl"
    write_log(p, 1)
    row = history_page(p)["items"][0]
    assert "usage" not in row and row["seconds"] == 1.2


def test_history_missing_file(tmp_path):
    assert history_page(tmp_path / "none.jsonl") == {"items": [], "more": False}


def test_history_handles_windows_line_endings(tmp_path):
    p = tmp_path / "commands.jsonl"
    p.write_bytes(b'{"ts": "2026-12-17T21:00:00-06:00", "text": "a"}\r\n{"ts": "2026-12-17T21:00:01-06:00", "text": "b"}\r\n')
    assert [r["text"] for r in history_page(p)["items"]] == ["b", "a"]


def test_history_reads_across_blocks(tmp_path):
    p = tmp_path / "commands.jsonl"
    write_log(p, 400)
    rows = []
    for line in tilebus._lines_backwards(p, block=97):
        rows.append(line)
    assert rows[0] == "garbage" and len(rows) == 401


def test_latest_song_replayed_but_not_kept_in_ring(bus):
    bus.publish("now_playing", title="A")
    bus.publish("now_playing", title="B")
    bus.publish("readout", cpu_pct=10)
    assert bus.recent() == []
    t = Tile(bus)
    t.until(lambda m: m["type"] == "welcome")
    got = [t.recv(), t.recv()]
    assert [(m["kind"], m.get("title")) for m in got] == [("now_playing", "B"), ("readout", None)]
    t.close()


def test_slow_tile_never_blocks_publish(bus, monkeypatch):
    monkeypatch.setattr(tilebus, "SEND_QUEUE", 5)
    t = Tile(bus)  # never reads
    assert wait_for(lambda: bus.connected == 1)
    start = time.monotonic()
    for _ in range(2000):
        bus.publish("command", text="x" * 2000)
    assert time.monotonic() - start < 2
    assert wait_for(lambda: bus.connected == 0)
    t.close()
