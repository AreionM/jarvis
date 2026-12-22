import json
import shutil
import socket
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from jarvis.config import load_config
from jarvis.musicsource import MusicSources  # noqa: E402
from jarvis.tile import TileLink
from jarvis.tilebus import RequestError, TileBus
from jarvis.tools.base import Result, ToolError

ROOT = Path(__file__).resolve().parents[1]


class FakeSpotify:
    def __init__(self):
        self.volume = None
        self.song = {"title": "Midnight City", "artist": "M83", "album": "Hurry Up", "art_url": None,
                     "progress_ms": 1000, "duration_ms": 243000, "is_playing": True, "volume_pct": 60}

    def set_volume(self, percent):
        self.volume = percent
        return Result.done("ok", percent=percent)

    def player(self):
        return self.song


class FakeLoop:
    def __init__(self, tmp_path):
        self.listening_muted = False
        self.state = "listening"
        self.tile_answer = None
        self.talked = 0
        self.ran = []
        self.commands = SimpleNamespace(path=tmp_path / "commands.jsonl")
        spotify = FakeSpotify()
        steam = SimpleNamespace(running=lambda: SimpleNamespace(name="HELLDIVERS 2", app_id="553850"))

        def run(name, args):
            self.ran.append((name, args))
            return Result.done("done")

        self.toolbox = SimpleNamespace(spotify=spotify, steam=steam, run=run, music=MusicSources(spotify.player, None))

    def toggle_mute(self):
        self.listening_muted = not self.listening_muted

    def talk_now(self):
        self.talked += 1


@pytest.fixture
def link(tmp_path):
    cfg_path = tmp_path / "config.toml"
    shutil.copy(ROOT / "packaging" / "config.template.toml", cfg_path)  # never the real one: it holds personal values
    cfg = load_config(cfg_path)
    loop = FakeLoop(tmp_path)
    t = TileLink(cfg, loop, bus=TileBus(), config_path=cfg_path)
    t.cfg.tile.enabled = False  # don't try to start a program
    t.start()
    yield t
    t.close()


def call(link, name, args=None):
    fn = link.bus._handlers[name]
    return fn(args or {})


def test_mute_sets_wanted_state(link):
    assert call(link, "mute_listening", {"on": True}) == {"muted": True}
    assert call(link, "mute_listening", {"on": True}) == {"muted": True}
    assert call(link, "mute_listening", {"on": False}) == {"muted": False}


def test_media_only_known_actions(link):
    call(link, "media", {"action": "next"})
    assert link.loop.ran == [("media", {"action": "next"})]
    with pytest.raises(RequestError):
        call(link, "media", {"action": "rm -rf"})


def test_volume_is_spotify_only(link):
    assert call(link, "volume", {"target": "spotify", "percent": 40}) == {"percent": 40}
    with pytest.raises(RequestError):
        call(link, "volume", {"target": "pc_audio", "percent": 40})
    with pytest.raises(RequestError):
        call(link, "volume", {"percent": "loud"})


def test_confirm_only_while_asking(link):
    with pytest.raises(RequestError):
        call(link, "confirm_answer", {"yes": True})
    link.loop.state = "confirm"
    call(link, "confirm_answer", {"yes": True})
    assert link.loop.tile_answer is True


def test_typed_command_checks_text(link):
    with pytest.raises(RequestError):
        call(link, "typed_command", {"text": "  "})
    with pytest.raises(RequestError):
        call(link, "typed_command", {"text": "x" * 301})


def test_settings_round_trip_publishes(link):
    values = call(link, "get_settings")["values"]
    assert "hotkeys.toggle_tile" in values
    call(link, "set_setting", {"key": "wake.threshold", "value": 0.4})
    assert link.bus.recent()[-1]["kind"] == "settings"
    assert load_config(link.config_path).wake.threshold == 0.4


def test_state_and_events_reach_bus(link):
    link.on_state("muted")
    link.on_event("reply", text="Your top artist is M83.", spoken=False)
    kinds = [e["kind"] for e in link.bus.recent()]
    assert kinds[-2:] == ["state", "reply"]
    assert link.bus.recent()[-2]["line"] == "Listening is off"


def published(link):
    return sorted([*link.bus.recent(), *link.bus._latest.values()], key=lambda e: e["seq"])


