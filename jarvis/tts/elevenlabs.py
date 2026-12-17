"""ElevenLabs (cloud). Flash v2.5 is its quick, low-latency model. Key: `jarvis keys`."""

from __future__ import annotations

import httpx
import numpy as np

from .. import creds
from . import TTSError
from .cloud import SAMPLE_RATE, key_problem, pcm16_to_float, post

KEY = "elevenlabs_api_key"
URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice}"
VOICES_URL = "https://api.elevenlabs.io/v1/voices"


class ElevenLabsEngine:
    name = "elevenlabs"

    def __init__(self, voice: str, speed: float = 1.0, model: str = "eleven_flash_v2_5", timeout_s: float = 4.0):
        self.voice = voice
        self.speed = speed
        self.model = model
        self.timeout_s = timeout_s

    def problem(self) -> str | None:
        return key_problem(KEY, "ElevenLabs") or ("No ElevenLabs voice set in [replies.voices]." if not self.voice else None)

    def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        key = creds.get(KEY)
        if not key:
            raise TTSError("No ElevenLabs key.")
        body: dict = {"text": text, "model_id": self.model}
        if self.speed != 1.0:
            body["voice_settings"] = {"speed": min(1.2, max(0.7, self.speed))}
        data = post(URL.format(voice=self.voice), "ElevenLabs", self.timeout_s,
                    params={"output_format": f"pcm_{SAMPLE_RATE}"}, headers={"xi-api-key": key}, json=body)
        return pcm16_to_float(data), SAMPLE_RATE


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
