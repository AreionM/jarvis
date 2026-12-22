from pathlib import Path

import numpy as np
import pytest

from jarvis import voiceloop as vl
from jarvis.audio import FRAME_SAMPLES
from jarvis.commands import Outcome
from jarvis.config import DEFAULT_CONFIG_PATH, PROJECT_ROOT, load_config
from jarvis.replies import Reply, is_yes, plan
from jarvis.router import Call
from jarvis.startup import shortcut_spec
from jarvis.tools import Result, Toolbox
from jarvis.tools.apps import Apps
from jarvis.tools.media import Media
from jarvis.tools.voicemeeter import Voicemeeter
from jarvis.wake import Detection

from .fakes import FakeMixer

ROUTINE = Outcome("skip", "fast", reply="Next track.", ok=True, news=False)
NEWS = Outcome("what's playing", "fast", reply="Song by Artist.", ok=True, news=True)
FAILED = Outcome("x", "fast", reply="Voicemeeter isn't running.", ok=False, news=True)


@pytest.mark.parametrize(
    "mode, outcome, expected",
    [
        ("smart", ROUTINE, Reply(chime="ok")),
        ("smart", NEWS, Reply(speak="Song by Artist.", chime="ok")),
        ("smart", FAILED, Reply(speak="Voicemeeter isn't running.", chime="fail")),
        ("quiet", NEWS, Reply(chime="ok")),
        ("quiet", FAILED, Reply(chime="fail")),
        ("talkative", ROUTINE, Reply(speak="Next track.", chime="ok")),
        ("smart", Outcome("x", "asleep", ok=False), Reply()),
    ],
)
def test_reply_modes(mode, outcome, expected):
    assert plan(mode, outcome) == expected


def test_questions_are_spoken_even_in_quiet_mode():
    o = Outcome("close notepad", "claude", reply="Close notepad?", pending=Call("close_app", {"name": "notepad"}))
    assert plan("quiet", o).speak == "Close notepad?"


@pytest.mark.parametrize("text", ["Yes.", "yeah do it", "Sure", "go ahead", "okay"])
def test_yes(text):
    assert is_yes(text)


@pytest.mark.parametrize("text", ["no", "No, don't", "wait", "never mind", "", "what?", "yes no"])
def test_not_yes(text):
    assert not is_yes(text)


def test_startup_shortcut_runs_pythonw_from_the_project(monkeypatch):
    monkeypatch.setenv("APPDATA", r"C:\Users\me\AppData\Roaming")
    spec = shortcut_spec(Path(r"D:\Projects\Jarvis\.venv\Scripts\pythonw.exe"))
    assert spec["JARVIS_TARGET"].endswith("pythonw.exe")
    assert spec["JARVIS_ARGS"] == "-m jarvis run"
    assert Path(spec["JARVIS_DIR"]) == PROJECT_ROOT
    assert spec["JARVIS_LNK"].replace("\\", "/").endswith("Start Menu/Programs/Startup/Jarvis.lnk")


def test_config_has_phase_5_sections():
    cfg = load_config(DEFAULT_CONFIG_PATH)
    assert cfg.replies.voice == "en_GB-alan-medium"
    assert cfg.hotkeys.push_to_talk == "<ctrl>+<alt>+j"
    assert isinstance(cfg.discord.mute_mic_while_listening, bool)


# --- the voice loop, with fake mic, VAD and speech-to-text ---------------------


class FakeMic:
    def __init__(self):
        self.cleared = 0

    def read(self, timeout=2.0):
        return np.zeros(FRAME_SAMPLES, dtype=np.int16)

    def clear(self):
        self.cleared += 1


class FakeVAD:
    """Speech for 5 frames, then silence: every recording ends normally."""

    def __init__(self):
        self.n = 0

    def reset(self):
        self.n = 0

    def is_speech(self, frame):
        self.n += 1
        return self.n <= 5


class FakeSTT:
    def __init__(self, *texts):
        self.texts = list(texts)

    def transcribe(self, audio):
        return self.texts.pop(0), 0.1


