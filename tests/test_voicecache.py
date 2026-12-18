"""Instant replies: the voice cache, streaming playback and prewarming."""

import httpx
import numpy as np
import pytest

from jarvis import creds
from jarvis.config import RepliesConfig
from jarvis.speech import Speaker, VoiceCache
from jarvis.tts import TTSError, VoiceState
from jarvis.tts.stretch import StreamStretcher, speed_up

from .test_voice import FakeEngine, factory_for


class StreamingEngine(FakeEngine):
    rate = 24000

    def __init__(self, *a, chunks=3, fail_at=None, **kw):
        super().__init__(*a, **kw)
        self.chunks, self.fail_at, self.streams = chunks, fail_at, 0

    def stream(self, text):
        self.streams += 1
        for i in range(self.chunks):
            if i == self.fail_at:
                raise TTSError("can't reach")
            yield np.full(1000, 0.5, dtype=np.float32)


class FakePlayer:
    made: list = []

    def __init__(self, rate):
        self.rate, self.written, self.closed = rate, [], False
        FakePlayer.made.append(self)

    def write(self, audio):
        self.written.append(audio)

    def close(self):
        self.closed = True


def speaker(tmp_path, engine, **cfg_kw):
    cfg = RepliesConfig(engine=engine.name, fallback="piper", volume=1.0, **cfg_kw)
    FakePlayer.made = []
    played = []
    sp = Speaker(cfg, VoiceState(cfg, tmp_path / "v.json"), play=lambda a, r: played.append((a, r)),
                 factory=factory_for(**{engine.name: engine}), cache=VoiceCache(tmp_path / "cache"),
                 player=FakePlayer)
    return sp, played


def test_cache_round_trip_and_limit(tmp_path):
    c = VoiceCache(tmp_path, max_files=2)
    for i in range(3):
        c.put(f"k{i}", np.full(10, 0.25, np.float32), 24000)
    assert c.get("k0") is None  # oldest went
    audio, rate = c.get("k2")
    assert rate == 24000 and audio == pytest.approx(np.full(10, 0.25), abs=1e-4)


def test_second_time_a_line_comes_from_the_cache(tmp_path):
    eng = FakeEngine("kokoro", "bm_george")
    sp, played = speaker(tmp_path, eng)
    assert sp.say("Didn't catch that.") and sp.say("Didn't catch that.")
    assert eng.calls == 1 and len(played) == 2


def test_cache_key_includes_voice_and_speed(tmp_path):
    eng = FakeEngine("kokoro", "bm_george")
    sp, _ = speaker(tmp_path, eng)
    sp.say("hello")
    sp.cfg.speed = 1.3
    sp.say("hello")
    assert eng.calls == 2


def test_streaming_plays_as_it_arrives_then_caches(tmp_path):
    eng = StreamingEngine("elevenlabs", "v")
    sp, played = speaker(tmp_path, eng)
    assert sp.say("Playing Song by Band")
    p = FakePlayer.made[0]
    assert len(p.written) == 3 and p.closed and played == []
    assert sp.say("Playing Song by Band")  # now from the cache, no stream
    assert eng.streams == 1 and len(played) == 1


def test_stream_failing_before_any_sound_falls_back(tmp_path):
    eng = StreamingEngine("elevenlabs", "v", fail_at=0)
    sp, played = speaker(tmp_path, eng)
    assert sp.say("hello") and sp.last_used.startswith("piper")
    assert len(played) == 1


def test_stream_failing_midway_keeps_what_played(tmp_path):
    eng = StreamingEngine("elevenlabs", "v", fail_at=2)
    sp, played = speaker(tmp_path, eng)
    assert sp.say("hello") and played == []
    assert FakePlayer.made[0].closed


def test_stream_off_uses_the_normal_request(tmp_path):
    eng = StreamingEngine("elevenlabs", "v")
    sp, played = speaker(tmp_path, eng, stream=False)
    assert sp.say("hello") and eng.streams == 0 and eng.calls == 1


def test_prewarm_makes_lines_for_cloud_voices_only(tmp_path):
    eng = FakeEngine("elevenlabs", "v")
    sp, _ = speaker(tmp_path, eng)
    t = sp.prewarm(["One.", "Two."])
    assert t is not None
    t.join(2)
    assert eng.calls == 2
    assert sp.say("One.") and eng.calls == 2  # instant from the cache
    local, _ = speaker(tmp_path, FakeEngine("kokoro", "x"))
    assert local.prewarm(["One."]) is None


def test_stream_stretcher_matches_offline():
    rate = 24000
    t = np.arange(rate) / rate
    a = (0.3 * np.sin(2 * np.pi * 200 * t)).astype(np.float32)
    s = StreamStretcher(rate, 1.15)
    parts = [s.feed(a[i:i + 997]) for i in range(0, len(a), 997)] + [s.finish()]
    assert np.concatenate(parts) == pytest.approx(speed_up(a, rate, 1.15), abs=1e-6)
    same = StreamStretcher(rate, 1.0)
    assert len(same.feed(a)) == len(a) and len(same.finish()) == 0


def test_elevenlabs_stream_request(monkeypatch):
    from jarvis.tts.elevenlabs import ElevenLabsEngine

    seen = {}
    pcm = np.array([0, 16384, -16384] * 400, dtype="<i2").tobytes()

    def handler(request):
        seen["url"], seen["body"] = str(request.url), request.content
        return httpx.Response(200, content=pcm)

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(httpx, "stream", lambda m, u, **kw: httpx.Client(transport=transport).stream(
        m, u, **{k: v for k, v in kw.items() if k != "timeout"}))
    monkeypatch.setattr(creds, "get", lambda name: "secret")
    out = list(ElevenLabsEngine("VID", speed=1.0, model="eleven_v4_turbo").stream("hi"))
    assert "/v1/text-to-speech/VID/stream" in seen["url"] and "output_format=pcm_24000" in seen["url"]
    assert sum(len(o) for o in out) == 1200


def test_elevenlabs_stream_error_is_short(monkeypatch):
    from jarvis.tts.elevenlabs import ElevenLabsEngine

    transport = httpx.MockTransport(lambda r: httpx.Response(401))
    monkeypatch.setattr(httpx, "stream", lambda m, u, **kw: httpx.Client(transport=transport).stream(
        m, u, **{k: v for k, v in kw.items() if k != "timeout"}))
    monkeypatch.setattr(creds, "get", lambda name: "secret")
    with pytest.raises(TTSError, match="refused"):
        list(ElevenLabsEngine("VID").stream("hi"))


def test_cut_off_stream_is_not_cached(tmp_path):
    eng = StreamingEngine("elevenlabs", "v", fail_at=2)
    sp, _ = speaker(tmp_path, eng)
    sp.say("hello")
    eng.fail_at = None
    sp.say("hello")
    assert eng.streams == 2  # streamed again, not the cut-off copy


def test_cache_ignores_temp_and_damaged_files(tmp_path):
    c = VoiceCache(tmp_path)
    (tmp_path / "abc.24000.123.part").write_bytes(b"half")
    (tmp_path / "abc.24000.npy").write_bytes(b"not numpy")
    assert c.get("abc") is None and not (tmp_path / "abc.24000.npy").exists()
