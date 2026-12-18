"""ElevenLabs (cloud). Flash v2.5 and v4 Turbo are its quick, low-latency models. Key: `jarvis keys`."""

from __future__ import annotations

from collections.abc import Iterator

import httpx
import numpy as np

from .. import creds
from . import TTSError
from .cloud import SAMPLE_RATE, key_problem, pcm16_to_float, post, stream_post
from .stretch import StreamStretcher, speed_up

KEY = "elevenlabs_api_key"
URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice}"
STREAM_URL = URL + "/stream"
VOICES_URL = "https://api.elevenlabs.io/v1/voices"


class ElevenLabsEngine:
    name = "elevenlabs"
    rate = SAMPLE_RATE

    def __init__(self, voice: str, speed: float = 1.0, model: str = "eleven_v4_turbo", timeout_s: float = 4.0):
        self.voice = voice
        self.speed = speed
        self.model = model
        self.timeout_s = timeout_s

    def problem(self) -> str | None:
        return key_problem(KEY, "ElevenLabs") or ("No ElevenLabs voice set in [replies.voices]." if not self.voice else None)

    def _request(self, text: str) -> tuple[str, dict, bool]:
        key = creds.get(KEY)
        if not key:
            raise TTSError("No ElevenLabs key.")
        body: dict = {"text": text, "model_id": self.model}
        # Eleven v4 has no speed setting, so for those models we speed the audio up ourselves.
        own_speed = self.model.startswith("eleven_v4")
        if self.speed != 1.0 and not own_speed:
            body["voice_settings"] = {"speed": min(1.2, max(0.7, self.speed))}
        return key, body, own_speed and self.speed != 1.0

    def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        key, body, stretch = self._request(text)
        data = post(URL.format(voice=self.voice), "ElevenLabs", self.timeout_s,
                    params={"output_format": f"pcm_{SAMPLE_RATE}"}, headers={"xi-api-key": key}, json=body)
        audio = pcm16_to_float(data)
        if stretch:
            audio = speed_up(audio, SAMPLE_RATE, self.speed)
        return audio, SAMPLE_RATE

    def stream(self, text: str) -> Iterator[np.ndarray]:
        """The reply in pieces as ElevenLabs makes it (its /stream endpoint, raw PCM), already
        sped up. Raises TTSError, before the first piece if the request itself fails."""
        key, body, stretch = self._request(text)
        stretcher = StreamStretcher(SAMPLE_RATE, self.speed if stretch else 1.0)
        for data in stream_post(STREAM_URL.format(voice=self.voice), "ElevenLabs", self.timeout_s,
                                params={"output_format": f"pcm_{SAMPLE_RATE}"},
                                headers={"xi-api-key": key}, json=body):
            out = stretcher.feed(pcm16_to_float(data))
            if len(out):
                yield out
        rest = stretcher.finish()
        if len(rest):
            yield rest


def list_voices() -> list[tuple[str, str]]:
    """(voice id, description) for the voices on your account."""
    key = creds.get(KEY)
    if not key:
        raise TTSError("No ElevenLabs key. Run `uv run jarvis keys`.")
    try:
        r = httpx.get(VOICES_URL, headers={"xi-api-key": key}, timeout=10)
        r.raise_for_status()
        voices = r.json().get("voices", [])
    except (httpx.HTTPError, ValueError) as e:
        raise TTSError(f"Couldn't list ElevenLabs voices: {e}") from e
    out = []
    for v in voices:
        labels = v.get("labels") or {}
        info = ", ".join(str(labels[k]) for k in ("accent", "gender", "description") if labels.get(k))
        out.append((v.get("voice_id", ""), f"{v.get('name', '?')} ({info})" if info else v.get("name", "?")))
    return out