def test_pollers_only_when_wanted(link):
    link._now_playing()
    link._steam()
    assert [e["kind"] for e in published(link)] == ["now_playing", "steam"]
    seq = link.bus._seq
    link._now_playing()  # unchanged song: no new event
    assert link.bus._seq == seq


def test_history_request(link):
    p = link.loop.commands.path
    p.write_text(json.dumps({"ts": "2026-12-17T21:00:00-06:00", "text": "skip"}) + "\n", encoding="utf-8")
    assert call(link, "history")["items"][0]["text"] == "skip"


def test_end_to_end_over_socket(link):
    s = socket.create_connection(("127.0.0.1", link.bus.port), timeout=3)
    r = s.makefile("rb")
    s.sendall((json.dumps({"type": "hello", "token": link.bus.token}) + "\n").encode())
    assert json.loads(r.readline())["type"] == "welcome"
    s.sendall(b'{"type":"request","id":7,"name":"want_now_playing","args":{"on":true}}\n')
    seen = []
    end = time.monotonic() + 3
    while time.monotonic() < end and not any(m.get("kind") == "now_playing" for m in seen):
        seen.append(json.loads(r.readline()))
    assert any(m.get("type") == "response" and m["id"] == 7 for m in seen)
    assert any(m.get("kind") == "now_playing" and m["title"] == "Midnight City" for m in seen)
    r.close()
    s.close()


def test_launch_without_program(link, tmp_path):
    link.cfg.tile.exe = str(tmp_path / "missing.exe")
    assert link.launch() is False


def test_art_becomes_data_url_and_is_cached(link):
    calls = []

    class Http:
        def get(self, url, timeout):
            calls.append(url)
            return SimpleNamespace(status_code=200, content=b"\xff\xd8jpeg", headers={"content-type": "image/jpeg"})

    link.loop.toolbox.spotify.http = Http()
    url = "https://i.scdn.co/image/abc"
    assert link._art(url).startswith("data:image/jpeg;base64,")
    link._art(url)
    assert calls == [url]
    assert link._art("https://evil.example/x.png") is None


def test_strict_booleans(link):
    link.loop.state = "confirm"
    with pytest.raises(RequestError):
        call(link, "confirm_answer", {"yes": "false"})
    with pytest.raises(RequestError):
        call(link, "want_readout", {"on": 1})
    with pytest.raises(RequestError):
        call(link, "history", {"limit": "lots"})


def test_new_app_must_be_a_real_program(link, tmp_path):
    current = call(link, "get_settings")["values"]["apps.programs"]
    bad = {**current, "evil": "powershell -c whatever"}
    with pytest.raises(RequestError):
        call(link, "set_setting", {"key": "apps.programs", "value": bad})
    exe = tmp_path / "game.exe"
    exe.write_bytes(b"MZ")
    call(link, "set_setting", {"key": "apps.programs", "value": {**current, "mygame": str(exe)}})
    assert call(link, "get_settings")["values"]["apps.programs"]["mygame"] == str(exe)


def test_progress_alone_sends_nothing(link):
    link._now_playing()
    link.loop.toolbox.spotify.song = {**link.loop.toolbox.spotify.song, "progress_ms": 9000}
    link._now_playing()
    assert link.bus._seq == 1


def test_traffic_log_never_has_token(link, tmp_path, monkeypatch):
    import jarvis.tile as tile_mod

    monkeypatch.setattr(tile_mod, "LOG_DIR", tmp_path)
    link.bus.on_traffic = link._log_traffic
    link.on_state("working")
    link.bus._request(type("C", (), {"send": lambda self, m: True})(), b'{"type":"request","id":1,"name":"ping"}')
    text = (tmp_path / "tile.jsonl").read_text(encoding="utf-8")
    assert '"kind": "state"' in text and '"name": "ping"' in text
    assert link.bus.token not in text


def test_settings_without_restart_apply_at_once(link):
    record, ducking = link.cfg.record, link.cfg.ducking  # objects the voice loop and ducker hold
    call(link, "set_setting", {"key": "record.start_timeout_s", "value": 9.0})
    call(link, "set_setting", {"key": "ducking.db", "value": 20.0})
    assert link.cfg.record is record and record.start_timeout_s == 9.0
    assert link.cfg.ducking is ducking and ducking.db == 20.0


def test_restart_settings_wait_for_a_restart(link):
    before = link.cfg.stt.model
    assert call(link, "set_setting", {"key": "stt.model", "value": "base.en"})["restart"] is True
    assert link.cfg.stt.model == before


