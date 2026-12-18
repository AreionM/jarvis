import numpy as np
import pytest

from jarvis.audio import (
    FRAME_S,
    FRAME_SAMPLES,
    Endpointer,
    InputDevice,
    Status,
    pick_device,
    record_command,
)
from jarvis.wake import WakeWord


def run(endpointer, pattern):
    """Feed a speech pattern (string of 's' speech / '.' silence) and return the final status."""
    status = Status.CONTINUE
    for ch in pattern:
        status = endpointer.update(ch == "s")
        if status is not Status.CONTINUE:
            return status, endpointer.elapsed
    return status, endpointer.elapsed


def make(start=4.0, end=0.7, max_s=10.0):
    return Endpointer(FRAME_S, start, end, max_s)


def test_ends_after_silence_following_speech():
    # 1 s of speech, then silence: ends once 0.7 s (9 frames at 80 ms) of silence pass.
    status, elapsed = run(make(), "s" * 12 + "." * 20)
    assert status is Status.DONE
    assert elapsed == pytest.approx((12 + 9) * FRAME_S)


def test_short_pause_mid_sentence_does_not_end():
    status, _ = run(make(), "s" * 5 + "." * 5 + "s" * 5)
    assert status is Status.CONTINUE


def test_gives_up_when_nobody_speaks():
    status, elapsed = run(make(start=4.0), "." * 100)
    assert status is Status.NO_SPEECH
    assert elapsed == pytest.approx(4.0, abs=FRAME_S)


def test_caps_long_commands():
    status, elapsed = run(make(max_s=2.0), "s" * 100)
    assert status is Status.MAX_LENGTH
    assert elapsed == pytest.approx(2.0, abs=FRAME_S)


def devices():
    return [
        InputDevice(1, "Microphone (fifine Microphone)", "MME", 44100),
        InputDevice(7, "Microphone (fifine Microphone)", "Windows WASAPI", 48000),
        InputDevice(9, "Voicemeeter Out B1 (VB-Audio Voicemeeter VAIO)", "Windows WASAPI", 48000),
    ]


def test_pick_device_prefers_wasapi_and_ignores_case():
    assert pick_device(devices(), "FIFINE").index == 7


def test_pick_device_none_means_default():
    assert pick_device(devices(), None) is None


def test_pick_device_lists_options_when_missing():
    with pytest.raises(LookupError, match="fifine"):
        pick_device(devices(), "blue yeti")


class FakeMic:
    def __init__(self, n_frames):
        self.frames = [np.zeros(FRAME_SAMPLES, dtype=np.int16) for _ in range(n_frames)]

    def read(self, timeout=2.0):
        return self.frames.pop(0)


class FakeVAD:
    def __init__(self, pattern):
        self.pattern = list(pattern)

    def reset(self):
        pass

    def is_speech(self, frame):
        return self.pattern.pop(0) == "s"


def test_record_command_trims_trailing_silence():
    pattern = "." * 3 + "s" * 10 + "." * 20
    rec = record_command(FakeMic(len(pattern)), FakeVAD(pattern), make())
    assert rec.status is Status.DONE
    # 3 lead-in + 10 speech + 9 silence read; trailing silence trimmed to 2 frames.
    assert len(rec.audio) == (3 + 10 + 2) * FRAME_SAMPLES


def test_wake_word_stays_quiet_on_silence():
    wake = WakeWord("hey_jarvis", threshold=0.5, cooldown_s=1.5)
    silence = np.zeros(FRAME_SAMPLES, dtype=np.int16)
    assert all(wake.detect(silence) is None for _ in range(30))


def test_wake_word_rejects_unknown_model():
    with pytest.raises(ValueError, match="hey_jarvis"):
        WakeWord("hey_computer", threshold=0.5, cooldown_s=1.5)


# --- a pause right after the wake word -----------------------------------------


def test_short_speech_waits_longer_before_ending():
    ep = Endpointer(FRAME_S, 4.0, 0.5, 10.0, short_speech_s=0.6, short_end_silence_s=0.9)
    # 0.24 s of speech ("play"), then a 0.64 s pause: a plain 0.5 s rule would have ended it.
    status, _ = run(ep, "sss" + "." * 8 + "s" * 10)
    assert status is Status.CONTINUE
    # After enough speech the normal 0.5 s ends it.
    assert run(ep, "." * 7)[0] is Status.DONE


def test_short_speech_still_ends_after_the_long_pause():
    ep = Endpointer(FRAME_S, 4.0, 0.5, 10.0, short_speech_s=0.6, short_end_silence_s=0.9)
    status, elapsed = run(ep, "ss" + "." * 20)
    assert status is Status.DONE
    assert elapsed == pytest.approx((2 + 12) * FRAME_S)  # 0.9 s rounds up to 12 frames


class ScriptedVAD:
    def __init__(self, pattern):
        self.pattern = list(pattern)

    def reset(self):
        pass

    def is_speech(self, frame):
        return self.pattern.pop(0) == "s" if self.pattern else False


class CountingMic:
    def __init__(self):
        self.reads = 0

    def read(self, timeout=2.0):
        self.reads += 1
        return np.zeros(FRAME_SAMPLES, dtype=np.int16)


def test_preroll_is_kept_but_does_not_start_the_command():
    # The preroll is the tail of "Jarvis" (speech); then you pause for 2 s, then speak.
    preroll = [np.ones(FRAME_SAMPLES, dtype=np.int16)] * 2
    vad = ScriptedVAD("ss" + "." * 25 + "s" * 10 + "." * 20)
    mic = CountingMic()
    rec = record_command(mic, vad, Endpointer(FRAME_S, 4.0, 0.5, 10.0), preroll=preroll)
    assert rec.status is Status.DONE
    assert mic.reads > 25  # it waited through the pause for the command
    assert rec.audio[:FRAME_SAMPLES].max() == 1  # the preroll audio is still at the front
