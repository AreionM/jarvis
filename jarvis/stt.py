"""Speech-to-text with faster-whisper on the CPU."""

from __future__ import annotations

import logging
import time

import numpy as np

from .config import SttConfig

log = logging.getLogger(__name__)


class Transcriber:
    def __init__(self, cfg: SttConfig):
        from faster_whisper import WhisperModel

        start = time.perf_counter()
        # First run downloads the model (~250 MB for small.en) into the Hugging Face cache.
        self._model = WhisperModel(
            cfg.model, device="cpu", compute_type=cfg.compute_type, cpu_threads=cfg.cpu_threads
        )
        self._beam_size = cfg.beam_size
        # A short prompt of expected words makes names like "Voicemeeter" land correctly.
        self._prompt = ", ".join(cfg.vocabulary) + "." if cfg.vocabulary else None
        log.info("Whisper %s loaded in %.1fs", cfg.model, time.perf_counter() - start)

    def transcribe(self, audio: np.ndarray) -> tuple[str, float]:
        """Returns (text, seconds taken)."""
        start = time.perf_counter()
        samples = audio.astype(np.float32) / 32768.0
        segments, _ = self._model.transcribe(
            samples,
            language="en",
            beam_size=self._beam_size,
            initial_prompt=self._prompt,
            condition_on_previous_text=False,
            # One pass only: the default retries at higher temperatures when unsure, which can double the time.
            temperature=0.0,
            max_new_tokens=64,
            without_timestamps=True,
            vad_filter=False,  # we already trimmed to the spoken part
        )
        text = " ".join(s.text.strip() for s in segments).strip()
        return text, time.perf_counter() - start
