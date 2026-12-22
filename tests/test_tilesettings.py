"""Settings for the tile: every key reads and round-trips, bad input is refused, the file stays safe."""

from __future__ import annotations

import re
import shutil
import tomllib
from pathlib import Path

import pytest

from jarvis import tilesettings as ts
from jarvis.config import DEFAULT_CONFIG_PATH, load_config
from jarvis.tilebus import RequestError

GAMES = ["HELLDIVERS™ 2", "Counter-Strike 2", "Hades II"]

# A good new value for every key, used for the round-trip test.
SAMPLES: dict[str, object] = {
    "user.name": "Sam",
    "wake.threshold": 0.4, "wake.bare_jarvis": False, "wake.bare_threshold": 0.7,
    "wake.verifier": True, "wake.verifier_threshold": 0.3, "wake.peak_frames": 3,
    "wake.cooldown_s": 2.5, "wake.chime": False, "wake.check": False,
    "audio.input_device": "Some Mic", "record.vad_threshold": 0.6,
    "record.start_timeout_s": 5.0, "record.end_silence_s": 0.8, "record.max_s": 12.0,
    "record.short_end_silence_s": 1.1, "record.short_speech_s": 0.8,
    "stt.engine": "whisper", "stt.model": "base.en", "stt.compute_type": "float32", "stt.cpu_threads": 2,
    "stt.beam_size": 2, "stt.vocabulary": ["Helldivers", "Valheim"], "stt.add_game_names": False,
    "stt.max_game_names": 10,
    "replies.mode": "quiet", "replies.thinking_tick": False, "replies.engine": "kokoro",
    "replies.fallback": "none", "replies.voice": "en_US-ryan-high",
    "replies.voices.kokoro": "bm_lewis", "replies.voices.elevenlabs": "abc123",
    "replies.voices.cartesia": "voice-1", "replies.volume": 0.5, "replies.speed": 1.2,
    "replies.elevenlabs_model": "eleven_flash_v2_5", "replies.cartesia_model": "sonic-x",
    "replies.cloud_timeout_s": 6.0, "replies.stream": False,
    "hotkeys.mute_listening": "Ctrl+Shift+F9", "hotkeys.push_to_talk": "Ctrl+Alt+K", "hotkeys.toggle_tile": "Ctrl+Alt+Y", "hotkeys.stop_talking": "Ctrl+Alt+X",
    "bargein.enabled": False, "bargein.stop_words": False, "bargein.wake": False, "tile.enabled": False,
    "discord.mute_mic_while_listening": True,
    "ducking.enabled": False, "ducking.targets": ["pc_audio", "music"], "ducking.db": 8.0,
    "ducking.reply_db": 3.0,
    "spotify.music_volume": "mixer", "voicemeeter.mic": "Strip[1]", "voicemeeter.pc_audio": "Strip[2]", "voicemeeter.music": "Strip[3]",
    "voicemeeter.speakers": "Bus[2]", "voicemeeter.headphones": "Bus[3]",
    "apps.programs": {"notepad": "notepad.exe", "calc": "calc.exe"},
    "apps.processes": {"firefox": "Firefox.exe"},
    "apps.nicknames": {"scribble": "firefox"},
    "games.aliases": {"hd": "HELLDIVERS™ 2"},
    "spotify.playlists": {"focus": "37i9dQZF1DX8NTLI2TtZa6"},
    "steam.path": "C:/Games/Steam",
    "briefing.enabled": False, "briefing.offer": False, "briefing.offer_from_hour": 7,
    "briefing.hold_in_game": False, "briefing.hold_in_call": False, "briefing.weekly_day": "saturday",
    "briefing.location": "city", "briefing.city": "Leeds", "briefing.units": "imperial",
    "briefing.topics": ["steam deck", "amd"], "briefing.news_feeds": ["https://example.com/feed"],
    "briefing.style": "cyan", "briefing.screen": "main",
    "tile.log": True, "wake.check_window_s": 1.0, "wake.check_match": 0.7,
    "followup.enabled": False, "followup.window_s": 4.0, "followup.max_turns": 2,
    "followup.memory_s": 120.0, "web.enabled": False, "web.daily_cap": 10, "web.max_searches": 2,
    "history.enabled": False, "history.keep_days": 30, "music.browser": False, "music.browser_label": "Browser",
    "pc.sensors_url": "http://127.0.0.1:8086/data.json", "discord.enabled": True,
    "discord.read_messages": False, "discord.asks_to_reminders": False,
    "discord.watch_servers": ["Squad"], "discord.watch_channels": ["123456789012345678"],
    "discord.friends": ["Sam", "123456789"], "discord.nicknames": {"123": "Metal Wolf"}, "discord.watch_limit": 12, "discord.call_alert": False, "discord.call_alert_friends": 4, "discord.call_alert_cooldown_min": 45,
}
FILE_KEYS = [k for k in ts.SCHEMA_BY_KEY if k != "startup.logon"]


