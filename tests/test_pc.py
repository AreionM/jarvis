import pytest

from jarvis.router import fast_path
from jarvis.tools.base import ToolError
from jarvis.tools.pc import Pc, pick_temp


class Game:
    name = "Helldivers 2"


def pc(**kw):
    ran = []
    kw.setdefault("run", ran.append)
    kw.setdefault("alt_tab", lambda: ran.append("alt-tab"))
    return Pc(**kw), ran


@pytest.mark.parametrize("action,cmd", [
    ("lock", "LockWorkStation"), ("sleep", "SetSuspendState"),
])
def test_lock_and_sleep_run_at_once(action, cmd):
    p, ran = pc()
    assert p(action).ok
    assert cmd in " ".join(ran[0])


@pytest.mark.parametrize("action,flag", [("shutdown", "/s"), ("restart", "/r")])
def test_shutdown_and_restart_ask_first(action, flag):
    p, ran = pc()
    r = p(action)
    assert r.needs_confirmation and not ran
    assert p(action, confirmed=True).ok
    assert ran == [["shutdown", flag, "/t", "5"]]


def test_switch_window():
    p, ran = pc()
    p("switch_window")
    assert ran == ["alt-tab"]


def test_quit_game_asks_then_closes_without_force():
    p, ran = pc(running_game=lambda: Game(), processes=lambda d: [(10, "a.exe"), (11, "b.exe")])
    r = p("quit_game")
    assert r.needs_confirmation and "Helldivers 2" in r.message and not ran
    p("quit_game", confirmed=True)
    assert ran == [["taskkill", "/PID", "10"], ["taskkill", "/PID", "11"]]
    assert all("/F" not in c for c in ran)


def test_quit_game_when_none_running():
    p, ran = pc(running_game=lambda: None, processes=lambda d: [(1, "wallpaper.exe")])
    r = p("quit_game")
    assert "No game" in r.message and not r.needs_confirmation and not ran


TREE = {"Text": "Sensor", "Children": [{"Text": "PC", "Children": [
    {"Text": "AMD Ryzen 7 5700X", "Children": [{"Text": "Temperatures", "Children": [
        {"Text": "Core (Tctl/Tdie)", "Value": "61.5 °C", "Children": []}]}]},
    {"Text": "AMD Radeon RX 9060 XT", "Children": [{"Text": "Temperatures", "Children": [
        {"Text": "GPU Hot Spot", "Value": "70.0 °C", "Children": []},
        {"Text": "GPU Core", "Value": "58,0 °C", "Children": []}]}]},
]}]}


def test_pick_temp():
    assert pick_temp(TREE, "gpu") == ("GPU Core", 58.0)
    assert pick_temp(TREE, "cpu") == ("Core (Tctl/Tdie)", 61.5)
    assert pick_temp({"Text": "x", "Children": []}, "gpu") is None


def test_temp_speaks_and_explains_when_monitor_is_off():
    class Http:
        def __init__(self, tree): self.tree = tree
        def get(self, url):
            if self.tree is None:
                import httpx
                raise httpx.ConnectError("no")
            return type("R", (), {"json": lambda s: self.tree})()

    p, _ = pc(http=Http(TREE))
    assert p("gpu_temp").message == "The GPU is at 58 degrees."
    off, _ = pc(http=Http(None))
    with pytest.raises(ToolError, match="LibreHardwareMonitor"):
        off("gpu_temp")


@pytest.mark.parametrize("text,action", [
    ("lock my PC", "lock"), ("lock the computer", "lock"), ("put the pc to sleep", "sleep"),
    ("shut down my computer", "shutdown"), ("restart the pc", "restart"), ("switch window", "switch_window"),
    ("quit the game", "quit_game"), ("what's my GPU temp", "gpu_temp"), ("how hot is the CPU", "cpu_temp"),
])
def test_fast_path(text, action):
    c = fast_path(text)
    assert c and c.name == "pc" and c.args == {"action": action}
