import numpy as np

from jarvis.levels import N_BANDS, LevelFeed, bands
from jarvis.speech import Speaker


def tone(hz, rate=16000, s=0.08, amp=0.5):
    t = np.arange(int(rate * s)) / rate
    return (amp * np.sin(2 * np.pi * hz * t)).astype(np.float32)


def test_bands_are_12_values_between_0_and_1():
    b = bands(tone(440), 16000)
    assert len(b) == N_BANDS and all(0 <= v <= 1 for v in b)


def test_a_low_tone_lights_low_bars_and_a_high_tone_high_bars():
    low, high = bands(tone(150), 16000), bands(tone(5000), 16000)
    assert int(np.argmax(low)) < 4 and int(np.argmax(high)) > 8


def test_silence_is_empty_bars():
    assert max(bands(np.zeros(1280, np.float32), 16000)) == 0.0


def test_feed_follows_the_playback_clock():
    now = [0.0]
    sent = []
    feed = LevelFeed(sent.append, 16000, clock=lambda: now[0])
    feed.add(np.zeros(1600, np.float32))  # 0.1 s of silence, then a tone
    feed.add(tone(1000, s=0.2))
    feed._t0 = 0.0
    assert feed.tick() and max(sent[-1]) == 0.0
    now[0] = 0.15
    assert feed.tick() and max(sent[-1]) > 0.5
    now[0] = 0.5
    assert not feed.tick()  # past the end


def test_feed_thread_rests_the_bars_when_stopped():
    sent = []
    feed = LevelFeed(sent.append, 16000, tick_s=0.01)
    feed.add(tone(1000, s=1.0))
    feed.start()
    feed.stop()
    assert sent and sent[-1] == [0.0] * N_BANDS


class Engine:
    rate = 16000

    def problem(self):
        return None

    def synthesize(self, text):
        return tone(300, s=0.3), 16000


def test_speaker_feeds_levels_only_when_asked(tmp_path):
    from jarvis.config import DEFAULT_CONFIG_PATH, load_config

    cfg = load_config(DEFAULT_CONFIG_PATH).replies
    cfg.engine, cfg.stream = "piper", False
    played = []
    sp = Speaker(cfg, play=lambda a, r: played.append(r), factory=lambda e, v, c: Engine())
    sp.say("hello")
    assert played
    sent = []
    sp.levels = lambda rate: LevelFeed(sent.append, rate, tick_s=0.01)
    sp.say("hello")
    assert sent and sent[-1] == [0.0] * N_BANDS


def test_int16_mic_frames_are_scaled():
    quiet = (tone(1000) * 200).astype(np.int16)  # about -50 dBFS: a low bar, not a full one
    loud = (tone(1000) * 60000).astype(np.int16)
    assert max(bands(quiet, 16000)) < 0.5 < max(bands(loud, 16000))