class FakeSpeaker:
    interrupted = False

    def __init__(self):
        self.said = []

    def stop(self):
        pass

    def available(self):
        return True

    def say(self, text):
        self.said.append(text)
        return True


@pytest.fixture
def loop(monkeypatch):
    chimes = []
    monkeypatch.setattr(vl, "play_chime", chimes.append)
    cfg = load_config(DEFAULT_CONFIG_PATH)
    cfg.apps = {"notepad": "notepad.exe"}
    cfg.discord.mute_mic_while_listening = True
    loop = vl.VoiceLoop(cfg, out=lambda m: None)
    mixer = FakeMixer()
    closed = []
    loop.toolbox = Toolbox(
        cfg,
        voicemeeter=Voicemeeter(cfg.voicemeeter, mixer=mixer),
        media=Media(send=lambda vk: None),
        apps=Apps(cfg.apps, closer=lambda p: closed.append(p) or True),
    )
    loop.handler.toolbox = loop.toolbox
    loop.handler.commands = None
    loop.commands = type("NoLog", (), {"write": lambda self, **kw: None})()
    loop.vad = FakeVAD()
    loop.speaker = FakeSpeaker()
    loop.chimes, loop.mixer, loop.closed = chimes, mixer, closed
    return loop


def test_routine_command_chimes_and_mutes_discord_mic_only_while_recording(loop):
    loop.stt = FakeSTT("turn it down")
    loop._command(FakeMic(), Detection('hey_jarvis', 0.9, 0.9))
    assert loop.mixworker.flush(2)
    assert loop.mixer.values["Strip[3].Gain"] == -3.0
    assert loop.chimes == ["wake", "ok"] and loop.speaker.said == []
    assert loop.mixer.get("Strip[0].Mute") == 0.0  # back on when the recording ended


def test_mic_is_muted_while_recording(loop, monkeypatch):
    seen = []
    real = vl.record_command

    def recording(*args, **kw):
        loop.mixworker.flush(2)
        seen.append(loop.mixer.get("Strip[0].Mute"))
        return real(*args, **kw)

    monkeypatch.setattr(vl, "record_command", recording)
    loop.stt = FakeSTT("turn it down")
    loop._command(FakeMic(), Detection('hey_jarvis', 0.9, 0.9))
    assert loop.mixworker.flush(2)
    assert seen == [1.0] and loop.mixer.get("Strip[0].Mute") == 0.0


def test_mic_you_muted_stays_muted_after_a_command(loop):
    loop.mixer.set("Strip[0].Mute", 1.0)
    loop.stt = FakeSTT("turn it down")
    loop._command(FakeMic(), Detection('hey_jarvis', 0.9, 0.9))
    assert loop.mixworker.flush(2)
    assert loop.mixer.get("Strip[0].Mute") == 1.0


def test_no_discord_mute_when_off(loop):
    loop.cfg.discord.mute_mic_while_listening = False
    loop.stt = FakeSTT("turn it down")
    loop._command(FakeMic(), Detection('hey_jarvis', 0.9, 0.9))
    assert loop.mixworker.flush(2)
    assert not any(p == "Strip[0].Mute" for p, _ in loop.mixer.log)


def test_close_app_asks_and_closes_on_yes(loop):
    class Brainless:
        def decide(self, text, context="", run_tool=None):
            from jarvis.brain import Decision

            return Decision(calls=[Call("close_app", {"name": "notepad"})])

    loop.handler._brain = Brainless()
    loop.stt = FakeSTT("close notepad", "yes")
    loop._command(FakeMic(), Detection('hey_jarvis', 0.9, 0.9))
    assert loop.speaker.said[0] == "Close notepad?"
    assert loop.closed == ["notepad.exe"]


def test_close_app_declined(loop):
    class Brainless:
        def decide(self, text, context="", run_tool=None):
            from jarvis.brain import Decision

            return Decision(calls=[Call("close_app", {"name": "notepad"})])

    loop.handler._brain = Brainless()
    loop.stt = FakeSTT("close notepad", "no wait")
    loop._command(FakeMic(), Detection('hey_jarvis', 0.9, 0.9))
    assert loop.closed == [] and loop.speaker.said[-1] == "OK, leaving it."


