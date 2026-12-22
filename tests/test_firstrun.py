"""First-run setup: app catalog, wake test hint, the steps, and the page's API rules."""

from __future__ import annotations

import json
import shutil
import tomllib
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from jarvis.config import load_config
from jarvis.firstrun import catalog, setup
from jarvis.firstrun.server import SetupServer
from jarvis.firstrun.setup import Setup, SetupError, WakeTest, level_of

TEMPLATE = Path(__file__).resolve().parent.parent / "packaging" / "config.template.toml"

ENV = {"LOCALAPPDATA": r"C:\Users\x\AppData\Local", "APPDATA": r"C:\Users\x\AppData\Roaming",
       "ProgramFiles": r"C:\Program Files", "ProgramFiles(x86)": r"C:\Program Files (x86)"}


# ---------------------------------------------------------------------------
# catalog

def test_find_installed_offers_present_apps_and_windows_tools() -> None:
    present = {r"C:\Users\x\AppData\Local\Discord\Update.exe", r"C:\Program Files\Mozilla Firefox\firefox.exe"}
    found = {a.name: a for a in catalog.find_installed(ENV, exists=lambda p: p in present)}
    assert found["discord"].command.startswith('"%LOCALAPPDATA%\\Discord\\Update.exe"')  # keeps %VARS%
    assert found["discord"].process == "Discord.exe"
    assert "firefox" in found and "spotify" not in found and "steam" not in found
    assert {"task manager", "calculator", "notepad"} <= set(found)  # part of Windows


def test_find_installed_tries_each_place_in_order() -> None:
    present = {r"C:\Users\x\AppData\Local\Google\Chrome\Application\chrome.exe"}
    found = {a.name: a for a in catalog.find_installed(ENV, exists=lambda p: p in present)}
    assert "LOCALAPPDATA" in found["chrome"].command


def test_unknown_variable_is_never_treated_as_present() -> None:
    found = catalog.find_installed({}, exists=lambda p: True)
    assert all(a.kind == "tool" for a in found)  # nothing with an unexpanded %VAR% path


def test_merge_into_keeps_existing_apps_and_adds_details() -> None:
    chosen = [catalog.FoundApp("discord", '"x\\Update.exe" --processStart Discord.exe', "Discord.exe"),
              catalog.FoundApp("calculator", "calc.exe", "CalculatorApp.exe"),
              catalog.FoundApp("edge", '"edge.exe"', also=["microsoft edge", "browser"]),
              catalog.FoundApp("paint", "mspaint.exe")]
    merged = catalog.merge_into({"Calculator": "mine.exe", "browser": "firefox.exe"}, chosen)
    assert merged["Calculator"] == "mine.exe" and "calculator" not in merged  # already there: untouched
    assert merged["discord"] == {"open": '"x\\Update.exe" --processStart Discord.exe', "process": "Discord.exe"}
    assert merged["edge"] == {"open": '"edge.exe"', "also": ["microsoft edge"]}  # "browser" is taken
    assert merged["paint"] == "mspaint.exe"


def test_voicemeeter_edition() -> None:
    assert catalog.voicemeeter_edition(ENV, exists=lambda p: False, running={"voicemeeterpro.exe"}) == "banana"
    assert catalog.voicemeeter_edition(ENV, exists=lambda p: False, running={"voicemeeter8x64.exe"}) == "potato"
    vm = r"C:\Program Files (x86)\VB\Voicemeeter\voicemeeterpro.exe"
    assert catalog.voicemeeter_edition(ENV, exists=lambda p: p.replace("/", "\\") == vm, running=set()) == "installed"
    assert catalog.voicemeeter_edition(ENV, exists=lambda p: False, running={"discord.exe"}) == ""


# ---------------------------------------------------------------------------
# mic level and wake test