@pytest.fixture
def cfg(tmp_path: Path) -> Path:
    p = tmp_path / "config.toml"
    shutil.copy(DEFAULT_CONFIG_PATH, p)
    return p


def test_schema_shape() -> None:
    types = {"bool", "int", "float", "choice", "text", "list", "map", "hotkey", "device"}
    for it in ts.SCHEMA:
        d = it.describe()
        assert d["type"] in types
        assert re.fullmatch(r"[a-z_]+(\.[a-z_]+)+", d["key"])
        assert d["label"] and d["help"] and d["section"]
        assert isinstance(d["restart"], bool)
        if d["type"] == "choice":
            assert d["choices"]
        if d["type"] in ("int", "float"):
            assert "min" in d and "max" in d


def test_no_secret_keys_or_brand_names_in_schema() -> None:
    for it in ts.SCHEMA:
        assert not set(re.split(r"[._]", it.key)) & {"key", "token", "secret", "password", "credential"}, it.key
        text = f"{it.label} {it.help}".lower()
        for brand in ("fifine", "voicemeeter", "radeon", "nvidia"):
            assert brand not in text, (it.key, brand)


def test_samples_cover_every_file_key() -> None:
    assert set(SAMPLES) == set(FILE_KEYS)


def test_get_settings_reads_every_key(cfg: Path) -> None:
    data = ts.get_settings(cfg)
    assert set(data["values"]) == set(ts.SCHEMA_BY_KEY)
    assert len(data["schema"]) == len(ts.SCHEMA)
    assert data["values"]["games.aliases"] == {"hd2": "Helldivers 2"}
    assert data["values"]["wake.threshold"] == load_config(cfg).wake.threshold


@pytest.mark.parametrize("key", FILE_KEYS)
def test_every_key_round_trips(cfg: Path, key: str) -> None:
    value = SAMPLES[key]
    result = ts.set_setting(key, value, cfg)
    assert result["ok"] is True and isinstance(result["restart"], bool)
    got = ts.get_settings(cfg)["values"][key]
    if ts.SCHEMA_BY_KEY[key].type == "hotkey":
        assert got == ts.normalize_hotkey(str(value))
    elif key == "apps.programs":
        assert got["notepad"] == "notepad.exe" and "discord" not in got
    else:
        assert got == value
    load_config(cfg)  # the file is still valid for the real loader


def test_restart_flag_follows_schema(cfg: Path) -> None:
    assert ts.set_setting("stt.model", "base.en", cfg)["restart"] is True
    assert ts.set_setting("replies.mode", "quiet", cfg)["restart"] is False


def test_setting_the_same_value_changes_nothing(cfg: Path) -> None:
    before = cfg.read_bytes()
    current = ts.get_settings(cfg)["values"]["wake.threshold"]
    assert ts.set_setting("wake.threshold", current, cfg) == {"ok": True, "restart": False}
    assert cfg.read_bytes() == before
    assert not cfg.with_name("config.toml.bak").exists()


