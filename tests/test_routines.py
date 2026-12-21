import pytest

from jarvis.commands import CommandHandler
from jarvis.config import DEFAULT_CONFIG_PATH, load_config
from jarvis.routines import find_routine, parse_routines
from jarvis.tools import Toolbox
from jarvis.tools.apps import Apps
from jarvis.tools.media import Media
from jarvis.tools.pc import Pc

RAW = {
    "game time": [{"tool": "open_app", "name": "notepad"}, {"tool": "media", "action": "pause"}],
    "Goodnight": [{"tool": "media", "action": "pause"}, {"tool": "pc", "action": "shutdown"}],
    "run tests": [{"tool": "media", "action": "pause"}],
}


def handler(raw=RAW):
    cfg = load_config(DEFAULT_CONFIG_PATH)
    cfg.apps = {"notepad": "notepad.exe"}
    cfg.routines = raw
    opened, keys, ran = [], [], []
    box = Toolbox(cfg, apps=Apps(cfg.apps, spawn=opened.append, closer=lambda p: True),
                  media=Media(send=keys.append), pc=Pc(run=ran.append))
    return CommandHandler(box, brain=None), opened, keys, ran


@pytest.mark.parametrize("text", ["game time", "Game time.", "run game time", "start the game time routine",
                                  "game time mode", "Activate my game time please"])
def test_phrases_find_the_routine(text):
    assert find_routine(text, parse_routines(RAW)).name == "game time"


def test_other_phrases_are_not_routines():
    r = parse_routines(RAW)
    assert find_routine("game time later maybe", r) is None and find_routine("", r) is None


def test_routine_runs_steps_in_order():
    h, opened, keys, _ = handler()
    o = h.process("run game time")
    assert o.route == "routine" and o.ok
    assert opened and keys  # app opened, then pause key
    assert [c.name for c, _ in o.results] == ["open_app", "media"]


def test_confirmation_step_stops_the_routine():
    h, _, keys, ran = handler()
    o = h.process("goodnight")
    assert o.pending and o.pending.args == {"action": "shutdown", "confirmed": True}
    assert len(o.results) == 2 and not ran  # asked, nothing shut down yet


def test_bad_routines_are_plain_errors():
    mid = [{"tool": "pc", "action": "shutdown"}, {"tool": "media", "action": "pause"}]
    for bad in ({"x": []}, {"x": [{"name": "a"}]}, {"x": "open"}, {"x": mid}, {"A b": mid[1:], "a-b": mid[1:]}):
        with pytest.raises(ValueError):
            parse_routines(bad)


def test_exact_name_wins_over_prefix_and_failed_step_stops():
    assert find_routine("run tests", parse_routines(RAW)).name == "run tests"
    h, opened, keys, _ = handler({"x": [{"tool": "open_app", "name": "nope"}, {"tool": "media", "action": "pause"}]})
    o = h.process("x")
    assert not o.ok and len(o.results) == 1 and not keys