def test_reply_mode_from_settings_applies_now(link):
    link.loop.toolbox.assistant = type("A", (), {"mode": "smart"})()
    call(link, "set_setting", {"key": "replies.mode", "value": "quiet"})
    assert link.loop.toolbox.assistant.mode == "quiet"


def test_tile_tool_sends_window_commands(link, monkeypatch):
    sent = []
    monkeypatch.setattr(link.bus, "publish", lambda kind, **d: sent.append((kind, d)))
    monkeypatch.setattr(TileBus, "connected", property(lambda self: 1))
    link.control("pill")
    link.control("smaller")
    link.control("hide")
    assert sent == [
        ("tile", {"action": "layout", "layout": "pill"}),
        ("tile", {"action": "show"}),
        ("tile", {"action": "step", "dir": -1}),
        ("tile", {"action": "hide"}),
    ]


def test_tile_tool_without_a_tile(link, monkeypatch):
    monkeypatch.setattr(TileBus, "connected", property(lambda self: 0))
    link.control("hide")  # nothing showing: nothing to do
    link.cfg.tile.enabled = True
    link.cfg.tile.exe = str(ROOT / "no-such-tile.exe")
    with pytest.raises(ToolError):
        link.control("compact")


def test_tile_commands_are_not_replayed_to_a_late_tile():
    bus = TileBus()
    bus.publish("tile", action="hide")
    bus.publish("state", state="listening")
    assert [e["kind"] for e in bus.recent()] == ["state"]
    bus.close()


def test_link_hands_the_tile_tool_to_the_toolbox(tmp_path):
    from jarvis.tools import Toolbox

    cfg_path = tmp_path / "config.toml"
    shutil.copy(ROOT / "packaging" / "config.template.toml", cfg_path)  # never the real one: it holds personal values
    cfg = load_config(cfg_path)
    loop = FakeLoop(tmp_path)
    loop.toolbox = Toolbox(cfg)
    t = TileLink(cfg, loop, bus=TileBus(), config_path=cfg_path)
    assert loop.toolbox._made["tile"] == t.control
    t.close()
    assert "tile" not in loop.toolbox._made


def test_tile_tool_waits_for_a_starting_tile(link, monkeypatch):
    sent = []
    up = {"n": 0}
    monkeypatch.setattr(link.bus, "publish", lambda kind, **d: sent.append((kind, d)))
    monkeypatch.setattr(TileBus, "connected", property(lambda self: up["n"]))
    link.proc = SimpleNamespace(poll=lambda: None)  # running, not connected yet
    link.control("show")
    assert sent == []
    up["n"] = 1
    link._control_when_up("compact", timeout_s=1, settle_s=0)
    assert sent == [("tile", {"action": "layout", "layout": "compact"})]
    link.proc = None


def test_restart_needs_a_watchdog_and_pending_settings_are_listed(link):
    data = call(link, "get_settings")
    assert data["can_restart"] is False and data["pending_restart"] == []
    with pytest.raises(RequestError):
        call(link, "restart_jarvis")
    call(link, "set_setting", {"key": "stt.model", "value": "base.en"})
    call(link, "set_setting", {"key": "ducking.db", "value": 20.0})  # applies now
    assert call(link, "get_settings")["pending_restart"] == ["stt.model"]
    call(link, "set_setting", {"key": "stt.model", "value": "small.en"})  # put back
    assert call(link, "get_settings")["pending_restart"] == []
    call(link, "set_setting", {"key": "stt.model", "value": "base.en"})
    done = []
    link.restart = lambda: done.append(True)
    assert call(link, "get_settings")["can_restart"] is True
    assert call(link, "restart_jarvis") == {"ok": True}
    import time
    time.sleep(0.5)
    assert done == [True]


def test_temperature_source_applies_live(link):
    call(link, "set_setting", {"key": "pc.sensors_url", "value": "http://127.0.0.1:9000/data.json"})
    assert link.cfg.pc.sensors_url == "http://127.0.0.1:9000/data.json"