def test_comments_and_other_values_survive(cfg: Path) -> None:
    before = cfg.read_text(encoding="utf-8")
    ts.set_setting("wake.threshold", 0.42, cfg)
    ts.set_setting("replies.mode", "talkative", cfg)
    ts.set_setting("games.aliases", {"hd2": "Helldivers 2", "cs": "Counter-Strike 2"}, cfg)
    after = cfg.read_text(encoding="utf-8")
    comments = [ln for ln in before.splitlines() if ln.lstrip().startswith("#")]
    assert comments
    for ln in comments:
        assert ln in after
    old, new = tomllib.loads(before), tomllib.loads(after)
    assert new["wake"]["threshold"] == 0.42
    for section in ("record", "stt", "apps", "voicemeeter", "spotify"):
        assert old[section] == new[section]


def test_inline_comment_on_a_changed_line_survives(tmp_path: Path) -> None:
    p = tmp_path / "config.toml"
    p.write_text('[wake]\nthreshold = 0.5  # my note\n', encoding="utf-8")
    ts.set_setting("wake.threshold", 0.4, p)
    assert "# my note" in p.read_text(encoding="utf-8")


def test_backup_is_the_previous_file(cfg: Path) -> None:
    before = cfg.read_bytes()
    ts.set_setting("wake.threshold", 0.41, cfg)
    assert cfg.with_name("config.toml.bak").read_bytes() == before


def test_bak_is_git_ignored() -> None:
    assert "config.toml.bak" in (DEFAULT_CONFIG_PATH.parent / ".gitignore").read_text(encoding="utf-8")


def test_unknown_and_secret_keys_refused(cfg: Path) -> None:
    before = cfg.read_bytes()
    for key in ("nope.nothing", "wake.model", "spotify.client_id", "anthropic_api_key",
                "spotify_refresh_token", "creds.anything", "", "wake", "__class__"):
        with pytest.raises(RequestError):
            ts.set_setting(key, "x", cfg)
    assert cfg.read_bytes() == before


@pytest.mark.parametrize("key,value", [
    ("wake.threshold", 0.0), ("wake.threshold", 1.5), ("wake.threshold", "loud"),
    ("wake.threshold", True), ("wake.threshold", float("nan")), ("wake.threshold", None),
    ("wake.peak_frames", 9), ("wake.peak_frames", 1.5), ("wake.chime", "maybe"),
    ("stt.model", "gigantic"), ("stt.cpu_threads", 0), ("replies.mode", "shouting"),
    ("replies.engine", "robot"), ("replies.fallback", "elevenlabs"), ("replies.volume", 2),
    ("replies.speed", 0.1), ("replies.voice", ""), ("replies.voice", "a\nb"),
    ("replies.voice", "x" * 1000), ("replies.voices.kokoro", 5),
    ("ducking.targets", ["pc_audio", "speakers"]), ("ducking.targets", 7), ("ducking.db", -3),
    ("ducking.db", 99), ("voicemeeter.mic", "Strip[9]"), ("voicemeeter.mic", ""), ("voicemeeter.mic", "Bus[0]"), ("voicemeeter.mic", "Strip[8]"),
    ("voicemeeter.speakers", "Strip[0]"), ("record.end_silence_s", 0.0),
    ("apps.programs", {"": "x.exe"}), ("apps.programs", {"a": ""}), ("apps.programs", "notepad"),
    ("apps.programs", {"a": 3}), ("apps.nicknames", {"x": "no such app"}),
    ("apps.nicknames", {"discord": "firefox"}), ("apps.processes", {"ghost": "g.exe"}),
    ("games.aliases", ["a"]), ("spotify.playlists", {"a": ""}),
    ("hotkeys.mute_listening", "m"), ("hotkeys.mute_listening", "Ctrl+Alt"),
    ("hotkeys.mute_listening", "Ctrl+Alt+Banana"), ("hotkeys.mute_listening", "Ctrl+A+B"),
    ("hotkeys.mute_listening", 5), ("hotkeys.mute_listening", "Ctrl+Ctrl+M"),
    ("hotkeys.push_to_talk", "<ctrl>+<alt>+m"),  # same as mute listening
    ("pc.sensors_url", "file:///c:/x"), ("pc.sensors_url", "localhost"),
    ("discord.watch_channels", ["general"]), ("discord.call_alert_friends", 0),
    ("followup.window_s", 30), ("wake.check_match", 0),
])
def test_bad_values_refused_and_file_untouched(cfg: Path, key: str, value: object) -> None:
    before = cfg.read_bytes()
    with pytest.raises(RequestError) as e:
        ts.set_setting(key, value, cfg)
    assert str(e.value) and "Traceback" not in str(e.value)
    assert cfg.read_bytes() == before
    assert not cfg.with_name("config.toml.bak").exists()
    assert not list(cfg.parent.glob(".config.toml.*"))  # no temp files left


