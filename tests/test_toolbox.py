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
        "my_listening", "set_volume", "mute", "output",
        "open_app", "close_app", "assistant", "voice",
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
