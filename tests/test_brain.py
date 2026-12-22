from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from jarvis.brain import MODEL, Brain, BrainError
from jarvis.commandlog import CommandLog
from jarvis.commands import CommandHandler
from jarvis.config import DEFAULT_CONFIG_PATH, load_config
from jarvis.router import Call
from jarvis.tools import Toolbox
from jarvis.tools.media import Media
from jarvis.tools.steam import Steam
from jarvis.tools.voicemeeter import Voicemeeter

from .fakes import FakeMixer


def tool_use(name, args):
    return SimpleNamespace(type="tool_use", name=name, input=args, id="t1")


def text(t):
    return SimpleNamespace(type="text", text=t)


class FakeClient:
    def __init__(self, *content, error=None, stop_reason="tool_use"):
        self.content, self.error, self.stop_reason = list(content), error, stop_reason
        self.requests = []
        self.messages = self

    def create(self, **kw):
        self.requests.append(kw)
        if self.error:
            raise self.error
        usage = SimpleNamespace(input_tokens=40, output_tokens=12, cache_read_input_tokens=900,
                                cache_creation_input_tokens=0)
        return SimpleNamespace(content=self.content, stop_reason=self.stop_reason, usage=usage)


def make_box(tmp_path_factory=None):
    cfg = load_config(DEFAULT_CONFIG_PATH)
    # An empty Steam folder: tests must never see (or launch) the real library.
    no_steam = Steam("/nonexistent-steam-for-tests", opener=lambda uri: pytest.fail("tried to launch " + uri))
    return Toolbox(cfg, voicemeeter=Voicemeeter(cfg.voicemeeter, mixer=FakeMixer()),
                   media=Media(send=lambda vk: None), steam=no_steam)


def brain_with(client, box=None):
    box = box or make_box()
    return Brain(box.definitions(), ["HELLDIVERS™ 2", "Deep Rock Galactic"], client=client)


def test_request_shape_uses_haiku_caching_and_only_our_tools():
    client = FakeClient(tool_use("launch_game", {"name": "Helldivers 2"}))
    brain = brain_with(client)
    d = brain.decide("fire up hell divers")
    assert d.calls == [Call("launch_game", {"name": "Helldivers 2"})]
    req = client.requests[0]
    assert req["model"] == MODEL == "claude-haiku-5-5"
    assert req["tools"][-1]["cache_control"] == {"type": "ephemeral"}
    assert req["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "HELLDIVERS™ 2" in req["system"][0]["text"]
    assert req["messages"] == [{"role": "user", "content": "fire up hell divers"}]
    assert req["tool_choice"] == {"type": "auto"}
    assert "confirmed" not in str(next(t for t in req["tools"] if t["name"] == "mute"))
    assert d.usage["cache_read_input_tokens"] == 900


def test_text_only_reply():
    d = brain_with(FakeClient(text("I can't order pizza."), stop_reason="end_turn")).decide("order a pizza")
    assert d.calls == [] and d.reply == "I can't order pizza."


def test_connection_error_is_spoken():
    err = anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages"))
    with pytest.raises(BrainError, match="can't reach Claude"):
        brain_with(FakeClient(error=err)).decide("x")


def test_handler_prefers_fast_path_and_logs(tmp_path):
    client = FakeClient()
    box = make_box()
    log = CommandLog(tmp_path / "c.jsonl")
    h = CommandHandler(box, brain=brain_with(client, box), commands=log)
    o = h.handle("turn it down")
    assert o.route == "fast" and o.ok and client.requests == []
    assert o.reply == "PC audio at -3 dB."
    assert '"route": "fast"' in (tmp_path / "c.jsonl").read_text(encoding="utf-8")


def test_handler_runs_claude_calls_in_order():
    client = FakeClient(tool_use("mute", {"target": "mic", "on": True}),
                        tool_use("set_volume", {"target": "pc_audio", "mode": "change", "db": -10}))
    box = make_box()
    o = CommandHandler(box, brain=brain_with(client, box)).handle("kill my mic and turn the game way down")
    assert o.route == "claude" and o.ok
    assert [c.name for c, _ in o.results] == ["mute", "set_volume"]
    assert o.reply == "Mic muted. PC audio at -10 dB."


def test_asleep_ignores_everything_but_wake():
    client = FakeClient(tool_use("media", {"action": "next"}))
    box = make_box()
    h = CommandHandler(box, brain=brain_with(client, box))
    h.handle("go to sleep")
    assert h.handle("skip").route == "asleep"
    assert h.handle("launch helldivers").route == "asleep" and client.requests == []
    assert h.handle("wake up").ok and not box.assistant.asleep


def test_close_app_waits_for_confirmation():
    cfg = load_config(DEFAULT_CONFIG_PATH)
    cfg.apps = {"notepad": "notepad.exe"}
    from jarvis.tools.apps import Apps

    closed = []
    box = Toolbox(cfg, apps=Apps(cfg.apps, closer=lambda p: closed.append(p) or True))
    client = FakeClient(tool_use("close_app", {"name": "notepad"}))
    o = CommandHandler(box, brain=brain_with(client, box)).handle("close notepad")
    assert o.pending == Call("close_app", {"name": "notepad", "confirmed": True}) and closed == []


def test_brain_failure_becomes_reply():
    class Broken:
        def decide(self, t, context="", run_tool=None):
            raise BrainError("My Claude key isn't set. Run jarvis keys.")

    o = CommandHandler(make_box(), brain=Broken()).handle("launch helldivers")
    assert o.route == "error" and not o.ok and "key isn't set" in o.reply


# --- warming the connection ahead of a command ---------------------------------


class CountingClient(FakeClient):
    def __init__(self, fail=False):
        super().__init__()
        self.counts, self.fail = [], fail

    def count_tokens(self, **kw):
        if self.fail:
            raise RuntimeError("offline")
        self.counts.append(kw)
        return SimpleNamespace(input_tokens=2500)


def test_warm_counts_tokens_with_the_real_prompt():
    client = CountingClient()
    brain = brain_with(client)
    assert brain.warm() and brain.last_contact > 0
    kw = client.counts[0]
    assert kw["system"] == brain.system and kw["tools"] == brain.tools and kw["model"] == brain.model
    assert client.requests == []  # nothing billed


def test_warm_never_raises():
    assert brain_with(CountingClient(fail=True)).warm() is False


def test_handler_warms_in_background_and_skips_when_fresh():
    import time

    client = CountingClient()
    handler = CommandHandler(make_box(), brain=brain_with(client))
    handler.warm_brain()
    for _ in range(100):
        if client.counts:
            break
        time.sleep(0.01)
    assert len(client.counts) == 1
    time.sleep(0.05)
    handler.warm_brain(if_idle_s=60)  # just reached Claude: nothing to do
    time.sleep(0.05)
    assert len(client.counts) == 1


def test_model_cannot_pass_confirmed():
    client = FakeClient(tool_use("pc", {"action": "shutdown", "confirmed": True}))
    d = brain_with(client).decide("shut down")
    assert d.calls == [Call("pc", {"action": "shutdown"})]


def test_system_prompt_uses_the_configured_name_or_none() -> None:
    from jarvis.brain import system_prompt

    assert "Sam's Windows gaming PC" in system_prompt("Sam")
    assert "something Sam told you" in system_prompt("  Sam ")
    plain = system_prompt("")
    assert "the user's Windows gaming PC" in plain and "{" not in plain
