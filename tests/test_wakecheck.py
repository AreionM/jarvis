"""The word check after a wake: whistles and other words are dropped before anything happens."""

import numpy as np
import pytest

from jarvis import voiceloop as vl
from jarvis.audio import FRAME_SAMPLES
from jarvis.config import DEFAULT_CONFIG_PATH, WakeConfig, load_config
from jarvis.wake import Detection
from jarvis.wakecheck import WakeChecker, sounds_like_jarvis

FRAME = np.zeros(FRAME_SAMPLES, dtype=np.int16)


class FakeSTT:
    label = "Parakeet"

    def __init__(self, text: str):
        self.text, self.heard = text, []

    def transcribe(self, audio):
        self.heard.append(len(audio))
        return self.text, 0.1


@pytest.mark.parametrize("text", ["Hey Jarvis.", "Jarvis?", "okay, Jervis", "Javis", "yo jarvis, mute", "Jarvik"])
def test_close_enough_to_jarvis_passes(text):
    assert sounds_like_jarvis(text)


@pytest.mark.parametrize("text", ["", "Yeah.", "Oh yeah.", "Hmm.", "Okay, Charles.", "turn it up", "Both ways"])
def test_other_sounds_and_words_are_dropped(text):
    assert not sounds_like_jarvis(text)


def test_checker_listens_to_only_the_last_window():
    stt = FakeSTT("Hey Jarvis.")
    c = WakeChecker(stt, window_s=0.4)  # 5 frames of 80 ms
    for _ in range(50):
        c.feed(FRAME)
    r = c.check()
    assert r.passed and r.text == "Hey Jarvis."
    assert stt.heard == [5 * FRAME_SAMPLES]


def test_checker_with_no_audio_lets_the_wake_through():
    stt = FakeSTT("")
    assert WakeChecker(stt).check().passed and stt.heard == []


def test_checker_rejects_a_whistle():
    c = WakeChecker(FakeSTT("Yeah."))
    c.feed(FRAME)
    assert not c.check().passed


def test_config_validates_check_settings():
    assert WakeConfig().check is True
    with pytest.raises(ValueError):
        WakeConfig(check_window_s=0.1)
    with pytest.raises(ValueError):
        WakeConfig(check_match=0)


def make_loop(text: str, monkeypatch):
    monkeypatch.setattr(vl, "play_chime", lambda k: None)
    cfg = load_config(DEFAULT_CONFIG_PATH)
    loop = vl.VoiceLoop(cfg, out=lambda m: None)
    logged = []
    loop.commands = type("Log", (), {"write": lambda self, **kw: logged.append(kw)})()
    loop.stt = FakeSTT(text)
    loop.checker = WakeChecker(loop.stt)
    loop.checker.feed(FRAME)
    muted = []
    loop._mute_mic = muted.append
    loop.handler.warm_brain = lambda **kw: None
    return loop, logged, muted


DET = Detection("jarvis", 0.9, 0.95)


def test_a_wake_without_the_word_is_dropped_and_logged(monkeypatch):
    loop, logged, muted = make_loop("Oh yeah.", monkeypatch)
    assert loop._wake_confirmed(DET) is False
    assert logged and logged[0]["outcome"] == "wake_rejected" and logged[0]["wake_check"] == "Oh yeah."
    assert muted == []


def test_a_wake_with_the_word_goes_ahead(monkeypatch):
    loop, logged, _ = make_loop("Hey Jarvis.", monkeypatch)
    assert loop._wake_confirmed(DET) is True and logged == []


def test_a_crashing_check_never_blocks_a_wake(monkeypatch):
    loop, _, _ = make_loop("Hey Jarvis.", monkeypatch)

    def boom():
        raise RuntimeError("model gone")

    loop.checker.check = boom
    assert loop._wake_confirmed(DET) is True


def test_no_checker_means_every_wake_goes_ahead(monkeypatch):
    loop, _, _ = make_loop("", monkeypatch)
    loop.checker = None
    assert loop._wake_confirmed(DET) is True


def test_mic_is_not_muted_on_a_candidate_while_the_check_is_on(monkeypatch):
    loop, _, muted = make_loop("Yeah.", monkeypatch)
    loop._on_wake_candidate("jarvis")
    assert muted == []
    loop.checker = None  # without the check the old early mute applies
    loop._on_wake_candidate("jarvis")
    assert muted == [True]


def test_checker_is_off_without_the_fast_recognizer(monkeypatch):
    loop, _, _ = make_loop("", monkeypatch)
    loop.stt = type("W", (), {"label": "Whisper"})()
    assert loop._build_checker() is None
    loop.stt = FakeSTT("")
    assert loop._build_checker() is not None
    loop.cfg.wake.check = False
    assert loop._build_checker() is None
