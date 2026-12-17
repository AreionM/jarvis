"""Spoken replies. Plays whichever voice engine is chosen (see jarvis/tts) and falls back to a
local voice when a cloud one fails, so Jarvis still talks with no internet."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

import numpy as np

from .config import RepliesConfig
from .tts import Choice, Engine, TTSError, VoiceState, make_engine
from .tts.piper import VOICES_DIR, download_voice  # noqa: F401  (download_voice is used by the CLI)

log = logging.getLogger(__name__)

CLOUD_RETRY_S = 30.0  # after a cloud failure, go straight to the local voice for this long


def _play(audio: np.ndarray, rate: int) -> None:
    import sounddevice as sd

    sd.play(audio, rate)
    sd.wait()


class Speaker:
    """Engines load on first use. If nothing can speak it says so in the log once and
    `say` returns False, so the caller plays a chime instead."""

    def __init__(self, cfg: RepliesConfig, state: VoiceState | None = None,
                 play: Callable[[np.ndarray, int], None] = _play, factory=make_engine):
        self.cfg = cfg
        self.state = state or VoiceState(cfg)
        self._play = play
        self._factory = factory
        self._engines: dict[tuple[str, str], Engine] = {}
        self._cloud_down_until = 0.0
        self._warned: set[str] = set()
        self.last_used: str = ""  # "kokoro bm_george" etc., for logs and tests

    def engine(self, choice: Choice) -> Engine:
        key = (choice.engine, choice.voice)
        if key not in self._engines:
            self._engines[key] = self._factory(choice.engine, choice.voice, self.cfg)
        return self._engines[key]

    def _fallback_choice(self) -> Choice | None:
        if self.cfg.fallback == "none":
            return None
        return Choice(self.cfg.fallback, self.cfg.voice_for(self.cfg.fallback))

    def _warn_once(self, key: str, message: str) -> None:
        if key not in self._warned:
            self._warned.add(key)
            log.warning(message)

    def available(self) -> bool:
        """Can anything speak right now?"""
        choices = [self.state.choice, self._fallback_choice()]
        return any(c and self.engine(c).problem() is None for c in choices)

    def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        """Audio from the chosen voice, or the fallback if that one can't speak. Raises TTSError."""
        main, fallback = self.state.choice, self._fallback_choice()
        order = [main]
        if fallback and fallback != main:
            order.append(fallback)
        errors: list[str] = []
        for choice in order:
            engine = self.engine(choice)
            is_cloud = choice.engine in ("elevenlabs", "cartesia")
            if is_cloud and time.monotonic() < self._cloud_down_until:
                continue
            problem = engine.problem()
            if problem:
                self._warn_once(f"{choice.label}:problem", f"{choice.label} can't speak: {problem}")
                errors.append(problem)
                continue
            try:
                audio, rate = engine.synthesize(text)
            except TTSError as e:
                log.warning("%s failed: %s", choice.label, e)
                errors.append(str(e))
                if is_cloud:
                    self._cloud_down_until = time.monotonic() + CLOUD_RETRY_S
                continue
            self.last_used = choice.label
            return audio * np.float32(self.cfg.volume), rate
        raise TTSError(errors[0] if errors else "No voice is available.")

    def say(self, text: str) -> bool:
        """Speak and wait until done. False if speech isn't available."""
        text = text.strip()
        if not text:
            return False
        try:
            audio, rate = self.synthesize(text)
            if not len(audio):
                return False
            self._play(audio, rate)
            return True
        except TTSError as e:
            self._warn_once("nospeech", f"Speech isn't available, using chimes: {e}")
            return False
        except Exception as e:
            log.warning("Speech failed, using chimes instead: %s", e)
            return False
