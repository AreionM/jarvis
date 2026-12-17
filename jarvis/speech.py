"""Spoken replies with Piper TTS, running locally on the CPU."""

from __future__ import annotations

import logging
from pathlib import Path

import numpy as np

from .config import MODELS_DIR, RepliesConfig

log = logging.getLogger(__name__)

VOICES_DIR = MODELS_DIR / "piper"


def download_voice(name: str, folder: Path = VOICES_DIR) -> Path:
    from piper_tts.download_voices import download_voice as piper_download

    folder.mkdir(parents=True, exist_ok=True)
    current = piper_download(name, folder)
    return folder / f"{current}.onnx"


class Speaker:
    """Loads the voice on first use. If anything goes wrong it says so in the
    log once and returns False, and the caller falls back to a chime."""

    def __init__(self, cfg: RepliesConfig, folder: Path = VOICES_DIR):
        self.cfg = cfg
        self.model_path = folder / f"{cfg.voice}.onnx"
        self._voice = None
        self._broken = False

    def available(self) -> bool:
        return not self._broken and self.model_path.exists()

    def _load(self):
        if self._voice is None:
            from piper_tts import PiperVoice

            self._voice = PiperVoice.load(self.model_path)
            log.info("Piper voice %s loaded", self.cfg.voice)
        return self._voice

    def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        from piper_tts.config import SynthesisConfig

        voice = self._load()
        syn = SynthesisConfig(volume=self.cfg.volume, length_scale=1.0 / self.cfg.speed)
        chunks = list(voice.synthesize(text, syn_config=syn))
        if not chunks:
            return np.zeros(0, dtype=np.float32), 22050
        audio = np.concatenate([c.audio_float_array for c in chunks]).astype(np.float32)
        return audio, chunks[0].sample_rate

    def say(self, text: str) -> bool:
        """Speak and wait until done. False if speech isn't available."""
        text = text.strip()
        if not text or not self.available():
            if not self.model_path.exists() and not self._broken:
                log.warning("No Piper voice at %s; run `uv run jarvis voice download`", self.model_path)
                self._broken = True
            return False
        try:
            audio, rate = self.synthesize(text)
            import sounddevice as sd

            sd.play(audio, rate)
            sd.wait()
            return True
        except Exception as e:
            log.warning("Speech failed, using chimes instead: %s", e)
            self._broken = True
            return False