def test_mute_listening_toggle_updates_state(loop):
    states = []
    loop.on_state = states.append
    loop.toggle_mute()
    loop.toggle_mute()
    assert states == ["muted", "listening"]


# --- "Jarvis" leaking into the command ------------------------------------------


def test_leading_wake_word_is_stripped(loop):
    loop.stt = FakeSTT("Jarvis, turn it down.")
    loop._command(FakeMic(), Detection('hey_jarvis', 0.9, 0.9))
    assert loop.mixer.values["Strip[3].Gain"] == -3.0


def test_only_the_wake_word_keeps_listening(loop):
    loop.stt = FakeSTT("Jarvis.", "turn it down")
    loop._command(FakeMic(), Detection('hey_jarvis', 0.9, 0.9))
    assert loop.mixworker.flush(2)
    assert loop.mixer.values["Strip[3].Gain"] == -3.0
    assert "Didn't catch that." not in loop.speaker.said


def test_relistens_only_once(loop):
    loop.stt = FakeSTT("Jarvis.", "Jarvis")
    loop._command(FakeMic(), Detection('hey_jarvis', 0.9, 0.9))
    assert loop.stt.texts == []
    assert loop.speaker.said == ["Didn't catch that."]


def test_muting_listening_mid_wake_gives_the_mic_back(loop):
    loop._early_mute = True
    loop._mute_mic(True)
    loop._undo_early_mute()
    assert loop.mixworker.flush(2)
    assert loop.mixer.get("Strip[0].Mute") == 0.0 and not loop._early_mute


def test_close_puts_mic_and_sound_back(loop):
    loop.mixworker.duck()
    loop._mute_mic(True)
    loop.mixworker.close()
    assert loop.mixer.get("Strip[0].Mute") == 0.0
    assert loop.mixer.get("Strip[3].Gain") == 0.0


def _events(loop):
    seen = []
    loop.on_event = lambda kind, **data: seen.append((kind, data))
    return seen


def test_quiet_mode_news_pops_up_on_the_tile(loop):
    seen = _events(loop)
    loop.toolbox.assistant.mode = "quiet"
    play = Call("play_music", {"query": "x"})
    loop.respond(Outcome("play x", "claude", results=[(play, Result(True, "Playing X by Y."))],
                         reply="Playing X by Y.", news=True))
    notices = [d for k, d in seen if k == "notice"]
    assert notices == [{"id": "cmd-1", "level": "spotify", "title": "Music", "text": "Playing X by Y.",
                        "sticky": False}]


def test_spoken_news_and_routine_commands_make_no_notice(loop):
    seen = _events(loop)
    loop.respond(NEWS)  # smart mode says it out loud
    loop.respond(ROUTINE)
    assert [k for k, _ in seen if k == "notice"] == []


def test_problems_always_pop_up(loop):
    seen = _events(loop)
    loop.respond(FAILED)
    notices = [d for k, d in seen if k == "notice"]
    assert notices[0]["level"] == "error" and notices[0]["text"] == "Voicemeeter isn't running."


def test_nothing_heard_makes_no_notice(loop):
    seen = _events(loop)
    loop.respond(Outcome("", "empty", reply="Didn't catch that.", ok=False, news=True))
    assert [k for k, _ in seen if k == "notice"] == []


def test_mic_levels_reach_the_tile_only_while_wanted(loop):
    seen = _events(loop)
    loop.stt = FakeSTT("turn it down", "turn it down")
    loop._command(FakeMic(), Detection('hey_jarvis', 0.9, 0.9))
    assert not [k for k, _ in seen if k == "level"]
    loop.levels_on = lambda: True
    loop.vad = FakeVAD()
    loop._command(FakeMic(), Detection('hey_jarvis', 0.9, 0.9))
    levels = [d["bands"] for k, d in seen if k == "level"]
    assert levels and all(len(b) == 12 for b in levels)