def test_hotkeys() -> None:
    assert ts.normalize_hotkey("Ctrl+Alt+M") == "<ctrl>+<alt>+m"
    assert ts.normalize_hotkey("alt + shift + F5") == "<alt>+<shift>+<f5>"
    assert ts.normalize_hotkey("<ctrl>+<alt>+j") == "<ctrl>+<alt>+j"
    assert ts.normalize_hotkey("Win+Space") == "<cmd>+<space>"
    assert ts.normalize_hotkey("  ") == ""


def test_empty_hotkey_turns_it_off(cfg: Path) -> None:
    ts.set_setting("hotkeys.push_to_talk", "", cfg)
    assert load_config(cfg).hotkeys.push_to_talk == ""


def test_text_coercion_variants(cfg: Path) -> None:
    ts.set_setting("stt.vocabulary", "alpha, beta , alpha,,", cfg)
    assert ts.get_settings(cfg)["values"]["stt.vocabulary"] == ["alpha", "beta"]
    ts.set_setting("games.aliases", '{"x": "Hades II"}', cfg)
    assert ts.get_settings(cfg)["values"]["games.aliases"] == {"x": "Hades II"}
    ts.set_setting("wake.threshold", "0.45", cfg)
    ts.set_setting("wake.chime", "off", cfg)
    assert load_config(cfg).wake.chime is False


def test_optional_empty_removes_the_key(cfg: Path) -> None:
    ts.set_setting("steam.path", "C:/S", cfg)
    assert tomllib.loads(cfg.read_text(encoding="utf-8"))["steam"]["path"] == "C:/S"
    ts.set_setting("steam.path", "", cfg)
    assert "path" not in tomllib.loads(cfg.read_text(encoding="utf-8")).get("steam", {})
    ts.set_setting("audio.input_device", "", cfg)
    assert load_config(cfg).audio.input_device is None


def test_windows_paths_written_without_escapes(cfg: Path) -> None:
    ts.set_setting("steam.path", "A:\\Games\\Steam", cfg)
    assert "A:\\Games\\Steam" in cfg.read_text(encoding="utf-8")
    assert ts.get_settings(cfg)["values"]["steam.path"] == "A:\\Games\\Steam"


def test_apps_keep_process_and_nicknames_when_program_changes(cfg: Path) -> None:
    progs = ts.get_settings(cfg)["values"]["apps.programs"]
    progs["firefox"] = "firefox2.exe"
    ts.set_setting("apps.programs", progs, cfg)
    app = load_config(cfg).apps["firefox"]
    assert app["open"] == "firefox2.exe" and app["also"] == ["browser"]
    assert ts.get_settings(cfg)["values"]["apps.processes"] == {"discord": "Discord.exe"}