def test_microphone_choices_come_from_the_pc(link, monkeypatch):
    from jarvis import tilesettings
    call(link, "set_setting", {"key": "audio.input_device", "value": "usb microphone"})  # part of a name
    monkeypatch.setattr(tilesettings, "list_input_devices", lambda: ["USB Microphone (2- USB Audio)", "Headset Mic"])
    item = next(d for d in call(link, "get_settings")["schema"] if d["key"] == "audio.input_device")
    assert [c["value"] for c in item["choices"]] == ["", "USB Microphone (2- USB Audio)", "Headset Mic"]
    monkeypatch.setattr(tilesettings, "list_input_devices", lambda: ["Headset Mic"])
    item = next(d for d in call(link, "get_settings")["schema"] if d["key"] == "audio.input_device")
    assert item["choices"][-1]["label"].endswith("(not found now)")



def test_settings_offer_the_servers_you_are_in_and_changes_reload_the_watch(link):
    reloaded = []
    link.loop.discord = SimpleNamespace(server_names=lambda: ["Afterlife", "Ace Server"], people={}, people_names=lambda: [],
                                        reload_watch=lambda: reloaded.append(1), nick_view=lambda m: m, nick_store=lambda m: m)
    schema = {d["key"]: d for d in call(link, "get_settings")["schema"]}
    assert schema["discord.watch_servers"]["item_choices"] == ["Afterlife", "Ace Server"]
    call(link, "set_setting", {"key": "discord.watch_servers", "value": ["Ace Server", "Old Place"]})
    assert wait_until(lambda: reloaded)
    assert link.cfg.discord.watch_servers == ["Ace Server", "Old Place"]
    schema = {d["key"]: d for d in call(link, "get_settings")["schema"]}
    assert schema["discord.watch_servers"]["item_choices"] == ["Afterlife", "Ace Server", "Old Place"]


def test_settings_page_without_discord_keeps_the_typed_list(link):
    schema = {d["key"]: d for d in call(link, "get_settings")["schema"]}
    assert "item_choices" not in schema["discord.watch_servers"]


def wait_until(cond, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_friends_setting_offers_the_people_seen(link):
    link.loop.discord = SimpleNamespace(server_names=lambda: [], people={"1": {}}, people_names=lambda: ["Sam", "Kim"],
                                        reload_watch=lambda: None, nick_view=lambda m: m, nick_store=lambda m: m)
    schema = {d["key"]: d for d in call(link, "get_settings")["schema"]}
    assert schema["discord.friends"]["item_choices"] == ["Sam", "Kim"]
    call(link, "set_setting", {"key": "discord.friends", "value": ["Kim", "Old Friend"]})
    schema = {d["key"]: d for d in call(link, "get_settings")["schema"]}
    assert schema["discord.friends"]["item_choices"] == ["Sam", "Kim", "Old Friend"]


def test_friends_setting_merges_decorated_and_plain_spellings(link):
    link.loop.discord = SimpleNamespace(server_names=lambda: [], people={"1": {}}, people_names=lambda: ["Freya", "Kim"],
                                        reload_watch=lambda: None, nick_view=lambda m: m, nick_store=lambda m: m)
    call(link, "set_setting", {"key": "discord.friends", "value": ["♰ Freya ♰", "Freya"]})
    got = call(link, "get_settings")
    schema = {d["key"]: d for d in got["schema"]}
    assert got["values"]["discord.friends"] == ["Freya"]
    assert schema["discord.friends"]["item_choices"] == ["Freya", "Kim"]


def test_nicknames_setting_shows_names_and_saves_ids(link):
    link.loop.discord = SimpleNamespace(server_names=lambda: [], people={}, people_names=lambda: [], reload_watch=lambda: None,
                                        nick_view=lambda m: {"Freya": "Metal Wolf"},
                                        nick_store=lambda m: {"2": "Metal Wolf"})
    call(link, "set_setting", {"key": "discord.nicknames", "value": {"Freya": "Metal Wolf"}})
    assert call(link, "get_settings")["values"]["discord.nicknames"] == {"Freya": "Metal Wolf"}
    assert link.cfg.discord.nicknames == {"2": "Metal Wolf"}


def test_tile_traffic_log_leaves_out_discord_message_text(link, tmp_path, monkeypatch):
    import jarvis.tile as tile_mod

    monkeypatch.setattr(tile_mod, "LOG_DIR", tmp_path)
    link._log_traffic("out", {"kind": "command", "tool": "discord", "result": "Sam says secret words"})
    link._log_traffic("out", {"kind": "notice", "id": "discord-ask-1", "text": "wanna game? secret"})
    out = (tmp_path / "tile.jsonl").read_text(encoding="utf-8")
    assert "secret" not in out and out.count("(private)") == 2
