"""Cartesia (cloud). Sonic is built for low latency. Key: `jarvis keys`."""

from __future__ import annotations

import httpx
import numpy as np

from .. import creds
from . import TTSError
from .cloud import SAMPLE_RATE, key_problem, pcm16_to_float, post

KEY = "cartesia_api_key"
URL = "https://api.cartesia.ai/tts/bytes"
VOICES_URL = "https://api.cartesia.ai/voices"
API_VERSION = "2026-08-14"  # Cartesia insists on a dated version header; bump it if they retire this one


def _headers(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}", "Cartesia-Version": API_VERSION}


class CartesiaEngine:
    name = "cartesia"

    def __init__(self, voice: str, speed: float = 1.0, model: str = "sonic-3.6", timeout_s: float = 4.0):
        self.voice = voice
        self.speed = speed
        self.model = model
        self.timeout_s = timeout_s

    def problem(self) -> str | None:
        if not self.voice:
            return "No Cartesia voice id set. Run `uv run jarvis voice list cartesia`, then add one under [replies.voices]."
        return key_problem(KEY, "Cartesia")

    def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        key = creds.get(KEY)
        if not key:
            raise TTSError("No Cartesia key.")
        body: dict = {
            "model_id": self.model, "transcript": text, "voice": {"id": self.voice}, "language": "en",
            "output_format": {"container": "raw", "encoding": "pcm_s16le", "sample_rate": SAMPLE_RATE},
        }
        if self.speed != 1.0:
            body["generation_config"] = {"speed": min(1.5, max(0.6, self.speed))}
        data = post(URL, "Cartesia", self.timeout_s, headers=_headers(key), json=body)
        return pcm16_to_float(data), SAMPLE_RATE


def list_voices(limit: int = 100) -> list[tuple[str, str]]:
    key = creds.get(KEY)
    if not key:
        raise TTSError("No Cartesia key. Run `uv run jarvis keys`.")
    try:
        r = httpx.get(VOICES_URL, headers=_headers(key), params={"limit": limit}, timeout=10)
        r.raise_for_status()
        data = r.json()
    except (httpx.HTTPError, ValueError) as e:
        raise TTSError(f"Couldn't list Cartesia voices: {e}") from e
    voices = data.get("data", data) if isinstance(data, dict) else data
    return [(v.get("id", ""), f"{v.get('name', '?')} ({v.get('language', '')}) {v.get('description', '')}".strip())
            for v in voices]
