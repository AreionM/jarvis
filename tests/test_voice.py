"""Swappable voice engines: choosing, falling back, the voice command, the cloud request shapes."""

from __future__ import annotations

import httpx
import numpy as np
import pytest

from jarvis import creds, voicecompare
from jarvis.config import DEFAULT_CONFIG_PATH, RepliesConfig, load_config
from jarvis.router import Call, fast_path
from jarvis.speech import Speaker
from jarvis.tools import Toolbox
from jarvis.tools.voice import VoiceTool
from jarvis.tts import Choice, TTSError, VoiceState, resolve


class FakeEngine:
    def __init__(self, name, voice, problem=None, fail=False):
        self.name, self.voice, self._problem, self.fail = name, voice, problem, fail
        self.calls = 0

    def problem(self):
        return self._problem

    def synthesize(self, text):
        self.calls += 1
        if self.fail:
            raise TTSError("can't reach")
        return np.ones(100, dtype=np.float32), 24000


def factory_for(**engines):
    made = {}

    def make(name, voice, cfg):
        key = (name, voice)
        if key not in made:
            made[key] = engines.get(name) or FakeEngine(name, voice)
        return made[key]

    make.made = made
    return make


@pytest.fixture
def cfg():
    return RepliesConfig()


def state(cfg, tmp_path, **kw):
    return VoiceState(cfg, tmp_path / "voice.json")


def test_config_validates_engine_and_fallback():
    with pytest.raises(ValueError):
        RepliesConfig(engine="siri")
    with pytest.raises(ValueError):
        RepliesConfig(fallback="elevenlabs")  # the fallback must work offline
    with pytest.raises(ValueError):
        RepliesConfig(voices={"kokro": "x"})
    c = RepliesConfig(voice="en_GB-alan-medium", voices={"kokoro": "bm_lewis"})
    assert c.voice_for("piper") == "en_GB-alan-medium" and c.voice_for("kokoro") == "bm_lewis"


def test_default_config_still_loads():
    assert load_config(DEFAULT_CONFIG_PATH).replies.engine == "piper"


@pytest.mark.parametrize("said,expected", [
    ("kokoro", Choice("kokoro", "bm_george")),
    ("Eleven Labs", Choice("elevenlabs", "JBFqnCBsd6RMkjVDRZzb")),
    ("the George voice", Choice("kokoro", "bm_george")),
    ("daniel", Choice("kokoro", "bm_daniel")),
    ("alan", Choice("piper", "en_GB-alan-medium")),
    ("kokoro lewis", Choice("kokoro", "bm_lewis")),
    ("local", Choice("piper", "en_GB-alan-medium")),
    ("banana", None),
])
def test_resolve(cfg, said, expected):
    assert resolve(said, cfg) == expected


def test_choice_is_remembered(cfg, tmp_path):
    s = state(cfg, tmp_path)
    assert s.choice == Choice("piper", "en_GB-alan-medium")
    s.set(Choice("kokoro", "bm_daniel"))
    assert state(cfg, tmp_path).choice == Choice("kokoro", "bm_daniel")
    (tmp_path / "voice.json").write_text("not json")
    assert state(cfg, tmp_path).choice.engine == "piper"  # a broken file is ignored


def test_voice_tool_set_next_which(cfg, tmp_path):
    s = state(cfg, tmp_path)
    tool = VoiceTool(s, factory=factory_for(elevenlabs=FakeEngine("elevenlabs", "x", problem="No ElevenLabs key. Run `uv run jarvis keys`.")))
    r = tool("set", "daniel")
    assert r.ok and "Daniel" in r.message and s.choice == Choice("kokoro", "bm_daniel")
    assert "Daniel" in tool("which").message
    with pytest.raises(Exception, match="key"):
        tool("set", "elevenlabs")
    assert s.choice == Choice("kokoro", "bm_daniel")  # a refused swap changes nothing
    before = s.choice
    assert tool("next").ok and s.choice != before
    with pytest.raises(Exception, match="don't know"):
        tool("set", "banana")