def test_level_of() -> None:
    assert level_of(np.zeros(1280, dtype=np.int16)) == 0.0
    loud = (np.sin(np.linspace(0, 200, 1280)) * 30000).astype(np.int16)
    quiet = (loud // 100).astype(np.int16)
    assert 0.9 < level_of(loud) <= 1.0
    assert 0.1 < level_of(quiet) < level_of(loud)


def _say(test: WakeTest, peak: float, woke: bool) -> None:
    test.add(peak / 2, False)
    test.add(peak, woke)
    for _ in range(WakeTest.GAP_FRAMES):
        test.add(0.0, False)


def test_wake_test_suggests_lower_sensitivity_when_it_missed_you() -> None:
    t = WakeTest(threshold=0.35)
    _say(t, 0.6, True)
    _say(t, 0.3, False)
    _say(t, 0.28, False)
    t.finish()
    assert t.heard == 1 and t.peaks == [0.6, 0.3, 0.28]
    assert t.suggestion() == 0.22  # 0.8 x the quietest of the best three


def test_wake_test_no_suggestion_when_it_heard_you() -> None:
    t = WakeTest(threshold=0.35)
    for _ in range(3):
        _say(t, 0.8, True)
    assert t.suggestion() is None
    nothing = WakeTest(threshold=0.35)
    assert nothing.suggestion() is None  # nothing said: no advice
    t2 = WakeTest(threshold=0.2)
    _say(t2, 0.1, False)
    _say(t2, 0.12, False)
    assert t2.suggestion() is None or t2.suggestion() < 0.2
    t3 = WakeTest(threshold=0.35)
    _say(t3, 0.05001 + 0.01, False)
    _say(t3, 0.07, False)
    assert t3.suggestion() == 0.15  # never below the floor


# ---------------------------------------------------------------------------
# the steps

class FakeCreds:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    def get(self, name: str) -> str | None:
        return self.store.get(name)

    def put(self, name: str, value: str) -> None:
        self.store[name] = value

    def delete(self, name: str) -> None:
        self.store.pop(name, None)


class FakeMic:
    def __init__(self, device: str, threshold: float, make_wake: Any = None) -> None:
        self.device, self.threshold, self.make_wake = device, threshold, make_wake
        self.level, self.error, self.test, self.last_poll, self.error_at = 0.5, "", None, 0.0, 0.0
        self.alive, self.stopped = True, False

    def stop(self) -> None:
        self.stopped = True
        self.alive = False


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    cfg = tmp_path / "config.toml"
    shutil.copyfile(TEMPLATE, cfg)
    launched: list[str] = []
    mics: list[FakeMic] = []
    creds = FakeCreds()

    def make_mic(device: str, threshold: float, make_wake: Any = None) -> FakeMic:
        mics.append(FakeMic(device, threshold, make_wake))
        return mics[-1]

    monkeypatch.setattr(catalog, "find_installed", lambda *a, **k: [
        catalog.FoundApp("discord", '"%LOCALAPPDATA%\\Discord\\Update.exe" --processStart Discord.exe', "Discord.exe"),
        catalog.FoundApp("calculator", "calc.exe", "CalculatorApp.exe", kind="tool"),
        catalog.FoundApp("edge", '"%ProgramFiles%\\Edge\\msedge.exe"', also=["microsoft edge"], kind="browser")])
    monkeypatch.setattr(catalog, "voicemeeter_edition", lambda *a, **k: "")
    from jarvis import startup

    monkeypatch.setattr(startup, "shortcut_path", lambda: tmp_path / "Jarvis.lnk")
    monkeypatch.setattr(startup, "install", lambda: (tmp_path / "Jarvis.lnk").write_text("") and 0)
    monkeypatch.setattr(startup, "remove", lambda: (tmp_path / "Jarvis.lnk").unlink(missing_ok=True) or 0)
    s = Setup(cfg, done_file=tmp_path / "state" / "setup.json", creds_module=creds,
              launcher=lambda: launched.append("run") or "started", mic_factory=make_mic)
    return {"setup": s, "cfg": cfg, "creds": creds, "launched": launched, "mics": mics, "tmp": tmp_path}


def test_state_reports_without_secrets(env: dict[str, Any]) -> None:
    env["creds"].put("anthropic_api_key", "sk-ant-secret")
    st = env["setup"].state()
    assert st["keys"]["anthropic_api_key"] is True and st["keys"]["spotify_client_id"] is False
    assert "sk-ant-secret" not in json.dumps(st)
    assert [a["name"] for a in st["apps"]] == ["discord", "calculator", "edge"]
    assert [a["added"] for a in st["apps"]] == [False, True, False]  # the template already has calculator
    assert st["done"] is False and st["mic"] == "" and st["voice"]["engine"] == "piper"


def test_name_and_mic_are_saved(env: dict[str, Any]) -> None:
    s = env["setup"]
    s.set_name("  Sam ")
    s.set_mic("USB Microphone")
    cfg = load_config(env["cfg"])
    assert cfg.user.name == "Sam" and cfg.audio.input_device == "USB Microphone"
    assert env["mics"][-1].device == "USB Microphone"
    assert s.level()["level"] == 0.5
    s.set_mic("Other")
    assert env["mics"][0].stopped  # only one mic open at a time


def test_add_apps_writes_a_config_that_loads(env: dict[str, Any]) -> None:
    r = env["setup"].add_apps(["discord", "edge", "calculator", "not-offered"])
    assert r == {"ok": True, "added": 2}
    raw = tomllib.loads(env["cfg"].read_text(encoding="utf-8"))
    assert raw["apps"]["discord"]["process"] == "Discord.exe"
    assert raw["apps"]["edge"]["also"] == ["microsoft edge"]
    assert raw["apps"]["calculator"] == {"open": "calc.exe", "process": "CalculatorApp.exe"}  # unchanged
    load_config(env["cfg"])
    assert env["setup"].add_apps(["discord"]) == {"ok": True, "added": 0}


def test_keys(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    s, creds = env["setup"], env["creds"]
    with pytest.raises(SetupError):
        s.set_key("todoist_api_token", "x")
    with pytest.raises(SetupError):
        s.set_key("spotify_client_id", "has space")
    checked: list[str] = []
    monkeypatch.setattr(setup, "check_claude_key", lambda k: checked.append(k) or "")
    s.set_key("anthropic_api_key", " sk-ant-abc ")
    assert creds.store["anthropic_api_key"] == "sk-ant-abc" and checked == ["sk-ant-abc"]
    with pytest.raises(SetupError, match="Paste"):
        s.set_key("anthropic_api_key", "")  # an empty box never deletes a saved key
    assert creds.store["anthropic_api_key"] == "sk-ant-abc"


def test_bad_claude_key_is_not_saved(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(key: str) -> None:
        raise SetupError("Claude didn't accept that key.")

    monkeypatch.setattr(setup, "check_claude_key", refuse)
    with pytest.raises(SetupError):
        env["setup"].set_key("anthropic_api_key", "sk-ant-wrong")
    assert env["creds"].store == {}


def test_check_claude_key_maps_errors() -> None:
    class Err(Exception):
        def __init__(self, status: int | None) -> None:
            super().__init__("x")
            self.status_code = status

    def client(status: int | None):
        class Messages:
            def count_tokens(self, **kw: Any) -> None:
                if status != 200:
                    raise Err(status)

        class Client:
            messages = Messages()

        return lambda key: Client()

    assert setup.check_claude_key("k", client(200)) == ""
    with pytest.raises(SetupError, match="didn't accept"):
        setup.check_claude_key("k", client(401))
    with pytest.raises(SetupError, match="reach Claude"):
        setup.check_claude_key("k", client(None))
    assert "couldn't confirm" in setup.check_claude_key("k", client(529))  # busy: saved with a warning


def test_cloud_voice_needs_its_key(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    s = env["setup"]
    with pytest.raises(SetupError, match="key"):
        s.set_voice("elevenlabs")
    with pytest.raises(SetupError):
        s.set_voice("robot")
    from jarvis import tts

    monkeypatch.setattr(tts, "STATE_FILE", env["tmp"] / "voice.json")
    (env["tmp"] / "voice.json").write_text('{"engine": "kokoro", "voice": "x"}')
    env["creds"].put("elevenlabs_api_key", "el-key")
    s.set_voice("elevenlabs")
    assert load_config(env["cfg"]).replies.engine == "elevenlabs"
    assert not (env["tmp"] / "voice.json").exists()  # an older spoken choice would override the pick


def test_wake_test_runs_on_the_mic(env: dict[str, Any]) -> None:
    s = env["setup"]
    r = s.wake_test()
    assert r["running"] is True and env["mics"][-1].test is not None
    assert s.wake_status()["heard"] == 0


def test_mixer_and_finish(env: dict[str, Any]) -> None:
    s = env["setup"]
    s.set_mixer(True, True)
    cfg = load_config(env["cfg"])
    assert cfg.ducking.enabled and cfg.discord.mute_mic_while_listening
    before = len(env["mics"])
    s.set_threshold(0.22)
    assert load_config(env["cfg"]).wake.threshold == 0.22
    assert len(env["mics"]) == before + 1 and env["mics"][-1].threshold == 0.22  # re-test uses the new value
    r = s.finish(startup=True, start_now=True)
    assert r == {"ok": True, "jarvis": "started"} and env["launched"] == ["run"]
    assert (env["tmp"] / "Jarvis.lnk").exists()
    assert setup.is_done(env["tmp"] / "state" / "setup.json") and s.finished.is_set()


# ---------------------------------------------------------------------------
# the page's API

class Headers(dict):
    pass


def _server(env: dict[str, Any]) -> SetupServer:
    srv = SetupServer(env["setup"])
    srv._httpd = type("H", (), {"server_address": ("127.0.0.1", 5555)})()  # type: ignore[assignment]
    return srv


def _h(**extra: str) -> Headers:
    return Headers({"Host": "127.0.0.1:5555", **extra})


def test_api_requires_token_and_host(env: dict[str, Any]) -> None:
    srv = _server(env)
    assert srv.handle("GET", f"/{srv.token}/", _h(), b"")[0] == 200
    assert b"__SETUP_TOKEN__" not in srv.handle("GET", f"/{srv.token}/", _h(), b"")[1]
    assert srv.handle("GET", "/wrong/", _h(), b"")[0] == 404
    assert srv.handle("GET", f"/{srv.token}/", Headers({"Host": "evil.example:5555"}), b"")[0] == 404
    assert srv.handle("GET", f"/{srv.token}/api/nope", _h(), b"")[0] == 404


def test_api_changes_need_json_and_the_header(env: dict[str, Any]) -> None:
    srv = _server(env)
    url = f"/{srv.token}/api/name"
    body = json.dumps({"name": "Sam"}).encode()
    assert srv.handle("POST", url, _h(**{"Content-Type": "application/json"}), body)[0] == 403
    assert srv.handle("POST", url, _h(**{"X-Jarvis-Setup": "1", "Content-Type": "text/plain"}), body)[0] == 403
    code, out, _ = srv.handle("POST", url, _h(**{"X-Jarvis-Setup": "1", "Content-Type": "application/json"}), body)
    assert code == 200 and json.loads(out) == {"ok": True}
    assert load_config(env["cfg"]).user.name == "Sam"


def test_api_reports_plain_errors(env: dict[str, Any]) -> None:
    srv = _server(env)
    h = _h(**{"X-Jarvis-Setup": "1", "Content-Type": "application/json"})
    code, out, _ = srv.handle("POST", f"/{srv.token}/api/key", h, json.dumps({"name": "x", "value": "y"}).encode())
    assert code == 400 and json.loads(out)["error"] == "That key can't be set here."
    code, out, _ = srv.handle("POST", f"/{srv.token}/api/key", h, b"[1, 2]")
    assert code == 400


def test_open_link_only_opens_fixed_pages(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    import webbrowser

    opened: list[str] = []
    monkeypatch.setattr(webbrowser, "open", lambda url: opened.append(url))
    env["setup"].open_link("spotify")
    with pytest.raises(SetupError):
        env["setup"].open_link("https://evil.example")
    assert opened == ["https://developer.spotify.com/dashboard"]


def test_mic_session_reads_level_and_runs_the_wake_test() -> None:
    frames = [np.full(1280, 3000, dtype=np.int16)] * 40

    class Mic:
        def __init__(self) -> None:
            self.left = list(frames)

        def __enter__(self) -> Mic:
            return self

        def __exit__(self, *a: Any) -> None:
            pass

        def read(self, timeout: float = 1.0) -> np.ndarray:
            import queue
            import time

            if not self.left:
                time.sleep(0.01)
                raise queue.Empty
            return self.left.pop(0)

    class Wake:
        model_name = "hey_jarvis"
        n = 0

        def scores(self, frame: np.ndarray) -> dict[str, float]:
            self.n += 1
            return {"hey_jarvis": 0.9 if self.n == 3 else 0.0, "jarvis": 0.99}

        def step(self, scores: dict[str, float], frame: np.ndarray) -> object | None:
            return object() if scores["hey_jarvis"] > 0.5 else None

        def start_cooldown(self) -> None:
            pass

    from jarvis.firstrun.setup import MicSession

    m = MicSession("", 0.35, make_mic=lambda d: Mic(), make_wake=Wake)
    m.test = WakeTest(0.35, seconds=5.0)
    import time

    for _ in range(100):
        if m.test.heard:
            break
        time.sleep(0.01)
    m.stop()
    assert not m.alive
    assert m.test.heard == 1
    m.test.finish()
    assert m.test.peaks == [0.9]  # the main model's score, not the bare head's 0.99


def test_page_has_every_step_and_no_external_scripts() -> None:
    page = (Path(setup.__file__).with_name("page.html")).read_text(encoding="utf-8")
    for step in ("welcome", "mic", "wake", "apps", "voice", "accounts", "mixer", "done"):
        assert f'data-step="{step}"' in page
    assert "<script src" not in page and "innerHTML" not in page  # names from the PC go in as text only
    assert 'target="_blank"' not in page  # help links open in the normal browser (open_link)
