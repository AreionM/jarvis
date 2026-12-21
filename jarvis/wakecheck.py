"""Second check on a wake: did you actually say "Jarvis"?

The wake-word model listens for a sound shape, so a whistle, a clatter or a word
that sounds a little like "Jarvis" can set it off. The speech recognizer is much
better at telling words apart, and it is already loaded, so after a wake we let it
listen to the last second or so of audio. If no word in it sounds like "Jarvis",
the wake is dropped before anything happens: no chime and no mic mute.

Measured on the PC's own clips (see docs/wake-word.md): about 0.14 s per check;
whistles, noise and other words are turned down; sound-alikes such as "Jarvik"
or "Travis" still get through, because the recognizer hears them as "Jarvis" too.
"""

from __future__ import annotations

import difflib
import re
from collections import deque
from dataclasses import dataclass

import numpy as np

from .stt import SpeechToText

TARGET = "jarvis"


def sounds_like_jarvis(text: str, cutoff: float = 0.6) -> bool:
    """True if any word in the transcript is close enough to "Jarvis" ("Jervis", "Javis", "Jarvis?")."""
    words = re.findall(r"[a-z']+", text.lower())
    return any(difflib.SequenceMatcher(None, w, TARGET).ratio() >= cutoff for w in words)


@dataclass
class CheckResult:
    passed: bool
    text: str
    seconds: float


class WakeChecker:
    """Keeps the last moment of mic audio and asks the recognizer about it after a wake."""

    def __init__(self, stt: SpeechToText, window_s: float = 1.3, cutoff: float = 0.6, frame_s: float = 0.08):
        self.stt = stt
        self.cutoff = cutoff
        self._frames: deque[np.ndarray] = deque(maxlen=max(1, round(window_s / frame_s)))

    def feed(self, frame: np.ndarray) -> None:
        """Call with every mic frame, so the audio just before a wake is on hand."""
        self._frames.append(frame)

    def clear(self) -> None:
        self._frames.clear()

    def check(self) -> CheckResult:
        if not self._frames:
            return CheckResult(True, "", 0.0)  # nothing to judge by: don't turn a wake down blind
        text, secs = self.stt.transcribe(np.concatenate(list(self._frames)))
        return CheckResult(sounds_like_jarvis(text, self.cutoff), text, secs)
