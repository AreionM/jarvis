import queue

import pytest

from jarvis import voiceloop as vl
from jarvis.brain import BrainError
from jarvis.commands import CommandHandler
from jarvis.config import DEFAULT_CONFIG_PATH, load_config
from jarvis.offline import local_intent
from jarvis.router import Call
from jarvis.tools import Toolbox
from jarvis.tools.apps import Apps
from jarvis.tools.media import Media
from jarvis.tools.steam import Game, Steam
from jarvis.tools.voicemeeter import Voicemeeter
from jarvis.tune import advise_wake, find_mishears

from .fakes import FakeMixer


class FakeSteam(Steam):
    def __init__(self, games, opened):
        self.steam_dir = "fake"
        self.aliases = {"hd2": "Helldivers 2"}
        self._open = opened.append
        self._games = games

    def games(self, refresh=False):
        return self._games


GAMES = [Game("553850", "HELLDIVERS™ 2", 300), Game("548430", "Deep Rock Galactic", 100),
         Game("1145360", "Hades", 200)]


class Offline:
    def decide(self, text, context="", run_tool=None):
        raise BrainError("I can't reach Claude right now.")


@pytest.fixture
def box():
    cfg = load_config(DEFAULT_CONFIG_PATH)
    cfg.apps = {"discord": {"open": "Update.exe", "process": "Discord.exe"}}
    opened = []
    b = Toolbox(cfg, steam=FakeSteam(GAMES, opened), media=Media(send=lambda vk: None),
                voicemeeter=Voicemeeter(cfg.voicemeeter, mixer=FakeMixer()),
                apps=Apps(cfg.apps, spawn=lambda a: None, closer=lambda p: True))
    b.opened = opened
    return b


@pytest.mark.parametrize(
    "text, call",
    [
        ("launch hell divers two", Call("launch_game", {"name": "HELLDIVERS™ 2"})),
        ("fire up deep rock", Call("launch_game", {"name": "Deep Rock Galactic"})),
        ("let's play hades", Call("launch_game", {"name": "Hades"})),
        ("open discord", Call("open_app", {"name": "discord"})),
        ("close discord", Call("close_app", {"name": "discord"})),
        ("play my gym playlist", Call("play_playlist", {"name": "gym", "shuffle": True})),
        ("launch minecraft", None),
        ("what's the weather", None),
    ],
)
def test_local_intents(box, text, call):
    assert local_intent(text, box) == call


def test_offline_still_launches_games(box):
    o = CommandHandler(box, brain=Offline()).handle("start helldivers")
    assert o.route == "offline" and o.ok and box.opened == ["steam://rungameid/553850"]


def test_offline_fast_path_never_calls_claude(box):
    o = CommandHandler(box, brain=Offline()).handle("turn it down a lot")
    assert o.route == "fast" and o.ok


def test_offline_unknown_command_says_why(box):
    o = CommandHandler(box, brain=Offline()).handle("tell me a joke")
    assert o.route == "error" and o.reply == "I can't reach Claude right now."


@pytest.mark.parametrize("text", ["Thank you.", "you", " ", "Thanks for watching!"])
def test_whisper_hallucinations_count_as_nothing(box, text):
    o = CommandHandler(box, brain=Offline()).handle(text)
    assert o.route == "empty" and o.reply == "Didn't catch that."


def test_vocabulary_recent_games_first_without_symbols(box):
    assert box.steam.vocabulary(2) == ["HELLDIVERS 2", "Hades"]


def entry(score, **kw):
    return {"wake_score": score, **kw}


def test_wake_advice_between_false_and_real():
    real = [entry(s, route="fast", tools=[{"tool": "media"}]) for s in (0.8, 0.85, 0.9, 0.92, 0.95, 0.97)]
    false = [entry(s, outcome="no_speech") for s in (0.52, 0.55, 0.6)]
    advice = advise_wake(real + false + [{"typed": True, "route": "fast", "tools": [{}]}], current=0.5)
    assert advice.suggested == pytest.approx(0.7, abs=0.01)
    assert len(advice.real) == 6 and len(advice.false) == 3


def test_wake_advice_needs_history():
    assert advise_wake([], 0.5).suggested is None


def test_mishears_suggest_aliases():
    log = [
        {"tools": [{"tool": "launch_game", "ok": False, "args": {"name": "hell drivers"}, "result": "x"}]},
        {"tools": [{"tool": "launch_game", "ok": False, "args": {"name": "Hell Drivers"}, "result": "x"}]},
        {"tools": [{"tool": "launch_game", "ok": True, "args": {"name": "hades"}}]},
    ]
    found = find_mishears(log, [g.name for g in GAMES])
    assert len(found) == 1 and found[0].count == 2 and found[0].guess == "HELLDIVERS™ 2"


def test_lost_mic_is_reopened(monkeypatch):
    cfg = load_config(DEFAULT_CONFIG_PATH)
    loop = vl.VoiceLoop(cfg, out=lambda m: None)
    loop.load = lambda: None
    said = []
    loop.speaker = type("S", (), {"say": lambda self, t: said.append(t) or True, "available": lambda self: True})()
    monkeypatch.setattr(vl, "play_chime", lambda k: None)
    opens = []

    class DeadMic:
        device = None
        dropped_frames = 0

        def __init__(self, name):
            opens.append(name)
            if len(opens) == 1:
                raise OSError("device unavailable")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def read(self, timeout=2.0):
            raise queue.Empty

    monkeypatch.setattr(vl, "MicStream", DeadMic)
    waits = []

    def fake_wait(t):
        waits.append(t)
        if len(waits) >= 2:
            loop.stop.set()
        return loop.stop.is_set()

    loop.stop.wait = fake_wait
    states = []
    loop.on_state = states.append
    loop.run()
    assert len(opens) == 2  # failed open, then a mic that went silent
    assert said[0] == "I lost the microphone. I'll keep trying."
    assert said[1] == "Microphone is back."
    assert waits == [2.0, 2.0] and states[-1] == "stopped" and "error" in states