def test_toolbox_runs_voice_command_and_offers_it_to_claude(cfg, tmp_path):
    c = load_config(DEFAULT_CONFIG_PATH)
    box = Toolbox(c, voice_state=VoiceState(c.replies, tmp_path / "v.json"))
    box._made["voice"] = VoiceTool(box.voice_state, factory=factory_for())
    assert "voice" in {d["name"] for d in box.definitions()}
    assert box.run("voice", {"action": "set", "name": "lewis"}).ok
    assert box.voice_state.choice == Choice("kokoro", "bm_lewis")
    assert not box.run("voice", {"action": "dance"}).ok


@pytest.mark.parametrize("text,call", [
    ("change your voice to kokoro", Call("voice", {"action": "set", "name": "kokoro"})),
    ("hey Jarvis, switch voice to George", Call("voice", {"action": "set", "name": "george"})),
    ("use the daniel voice", Call("voice", {"action": "set", "name": "daniel"})),
    ("use eleven labs", Call("voice", {"action": "set", "name": "eleven labs"})),
    ("change your voice", Call("voice", {"action": "next", "name": ""})),
    ("try another voice", Call("voice", {"action": "next", "name": ""})),
    ("which voice is this", Call("voice", {"action": "which", "name": ""})),
])
def test_voice_phrases_use_the_fast_path(text, call):
    assert fast_path(text) == call


def test_speaker_uses_chosen_engine_and_volume(cfg, tmp_path):
    played = []
    f = factory_for()
    s = state(cfg, tmp_path)
    s.set(Choice("kokoro", "bm_george"))
    sp = Speaker(cfg, s, play=lambda a, r: played.append((a, r)), factory=f)
    assert sp.say("hello") and sp.last_used == "kokoro bm_george"
    assert played[0][1] == 24000 and played[0][0][0] == pytest.approx(cfg.volume)


def test_cloud_failure_falls_back_to_local_then_retries_later(tmp_path, monkeypatch):
    cfg = RepliesConfig(engine="elevenlabs", fallback="piper")
    cloud = FakeEngine("elevenlabs", "v", fail=True)
    f = factory_for(elevenlabs=cloud)
    sp = Speaker(cfg, state(cfg, tmp_path), play=lambda a, r: None, factory=f)
    assert sp.say("hi") and sp.last_used.startswith("piper")
    assert sp.say("again") and cloud.calls == 1  # not retried straight away
    import jarvis.speech as speech

    now = speech.time.monotonic()
    monkeypatch.setattr(speech.time, "monotonic", lambda: now + 31)
    cloud.fail = False
    assert sp.say("later") and sp.last_used.startswith("elevenlabs")


def test_missing_key_uses_fallback_and_nothing_available_means_chimes(tmp_path):
    cfg = RepliesConfig(engine="cartesia")
    f = factory_for(cartesia=FakeEngine("cartesia", "", problem="No key"))
    sp = Speaker(cfg, state(cfg, tmp_path), play=lambda a, r: None, factory=f)
    assert sp.say("hi") and sp.last_used.startswith("piper")
    f2 = factory_for(cartesia=FakeEngine("cartesia", "", problem="No key"), piper=FakeEngine("piper", "v", problem="gone"))
    sp2 = Speaker(cfg, state(cfg, tmp_path), play=lambda a, r: None, factory=f2)
    assert sp2.say("hi") is False and not sp2.available()


# --- the cloud request shapes (no network) ---------------------------------

@pytest.fixture
def fake_http(monkeypatch):
    seen = {}

    def post(url, **kw):
        seen.update(url=url, **kw)
        return httpx.Response(200, content=np.array([0, 16384, -16384], dtype="<i2").tobytes())

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(creds, "get", lambda name: "secret")
    monkeypatch.setattr(creds, "is_set", lambda name: True)
    return seen


def test_elevenlabs_request(fake_http):
    from jarvis.tts.elevenlabs import ElevenLabsEngine

    audio, rate = ElevenLabsEngine("VID", speed=1.1, model="eleven_flash_v2_5").synthesize("hi")
    assert rate == 24000 and audio == pytest.approx([0, 0.5, -0.5])
    assert fake_http["url"].endswith("/v1/text-to-speech/VID")
    assert fake_http["params"] == {"output_format": "pcm_24000"}
    assert fake_http["headers"] == {"xi-api-key": "secret"}
    assert fake_http["json"]["model_id"] == "eleven_flash_v2_5" and fake_http["json"]["voice_settings"]["speed"] == 1.1