@pytest.mark.parametrize("text", ["Yeah.", "Mm-hmm.", "Oh.", "uh-huh", "yeah yeah", "Okay, so."])
def test_chatter_counts_as_nothing_heard(text):
    from jarvis.commands import is_empty, only_filler

    assert is_empty(text) and only_filler(text)


@pytest.mark.parametrize("text", ["yeah play the next song", "no more music", "skip", "pause"])
def test_real_commands_are_not_chatter(text):
    from jarvis.commands import is_empty

    assert not is_empty(text)


def test_chatter_after_a_wake_ends_quietly(loop):
    loop.stt = FakeSTT("Yeah.", "Mm-hmm.")
    loop._command(FakeMic(), Detection('hey_jarvis', 0.9, 0.9))
    assert loop.speaker.said == []


class Answerer:
    """Claude answers a question out loud, no tool."""

    def __init__(self):
        self.contexts = []

    def decide(self, text, context="", run_tool=None):
        from jarvis.brain import Decision

        self.contexts.append(context)
        return Decision(calls=[], reply=f"Answer to {text}")


def test_follow_up_after_a_spoken_answer_needs_no_wake_word(loop):
    loop.handler._brain = Answerer()
    loop.stt = FakeSTT("what day is it")
    loop._command(FakeMic(), Detection('hey_jarvis', 0.9, 0.9))
    assert loop._followup_ok and loop.speaker.said == ["Answer to what day is it"]
    loop.stt = FakeSTT("and tomorrow")
    loop.chimes.clear()
    loop._command(FakeMic(), None, followup=True)
    assert loop.speaker.said[-1] == "Answer to and tomorrow" and "wake" not in loop.chimes
    # the second request carried the first exchange
    assert 'The user said "what day is it"' in loop.handler._brain.contexts[1]


def test_no_follow_up_after_an_action_or_when_off(loop):
    loop.stt = FakeSTT("turn it down")
    loop._command(FakeMic(), Detection('hey_jarvis', 0.9, 0.9))
    assert not loop._followup_ok  # a fast-path action
    loop.handler._brain = Answerer()
    loop.cfg.followup.enabled = False
    loop.stt = FakeSTT("what day is it")
    loop._command(FakeMic(), Detection('hey_jarvis', 0.9, 0.9))
    assert not loop._followup_ok


def test_silence_or_chatter_after_an_answer_is_ignored(loop):
    loop.handler._brain = Answerer()
    loop.stt = FakeSTT("Yeah.")
    loop._command(FakeMic(), None, followup=True)
    assert loop.speaker.said == [] and not loop._followup_ok


def test_follow_up_goes_to_claude_only_and_needs_two_words(loop):
    loop.handler._brain = Answerer()
    loop.stt = FakeSTT("skip")
    loop._command(FakeMic(), None, followup=True)
    assert loop.speaker.said == [] and loop.chimes == []  # one word: ignored, no skip
    loop.stt = FakeSTT("skip the song")
    loop._command(FakeMic(), None, followup=True)
    assert loop.speaker.said == ["Answer to skip the song"]  # Claude, never the fast path


def test_follow_up_state_events(loop):
    states = []
    loop.on_state = lambda s, **kw: states.append((s, kw))
    loop.handler._brain = Answerer()
    loop.stt = FakeSTT("and tomorrow too")
    loop._command(FakeMic(), None, followup=2)
    kinds = [s for s, _ in states]
    assert kinds[0] == "followup" and "working" in kinds
    assert states[0][1] == {"window_s": 6.0, "turn": 2, "max_turns": 3}


def test_no_follow_up_window_while_muted_or_asleep(loop):
    states = []
    loop.on_state = lambda s, **kw: states.append(s)
    loop.listening_muted = True
    loop._command(FakeMic(), None, followup=1)
    loop.listening_muted = False
    loop.toolbox.assistant.asleep = True
    loop._command(FakeMic(), None, followup=1)
    assert states == []
