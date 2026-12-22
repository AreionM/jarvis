import pytest

from jarvis.commands import CommandHandler
from jarvis.offline import exact_intent
from jarvis.router import Call

from .test_hardening import Offline, box  # noqa: F401


@pytest.mark.parametrize(
    "text, call",
    [
        ("open discord", Call("open_app", {"name": "discord"})),
        ("launch Discord please", Call("open_app", {"name": "discord"})),
        ("close discord", Call("close_app", {"name": "discord"})),
        ("launch hades", Call("launch_game", {"name": "Hades"})),
        ("fire up helldivers 2", Call("launch_game", {"name": "HELLDIVERS™ 2"})),
        ("start hd2", Call("launch_game", {"name": "HELLDIVERS™ 2"})),
        # Not exact: left for Claude
        ("launch hell divers", None),
        ("launch deep rock", None),
        ("play hades", None),  # music is more likely
        ("open the settings", None),
        ("skip this song", None),
    ],
)
def test_exact_intent(box, text, call):  # noqa: F811
    assert exact_intent(text, box) == call


def test_exact_open_skips_claude(box):  # noqa: F811
    # The brain would raise if called.
    o = CommandHandler(box, brain=Offline()).handle("launch hades")
    assert o.route == "fast" and o.ok and box.opened == ["steam://rungameid/1145360"]


def test_exact_not_used_while_asleep(box):  # noqa: F811
    box.assistant.asleep = True
    o = CommandHandler(box, brain=Offline()).handle("launch hades")
    assert o.route == "asleep" and box.opened == []


def test_tick_only_when_claude_is_called(box):  # noqa: F811
    from jarvis.brain import Decision

    ticks = []
    brain = type("B", (), {"decide": lambda self, t, context="", run_tool=None: Decision(calls=[], reply="Hi.")})()
    h = CommandHandler(box, brain=brain, on_thinking=lambda: ticks.append(1))
    h.process("launch hades")  # exact: no Claude
    h.process("skip")  # fast path
    assert ticks == []
    h.process("tell me a joke")
    assert ticks == [1]


def test_tick_failure_does_not_break_command(box):  # noqa: F811
    from jarvis.brain import Decision

    def boom():
        raise RuntimeError("no audio")

    brain = type("B", (), {"decide": lambda self, t, context="", run_tool=None: Decision(calls=[], reply="Hi.")})()
    assert CommandHandler(box, brain=brain, on_thinking=boom).process("tell me a joke").reply == "Hi."
