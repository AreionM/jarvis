import json

from jarvis.config import DEFAULT_CONFIG_PATH, load_config
from jarvis.tools import Toolbox
from jarvis.tools.apps import Apps
from jarvis.tools.media import Media
from jarvis.tools.voicemeeter import Voicemeeter

from .fakes import FakeMixer


def box(**over):
    cfg = load_config(DEFAULT_CONFIG_PATH)
    cfg.apps = {"notepad": "notepad.exe"}
    over.setdefault("voicemeeter", Voicemeeter(cfg.voicemeeter, mixer=FakeMixer()))
    over.setdefault("media", Media(send=lambda vk: None))
    over.setdefault("apps", Apps(cfg.apps, spawn=lambda a: None, closer=lambda p: True))
    return Toolbox(cfg, **over)


def test_definitions_are_valid_and_narrow():
    defs = box().definitions()
    names = [d["name"] for d in defs]
    assert names == [
        "launch_game", "media", "play_playlist", "now_playing", "play_music", "play_my_music",
        "my_listening", "music_volume", "set_volume", "mute", "output",
        "open_app", "close_app", "assistant", "voice", "like_song", "sleep_timer", "remember", "habit", "check", "recall", "clear_history", "look_up", "music_source", "steam_info", "pc", "reminder", "briefing", "weather", "feature_idea", "tile",
    ]
    for d in defs:
        schema = d["input_schema"]
        assert schema["additionalProperties"] is False
        assert set(schema["required"]) == set(schema["properties"])
        json.dumps(d)
    open_app = next(d for d in defs if d["name"] == "open_app")
    assert open_app["input_schema"]["properties"]["name"]["enum"] == ["notepad"]


def test_no_apps_means_no_app_tools():
    b = box()
    b.cfg.apps = {}
    assert "open_app" not in [d["name"] for d in b.definitions()]


def test_run_dispatches_and_turns_errors_into_spoken_failures():
    b = box()
    r = b.run("set_volume", {"target": "pc_audio", "mode": "change", "db": -6})
    assert r.ok and r.message == "PC audio at -6 dB"
    assert not b.run("set_volume", {"target": "subwoofer", "mode": "level", "db": 0}).ok
    assert b.run("rm_rf", {}).message == "I don't have a tool called rm_rf."
    assert b.run("mute", {"target": "mic"}).message == "That didn't make sense to me."


def test_close_app_through_toolbox_asks_first():
    r = box().run("close_app", {"name": "notepad"})
    assert r.needs_confirmation


def test_music_tools_dispatch_to_spotify():
    from jarvis.tools.spotify import Spotify

    from .fakes import FakeSpotifyAPI, MemoryStore, artist

    api = FakeSpotifyAPI()
    api.devices = [{"id": "pc1", "name": "PC", "type": "Computer", "is_active": True, "is_restricted": False}]
    api.search_results = {"best_match": {"items": [artist("J. Cole")]}}
    api.top_artists = [artist("J. Cole")]
    sp = Spotify(playlists={}, store=MemoryStore(spotify_client_id="c", spotify_refresh_token="r"),
                 http=api.client(), opener=lambda u: None, sleep=lambda s: None)
    b = box(spotify=sp)
    assert b.run("play_music", {"query": "j cole", "kind": "artist", "shuffle": True, "queue": False}).message == (
        "Playing J. Cole"
    )
    assert b.run("my_listening", {"kind": "top_artists", "period": "month"}).message == (
        "Your top artists lately are J. Cole."
    )
    r = b.run("play_my_music", {"source": "liked", "shuffle": True})
    assert not r.ok and "liked songs" in r.message


# --- music volume is Spotify's own volume by default -----------------------------


class FakeSpotifyVolume:
    def __init__(self, now=50):
        self.now, self.calls = now, []

    def change_volume(self, delta):
        self.calls.append(("change", delta))
        self.now = max(0, min(100, self.now + delta))
        from jarvis.tools.base import Result

        return Result.done(f"Spotify volume {self.now}%")

    def set_volume(self, pct):
        self.calls.append(("set", pct))
        self.now = pct
        from jarvis.tools.base import Result

        return Result.done(f"Spotify volume {pct}%")


def _box(music_volume="spotify"):
    from jarvis.config import DEFAULT_CONFIG_PATH, load_config
    from jarvis.tools import Toolbox
    from jarvis.tools.voicemeeter import Voicemeeter

    from .fakes import FakeMixer

    cfg = load_config(DEFAULT_CONFIG_PATH)
    cfg.spotify["music_volume"] = music_volume
    mixer = FakeMixer()
    sp = FakeSpotifyVolume()
    return Toolbox(cfg, voicemeeter=Voicemeeter(cfg.voicemeeter, mixer=mixer), spotify=sp), sp, mixer


def test_turn_the_music_down_changes_spotify_not_the_mixer():
    from jarvis.router import fast_path

    box, sp, mixer = _box()
    call = fast_path("turn the music down a bit")
    assert box.run(call.name, call.args).ok
    assert sp.calls == [("change", -5)] and not any(p.startswith("Strip[4]") for p, _ in mixer.log)
    call = fast_path("turn the music up a lot")
    box.run(call.name, call.args)
    assert sp.calls[-1] == ("change", 33)


def test_claude_gets_music_volume_tool_and_no_music_mixer_target():
    box, sp, _ = _box()
    defs = {d["name"]: d for d in box.definitions()}
    assert "music" not in defs["set_volume"]["input_schema"]["properties"]["target"]["enum"]
    assert box.run("music_volume", {"mode": "level", "amount": 40}).ok and sp.now == 40


def test_mixer_choice_keeps_the_old_behaviour():
    box, sp, mixer = _box("mixer")
    assert "music_volume" not in {d["name"] for d in box.definitions()}
    assert box.run("set_volume", {"target": "music", "mode": "change", "db": -3}).ok
    assert sp.calls == [] and any(p.startswith("Strip[4]") for p, _ in mixer.log)


def test_mute_the_music_pauses_spotify_when_music_is_on_spotify():
    from jarvis.tools.media import Media

    box, sp, mixer = _box()
    pressed = []
    box._made["media"] = Media(send=pressed.append)
    assert box.run("mute", {"target": "music", "on": True}).ok
    assert pressed and "Strip[4].Mute" not in mixer.values


def test_tile_tool_needs_a_running_tile_and_passes_the_action():
    b = box()
    assert not b.run("tile", {"action": "pill"}).ok
    seen = []
    b.set_tile(seen.append)
    assert b.run("tile", {"action": "smaller"}).ok
    assert seen == ["smaller"]
    assert not b.run("tile", {"action": "explode"}).ok
    b.cfg.tile.enabled = False
    assert "tile" not in [d["name"] for d in b.definitions()]
