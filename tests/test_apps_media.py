import pytest

from jarvis.tools.apps import Apps, parse_apps, split_command
from jarvis.tools.assistant import AssistantState
from jarvis.tools.base import ToolError
from jarvis.tools.media import VK, Media


def test_media_keys():
    sent = []
    m = Media(send=sent.append)
    m("next")
    m("previous")
    m("pause")
    assert sent == [VK["next"], VK["previous"], VK["play_pause"]]


def test_play_pause_only_toggles_when_state_differs():
    sent = []
    m = Media(send=sent.append, is_playing=lambda: True)
    assert m("play").message == "Already playing"
    assert m("pause").message == "Paused"
    assert sent == [VK["play_pause"]]


def test_spotify_errors_dont_block_media_keys():
    sent = []

    def broken():
        raise RuntimeError("offline")

    Media(send=sent.append, is_playing=broken)("play")
    assert sent == [VK["play_pause"]]


def test_split_command_windows_style(monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", "C:\\Users\\me\\AppData\\Local")
    assert split_command('"%LOCALAPPDATA%\\Discord\\Update.exe" --processStart Discord.exe') == [
        "C:\\Users\\me\\AppData\\Local\\Discord\\Update.exe",
        "--processStart",
        "Discord.exe",
    ]


def test_parse_apps_process_names():
    apps = parse_apps(
        {
            "Notepad": "notepad.exe",
            "discord": {"open": "Update.exe --processStart Discord.exe", "process": "Discord.exe"},
            "steam": "steam://open/main",
        }
    )
    assert apps["notepad"].process == "notepad.exe"
    assert apps["discord"].process == "Discord.exe"
    assert apps["steam"].process == ""
    with pytest.raises(ValueError):
        parse_apps({"x": {"run": "y"}})


def make_apps():
    spawned, opened, closed = [], [], []
    apps = Apps(
        {"notepad": "notepad.exe", "steam": "steam://open/main"},
        spawn=spawned.append,
        opener=opened.append,
        closer=lambda p: closed.append(p) or True,
    )
    return apps, spawned, opened, closed


def test_open_only_whitelisted_apps():
    apps, spawned, opened, _ = make_apps()
    apps.open("note pad")
    apps.open("steam")
    assert spawned == [["notepad.exe"]] and opened == ["steam://open/main"]
    with pytest.raises(ToolError, match="isn't in my list"):
        apps.open("powershell")


def test_close_needs_confirmation_first():
    apps, _, _, closed = make_apps()
    r = apps.close("notepad")
    assert r.needs_confirmation and r.message == "Close notepad?" and closed == []
    assert apps.close("notepad", confirmed=True).message == "Closing notepad"
    assert closed == ["notepad.exe"]


def test_assistant_state():
    s = AssistantState()
    s("sleep")
    assert s.asleep
    s("wake")
    s("quiet")
    assert not s.asleep and s.mode == "quiet"


def test_nicknames_find_the_app():
    opened = []
    apps = Apps(
        {"hwinfo": {"open": "C:/Tools/HWiNFO64.EXE", "also": ["hardware monitor", "Temps"]}, "notepad": "notepad.exe"},
        spawn=opened.append,
    )
    assert apps.find("hardware monitor").name == "hwinfo"
    assert apps.find("temps").process == "HWiNFO64.EXE"
    assert apps.find("notepad").name == "notepad"
    with pytest.raises(ValueError):
        parse_apps({"x": {"open": "x.exe", "also": [3]}})


def test_nicknames_are_told_to_claude():
    from jarvis.config import DEFAULT_CONFIG_PATH, load_config
    from jarvis.tools import Toolbox

    cfg = load_config(DEFAULT_CONFIG_PATH)
    cfg.apps = {"hwinfo": {"open": "HWiNFO64.EXE", "also": ["hardware monitor"]}}
    open_app = next(d for d in Toolbox(cfg).definitions() if d["name"] == "open_app")
    assert "hardware monitor = hwinfo" in open_app["description"]
    assert open_app["input_schema"]["properties"]["name"]["enum"] == ["hwinfo"]