def test_cartesia_request(fake_http):
    from jarvis.tts.cartesia import CartesiaEngine

    audio, rate = CartesiaEngine("VID").synthesize("hi")
    body = fake_http["json"]
    assert rate == 24000 and len(audio) == 3
    assert body["voice"] == {"id": "VID"} and body["output_format"]["encoding"] == "pcm_s16le"
    assert fake_http["headers"]["Authorization"] == "Bearer secret" and "Cartesia-Version" in fake_http["headers"]
    assert "generation_config" not in body  # normal speed sends nothing extra
    assert CartesiaEngine("").problem() and "voice" in CartesiaEngine("").problem()


@pytest.mark.parametrize("status,words", [(401, "refused"), (429, "quota"), (500, "error")])
def test_cloud_errors_are_short_sentences(monkeypatch, status, words):
    from jarvis.tts.cloud import post

    monkeypatch.setattr(httpx, "post", lambda url, **kw: httpx.Response(status))
    with pytest.raises(TTSError, match=words):
        post("https://x", "Svc", 4.0)


def test_cloud_network_failure_is_a_tts_error(monkeypatch):
    from jarvis.tts.cloud import post

    def boom(url, **kw):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(httpx, "post", boom)
    with pytest.raises(TTSError, match="can't reach"):
        post("https://x", "Svc", 4.0)


def test_optional_keys_are_known_but_not_required():
    assert "elevenlabs_api_key" in creds.OPTIONAL and not set(creds.OPTIONAL) & set(creds.KEYS)
    creds._check("cartesia_api_key")


def test_compare_writes_samples_and_a_page(tmp_path):
    c = load_config(DEFAULT_CONFIG_PATH)
    f = factory_for(elevenlabs=FakeEngine("elevenlabs", "v", problem="No ElevenLabs key."),
                    cartesia=FakeEngine("cartesia", "", problem="No Cartesia voice id."))
    msgs = []
    page = voicecompare.run(c, out=msgs.append, folder=tmp_path, factory=f)
    text = page.read_text(encoding="utf-8")
    assert "kokoro bm_george" in text and "<audio" in text and "No ElevenLabs key." in text
    assert (tmp_path / "kokoro_bm_george_1.wav").stat().st_size > 44
    assert any("skipped elevenlabs" in m for m in msgs)


@pytest.mark.parametrize("text", ["change voice to", "use the voice", "use my voice", "use headphones voice"])
def test_junk_voice_names_go_to_claude(text):
    assert fast_path(text) is None


def test_local_works_even_with_no_fallback():
    assert resolve("local", RepliesConfig(fallback="none")).engine == "piper"


def test_elevenlabs_v4_speeds_up_locally(fake_http):
    from jarvis.tts.elevenlabs import ElevenLabsEngine

    audio, _ = ElevenLabsEngine("VID", speed=1.5, model="eleven_v4_turbo").synthesize("hi")
    assert fake_http["json"]["model_id"] == "eleven_v4_turbo" and "voice_settings" not in fake_http["json"]
    assert len(audio) <= 3


def test_speed_up_shortens_and_keeps_pitch():
    from jarvis.tts.stretch import speed_up

    rate = 24000
    t = np.arange(rate) / rate
    tone = (0.5 * np.sin(2 * np.pi * 200 * t)).astype(np.float32)
    fast = speed_up(tone, rate, 1.25)
    assert abs(len(fast) - rate / 1.25) < 50
    body = fast[2000:-2000]
    crossings = np.count_nonzero(np.diff(np.signbit(body)))
    assert crossings / 2 / (len(body) / rate) == pytest.approx(200, rel=0.03)
    assert speed_up(tone, rate, 1.0) is tone


def test_cloud_error_includes_the_services_reason(monkeypatch):
    from jarvis.tts import TTSError
    from jarvis.tts.cloud import post

    body = {"detail": {"status": "payment_required", "message": "Library voices need a paid plan."}}
    monkeypatch.setattr(httpx, "post", lambda url, **kw: httpx.Response(402, json=body))
    with pytest.raises(TTSError, match=r"\(402\): Library voices need a paid plan\."):
        post("https://x", "ElevenLabs", 1.0)
    monkeypatch.setattr(httpx, "post", lambda url, **kw: httpx.Response(500, content=b"oops"))
    with pytest.raises(TTSError, match=r"error \(500\)\.$"):
        post("https://x", "ElevenLabs", 1.0)
