"""Piper: small, fast, local. Voices live in models/piper/."""

from __future__ import annotations

import logging
from pathlib import Path

import numpy as np

from ..config import MODELS_DIR
from . import TTSError

log = logging.getLogger(__name__)

VOICES_DIR = MODELS_DIR / "piper"


def download_voice(name: str, folder: Path = VOICES_DIR) -> Path:
    from piper_tts.download_voices import download_voice as piper_download

    folder.mkdir(parents=True, exist_ok=True)
    current = piper_download(name, folder)
    return folder / f"{current}.onnx"


class PiperEngine:
    name = "piper"

    def __init__(self, voice: str, speed: float = 1.0, folder: Path = VOICES_DIR):
        self.voice = voice
        self.speed = speed
        self.model_path = folder / f"{voice}.onnx"
        self._voice = None

    def problem(self) -> str | None:
        if self.model_path.exists():
            return None
        return f"The Piper voice {self.voice} isn't downloaded. Run `uv run jarvis voice download`."

    def _load(self):
        if self._voice is None:
            from piper_tts import PiperVoice

            self._voice = PiperVoice.load(self.model_path)
            log.info("Piper voice %s loaded", self.voice)
        return self._voice

    def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        from piper_tts.config import SynthesisConfig

        try:
            voice = self._load()
            chunks = list(voice.synthesize(text, syn_config=SynthesisConfig(length_scale=1.0 / self.speed)))
        except Exception as e:
            raise TTSError(f"Piper failed: {e}") from e
        if not chunks:
            return np.zeros(0, dtype=np.float32), 22050
        audio = np.concatenate([c.audio_float_array for c in chunks]).astype(np.float32)
        return audio, chunks[0].sample_rate