def test_nickname_for_plain_string_app(cfg: Path) -> None:
    ts.set_setting("apps.nicknames", {**ts.get_settings(cfg)["values"]["apps.nicknames"], "music": "spotify"}, cfg)
    assert ts.get_settings(cfg)["values"]["apps.nicknames"]["music"] == "spotify"
    assert load_config(cfg).apps["spotify"]["also"] == ["music"]


def test_failed_write_leaves_file_intact(cfg: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    before = cfg.read_bytes()

    def boom(*a: object, **k: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(ts.os, "replace", boom)
    with pytest.raises(RequestError, match="Nothing was changed"):
        ts.set_setting("wake.threshold", 0.41, cfg)
    assert cfg.read_bytes() == before
    assert not list(cfg.parent.glob(".config.toml.*"))


def test_unreadable_config_gives_plain_error(tmp_path: Path) -> None:
    with pytest.raises(RequestError):
        ts.set_setting("wake.threshold", 0.4, tmp_path / "missing.toml")
    with pytest.raises(RequestError):
        ts.get_settings(tmp_path / "missing.toml")


def test_start_at_logon_calls_startup(cfg: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from jarvis import startup

    calls: list[str] = []
    monkeypatch.setattr(startup, "install", lambda: calls.append("install") or 0)
    monkeypatch.setattr(startup, "remove", lambda: calls.append("remove") or 0)
    assert ts.set_setting("startup.logon", True, cfg) == {"ok": True, "restart": False}
    ts.set_setting("startup.logon", False, cfg)
    assert calls == ["install", "remove"]
    monkeypatch.setattr(startup, "install", lambda: 1)
    with pytest.raises(RequestError):
        ts.set_setting("startup.logon", True, cfg)


def test_start_at_logon_off_windows_is_a_plain_error(cfg: Path) -> None:
    import sys

    if sys.platform == "win32":
        pytest.skip("this checks the non-Windows message")
    with pytest.raises(RequestError, match="Windows"):
        ts.set_setting("startup.logon", True, cfg)


def test_list_input_devices_fails_soft(monkeypatch: pytest.MonkeyPatch) -> None:
    from jarvis import audio

    def boom() -> list[object]:
        raise RuntimeError("no audio system")

    monkeypatch.setattr(audio, "list_input_devices", boom)
    assert ts.list_input_devices() == []


def test_microphone_list_shows_each_mic_once(monkeypatch: pytest.MonkeyPatch) -> None:
    from jarvis import audio
    from jarvis.audio import InputDevice

    devs = [InputDevice(0, "Microphone (USB Audio Devic", "MME", 44100.0),
            InputDevice(1, "Microphone (USB Audio Device)", "Windows DirectSound", 44100.0),
            InputDevice(2, "Microphone (USB Audio Device)", "Windows WASAPI", 48000.0),
            InputDevice(3, "Headset (Wireless)", "Windows WASAPI", 48000.0),
            InputDevice(4, "Microphone (USB Audio Device)", "Windows WDM-KS", 48000.0)]
    monkeypatch.setattr(audio, "list_input_devices", lambda: devs)
    assert ts.list_input_devices() == ["Microphone (USB Audio Device)", "Headset (Wireless)"]
    monkeypatch.setattr(audio, "list_input_devices", lambda: devs[:2])  # no WASAPI: all, once each
    assert ts.list_input_devices() == ["Microphone (USB Audio Devic", "Microphone (USB Audio Device)"]


# --- teach_alias

def test_teach_alias_game(cfg: Path) -> None:
    r = ts.teach_alias("hell divers", "helldivers 2", cfg, games=GAMES)
    assert r == {"ok": True, "kind": "game", "heard": "hell divers", "meant": "HELLDIVERS™ 2"}
    assert load_config(cfg).games["aliases"]["hell divers"] == "HELLDIVERS™ 2"
    assert load_config(cfg).games["aliases"]["hd2"] == "Helldivers 2"


def test_teach_alias_app_nickname(cfg: Path) -> None:
    r = ts.teach_alias("fire fox", "firefox", cfg, games=GAMES)
    assert r["kind"] == "app" and r["meant"] == "firefox"
    assert "fire fox" in load_config(cfg).apps["firefox"]["also"]
    assert "browser" in load_config(cfg).apps["firefox"]["also"]


def test_teach_alias_app_by_nickname_and_plain_string_app(cfg: Path) -> None:
    assert ts.teach_alias("spot", "spotify", cfg, games=[])["kind"] == "app"
    assert load_config(cfg).apps["spotify"]["also"] == ["spot"]
    assert ts.teach_alias("web", "browser", cfg, games=[])["meant"] == "firefox"


def test_teach_alias_refuses_unknown_and_bad_input(cfg: Path) -> None:
    before = cfg.read_bytes()
    for heard, meant in [("blorp", "zzzz nothing"), ("", "firefox"), ("x", " "),
                         ("firefox", "spotify"), ("browser", "opera"), ("same", "same"),
                         ("a\nb", "firefox"), ("x" * 999, "firefox")]:
        with pytest.raises(RequestError):
            ts.teach_alias(heard, meant, cfg, games=GAMES)
    assert cfg.read_bytes() == before


def test_teach_alias_prefers_exact_app_over_close_game(cfg: Path) -> None:
    r = ts.teach_alias("opera g x", "opera", cfg, games=["Opera Simulator"])
    assert r["kind"] == "app"


def test_teach_alias_with_no_steam_falls_back_to_apps(cfg: Path) -> None:
    # No games list and no Steam folder here: apps still work, games are refused politely.
    assert ts.teach_alias("fire fox", "firefox", cfg)["kind"] == "app"
    with pytest.raises(RequestError):
        ts.teach_alias("hd", "hades two", cfg)


# --- watcher and CLI

def test_watcher_notices_changes(cfg: Path) -> None:
    seen: list[int] = []
    w = ts.ConfigWatcher(lambda: seen.append(1), cfg)
    assert w.poll_once() is False
    ts.set_setting("wake.threshold", 0.43, cfg)
    assert w.poll_once() is True and seen == [1]
    assert w.poll_once() is False


def test_watcher_survives_a_failing_callback(cfg: Path) -> None:
    def bad() -> None:
        raise RuntimeError("x")

    w = ts.ConfigWatcher(bad, cfg)
    cfg.write_text(cfg.read_text(encoding="utf-8") + "\n# hand edit\n")
    assert w.poll_once() is True


def test_watcher_thread_starts_and_stops(cfg: Path) -> None:
    w = ts.ConfigWatcher(lambda: None, cfg, interval=0.01)
    w.start()
    w.stop()


def test_cli(cfg: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert ts.cli("list", None, None, cfg) == 0
    assert "wake.threshold" in capsys.readouterr().out
    assert ts.cli("get", "wake.threshold", None, cfg) == 0
    assert capsys.readouterr().out.strip() == str(load_config(cfg).wake.threshold)
    assert ts.cli("set", "wake.threshold", "0.4", cfg) == 0
    assert "restart" in capsys.readouterr().out
    assert ts.cli("set", "wake.threshold", "9", cfg) == 1
    assert ts.cli("get", "spotify.client_id", None, cfg) == 1
    assert ts.cli("set", "wake.threshold", None, cfg) == 2
    assert ts.cli("teach", "x", None, cfg) == 2
    assert ts.cli("teach", "fire fox", "firefox", cfg) == 0


def test_apply_live_moves_only_the_changed_setting(cfg):
    live = load_config(cfg)
    replies = live.replies
    ts.set_setting("stt.model", "base.en", cfg)  # restart-only, stays pending
    ts.set_setting("replies.speed", 1.3, cfg)
    assert ts.apply_live(live, cfg, "replies.speed") == "replies"
    assert live.replies is replies and replies.speed == 1.3
    assert live.stt.model != "base.en"
    ts.set_setting("games.aliases", {"hd2": "Helldivers 2"}, cfg)
    assert ts.apply_live(live, cfg, "games.aliases") == "games"
    assert live.games["aliases"] == {"hd2": "Helldivers 2"}
    assert ts.apply_live(live, cfg, "startup.logon") is None


# ---- the settings page: groups, defaults, search words ----

def test_every_section_has_a_group_and_groups_keep_their_order() -> None:
    seen: list[str] = []
    for it in ts.SCHEMA:
        assert it.group == ts.SECTION_GROUP[it.section]
        if it.group not in seen:
            seen.append(it.group)
    assert seen == [g for g in ts.GROUPS if g in seen]
    assert set(ts.GROUPS) == set(seen), "a group with no settings"


def test_items_of_a_group_sit_together() -> None:
    """The page shows a group's items in schema order; a group split in two would read oddly."""
    order = [it.group for it in ts.SCHEMA]
    collapsed = [g for i, g in enumerate(order) if i == 0 or order[i - 1] != g]
    assert len(collapsed) == len(set(collapsed)), collapsed


def test_defaults_are_valid_values() -> None:
    for it in ts.SCHEMA:
        if it.default is ts.NO_DEFAULT:
            # maps are your own lists; mixer channels depend on your mixer; logon isn't in the file
            assert it.type == "map" or it.key == "startup.logon" or it.key.startswith("voicemeeter."), it.key
            continue
        assert ts.coerce(it, it.default) == it.default, it.key


def test_defaults_match_the_code(tmp_path: Path) -> None:
    """An empty config.toml gives exactly the defaults the page offers for Reset."""
    p = tmp_path / "config.toml"
    p.write_text("", encoding="utf-8")
    values = ts.get_settings(p)["values"]
    for it in ts.SCHEMA:
        if it.default is not ts.NO_DEFAULT and it.key != "startup.logon":
            assert values[it.key] == it.default, it.key


def test_reset_to_default_round_trips(cfg: Path) -> None:
    for key in ("wake.threshold", "replies.voices.kokoro", "ducking.targets", "spotify.music_volume", "steam.path"):
        it = ts.SCHEMA_BY_KEY[key]
        ts.set_setting(key, it.default, cfg)
        assert ts.get_settings(cfg)["values"][key] == it.default
    load_config(cfg)


def test_describe_has_labels_keywords_and_defaults() -> None:
    d = ts.SCHEMA_BY_KEY["stt.engine"].describe()
    assert d["choices"] == [{"value": "parakeet", "label": "Parakeet (fast)"}, {"value": "whisper", "label": "Whisper"}]
    assert d["default"] == "parakeet" and d["group"] == "Speech recognition"
    assert "transcribe" in d["keywords"]
    assert "default" not in ts.SCHEMA_BY_KEY["apps.programs"].describe()
    for it in ts.SCHEMA:
        if it.labels:
            assert len(it.labels) == len(it.choices), it.key
        assert it.words == it.words.strip() and "  " not in it.words, it.key


def test_schema_json_has_no_values_and_matches_the_ui_copy() -> None:
    import json

    data = ts.schema_json()
    assert set(data) == {"groups", "schema"}
    ui = DEFAULT_CONFIG_PATH.parent / "tile" / "ui" / "src" / "schema.json"
    assert json.loads(ui.read_text(encoding="utf-8")) == data, (
        "tile/ui/src/schema.json is out of date: run `uv run jarvis settings schema > tile/ui/src/schema.json`")


def test_an_odd_hand_edit_elsewhere_does_not_block_saving(cfg: Path) -> None:
    cfg.write_text(cfg.read_text(encoding="utf-8") + '\n[pc]\nsensors_url = "weird"\n', encoding="utf-8")
    ts.set_setting("wake.threshold", 0.42, cfg)
    assert ts.get_settings(cfg)["values"]["wake.threshold"] == 0.42


def test_get_settings_lists_groups(cfg: Path) -> None:
    assert ts.get_settings(cfg)["groups"] == list(ts.GROUPS)
