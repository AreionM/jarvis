"""Interrupting Jarvis while he talks: stop words, "Jarvis ..." over a reply, cutting speech short."""

import queue
import threading
import time

import numpy as np
import pytest

from jarvis.bargein import BargeIn, ends_with_stop, is_stop_phrase
from jarvis.wake import Detection

from .test_voicecache import FakePlayer, StreamingEngine, speaker

FRAME = np.zeros(1280, dtype=np.int16)


@pytest.mark.parametrize("text", ["stop", "Stop.", "Jarvis, stop", "hey Jarvis stop talking", "shut up", "okay stop it",
                                  "That's enough", "quiet", "stop please"])
def test_stop_phrases(text):
    assert is_stop_phrase(text)


@pytest.mark.parametrize("text", ["stop the music", "play stop and stare", "pause", "what's the weather", "", "skip"])
def test_not_stop_phrases(text):
    assert not is_stop_phrase(text)


def test_ends_with_stop_finds_it_at_the_end_of_a_window():
    assert ends_with_stop("the weather today is stop") == "stop"
    assert ends_with_stop("Stop.") == "stop"
    assert ends_with_stop("and then shut up") == "shut up"
    assert ends_with_stop("stop talking") == "stop talking"


def test_ends_with_stop_ignores_his_own_words_and_other_text():
    assert ends_with_stop("the bus stop", "The bus stop is two blocks away") is None
    assert ends_with_stop("stop the music") is None
    assert ends_with_stop("nothing here") is None


class FakeMic:
    def __init__(self, frames=()):
        self.q = queue.Queue()
        for f in frames:
            self.q.put(f)
        self.unread_frames = []
        self.cleared = False

    def read(self, timeout=2.0):
        return self.q.get(timeout=timeout)

    def unread(self, frames):
        self.unread_frames = list(frames)


class FakeWake:
    def __init__(self, fire_on=None):
        self.n, self.fire_on = 0, fire_on

    def reset(self): ...

    def detect(self, frame):
        self.n += 1
        if self.fire_on == self.n:
            return Detection("jarvis", 0.9, 0.9)
        return None


class AlwaysVoiced:
    def reset(self): ...

    def is_speech(self, frame):
        return True


class FakeStt:
    def __init__(self, text):
        self.text, self.calls = text, 0

    def transcribe(self, audio):
        self.calls += 1
        return self.text, 0.01


def run(mic, wake, stt, spoken="It is sunny today.", **kw):
    stopped = threading.Event()
    b = BargeIn(mic, wake, AlwaysVoiced(), stt, spoken, stopped.set, check_every_s=0.2, **kw)
    b.start()
    return b, stopped


def test_stop_word_cuts_him_off():
    mic = FakeMic([FRAME] * 10)
    b, stopped = run(mic, FakeWake(), FakeStt("stop"))
    assert stopped.wait(2)
    assert b.finish().kind == "stop"
    assert mic.unread_frames == []


def test_no_stop_word_leaves_him_talking():
    mic = FakeMic([FRAME] * 10)
    b, stopped = run(mic, FakeWake(), FakeStt("it is sunny today"))
    time.sleep(0.4)
    assert not stopped.is_set()
    assert b.finish().kind == ""


def test_wake_cuts_him_off_and_hands_back_what_followed():
    mic = FakeMic([FRAME] * 3)
    b, stopped = run(mic, FakeWake(fire_on=2), None)
    assert stopped.wait(2)
    for _ in range(3):  # you carry on: "play some music"
        mic.q.put(np.ones(1280, dtype=np.int16))
    time.sleep(0.4)
    r = b.finish()
    assert r.kind == "wake" and r.detection is not None
    assert len(mic.unread_frames) >= 3  # the recorder hears the command


def test_wake_check_can_turn_it_down():
    mic = FakeMic([FRAME] * 5)
    b, stopped = run(mic, FakeWake(fire_on=2), None, confirm=lambda d: False)
    time.sleep(0.4)
    assert not stopped.is_set()
    assert b.finish().kind == ""


def test_wake_is_off_when_he_says_the_name_himself():
    mic = FakeMic([FRAME] * 5)
    b, stopped = run(mic, FakeWake(fire_on=2), None, spoken="I'm Jarvis, at your service.")
    time.sleep(0.4)
    assert not stopped.is_set()
    b.finish()


def test_stop_words_off():
    mic = FakeMic([FRAME] * 10)
    b, stopped = run(mic, FakeWake(), FakeStt("stop"), stop_words=False)
    time.sleep(0.4)
    assert not stopped.is_set()
    b.finish()


# -- Speaker.stop -----------------------------------------------------------------------------

def test_stop_cuts_a_streamed_reply_short(tmp_path):
    engine = StreamingEngine("elevenlabs", "v", chunks=50)
    sp, _ = speaker(tmp_path, engine)
    seen = []
    orig = FakePlayer.write

    def write(self, audio):
        orig(self, audio)
        seen.append(1)
        if len(seen) == 2:
            sp.stop()

    FakePlayer.write = write
    FakePlayer.abort = lambda self: setattr(self, "aborted", True)
    try:
        assert sp.say("A long answer") is True
    finally:
        FakePlayer.write = orig
    assert len(seen) == 2 and sp.interrupted
    assert FakePlayer.made[0].aborted
    assert not list((tmp_path / "cache").glob("*.npy"))  # a cut-off reply isn't kept


def test_stop_before_playing_skips_it(tmp_path):
    engine = StreamingEngine("elevenlabs", "v", chunks=3)
    sp, played = speaker(tmp_path, engine, stream=False)
    sp.stop()
    sp.say("Hello")  # the flag from an idle stop() is cleared by the next say
    assert played and not sp.interrupted


def test_stop_during_synthesis_plays_nothing(tmp_path):
    engine = StreamingEngine("elevenlabs", "v", chunks=3)
    sp, played = speaker(tmp_path, engine, stream=False)
    orig = engine.synthesize

    def slow(text):
        sp.stop()
        return orig(text)

    engine.synthesize = slow
    assert sp.say("Hello") is True
    assert not played and sp.interrupted


def test_his_own_word_stems_dont_stop_him():
    assert ends_with_stop("cancelled", "Cancelled the timer.") is None
    assert ends_with_stop("stop", "I stopped the music.") is None


def test_stop_when_silent_does_nothing(tmp_path):
    sp, _ = speaker(tmp_path, StreamingEngine("elevenlabs", "v"))
    sp.stop()
    assert not sp.speaking and not sp._cancel.is_set()
