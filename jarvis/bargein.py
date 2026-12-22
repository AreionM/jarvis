"""Interrupting Jarvis while he talks.

While a reply is spoken, the voice loop is busy playing it, so nobody reads the mic. `BargeIn`
reads it on a side thread for the length of the reply and listens for three things:

- the wake word ("Jarvis ..."): he stops, and what you say next is taken as a new command;
- a stop word ("stop", "shut up", "enough" ...): he stops and says nothing more;
- (the hotkey, tray and tile button don't need the mic: they call `VoiceLoop.stop_talking`).

Jarvis hearing himself through the speakers is the hard part. The wake word detector doesn't
fire on his voice (and is switched off for a line that contains "Jarvis"). Stop words come from
the speech recognizer, which does hear him, so a stop must (a) end the last words heard, and
(b) not be a word he is saying himself in this reply.
"""

from __future__ import annotations

import logging
import queue
import re
import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from .wake import Detection

log = logging.getLogger(__name__)

FRAME_S = 0.08

_FILLER = r"(?:(?:ok|okay|hey|please|alright|right|just|jarvis|yeah|no)[ ,]+)*"
_STOP = (r"(?:stop(?: (?:it|that|talking|speaking|please|now))?|shut up|be quiet|quiet|hush|silence|"
         r"enough|that'?s enough|that is enough|cancel|never ?mind|hold on|wait)")
_WHOLE = re.compile(rf"^{_FILLER}{_STOP}(?: please| now| jarvis)?$")
_ENDS = re.compile(rf"(?:^|[ ,]){_STOP}(?: please| now| jarvis)?$")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z' ]", " ", text.lower().replace("’", "'"))).strip()


def is_stop_phrase(text: str) -> bool:
    """The whole command is just "stop" (and friends): used after "Jarvis ...", to silence him
    without also pausing the music."""
    return bool(_WHOLE.match(_norm(text)))


def ends_with_stop(text: str, spoken: str = "") -> str | None:
    """The stop phrase the heard text ends with, unless Jarvis is saying that word himself."""
    heard = _norm(text)
    m = _ENDS.search(heard)
    if not m:
        return None
    phrase = m.group(0).strip(" ,")
    core = re.sub(r" (?:please|now|jarvis)$", "", phrase)
    spoken_n = _norm(spoken)
    # Any word of the phrase, or one that starts the same way ("Stopped", "Cancelled"), counts as his own.
    if any(re.search(rf"\b{re.escape(w[:4])}", spoken_n) for w in core.split() if len(w) > 2):
        return None
    return core


@dataclass
class BargeResult:
    kind: str = ""  # "", "stop" or "wake"
    detection: Detection | None = None  # for "wake"
    heard: str = ""  # what the recognizer heard, for "stop"


class BargeIn:
    """Start before speaking, `finish()` after. All the mic work happens on its own thread."""

    def __init__(self, mic, wake, vad, stt, spoken: str, stop: Callable[[], None], *,
                 feed: Callable[[np.ndarray], None] | None = None,
                 confirm: Callable[[Detection], bool] | None = None,
                 stop_words: bool = True, use_wake: bool = True, check_every_s: float = 0.5,
                 window_s: float = 1.4):
        self.mic = mic
        self.wake = wake
        self.vad = vad
        self.stt = stt
        self.spoken = spoken
        self._stop = stop
        self._feed = feed
        self._confirm = confirm
        self.stop_words = stop_words and stt is not None
        # A line that says "Jarvis" itself would set the wake word off.
        self.use_wake = use_wake and "jarvis" not in spoken.lower()
        self.every = max(1, round(check_every_s / FRAME_S))
        self._window: deque[np.ndarray] = deque(maxlen=max(2, round(window_s / FRAME_S)))
        self.result = BargeResult()
        self._extra: list[np.ndarray] = []  # frames heard after the interruption
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._run, name="bargein", daemon=True)

    def start(self) -> None:
        self.wake.reset()
        self.vad.reset()
        self._thread.start()

    def finish(self) -> BargeResult:
        """Stop listening. A wake's own frames go back to the mic, so the command recorder hears
        whatever you said after "Jarvis"."""
        self._done.set()
        self._thread.join(timeout=3.0)
        if self._thread.is_alive():  # stuck in the recognizer: don't act on a late result
            self.result = BargeResult()
            return self.result
        if self.result.kind == "wake" and self._extra:
            self.mic.unread(self._extra)
        return self.result

    def _cut(self) -> None:
        try:
            self._stop()
        except Exception:
            log.exception("Couldn't cut Jarvis off")

    def _run(self) -> None:
        since_check = 0
        speech = 0  # voiced frames in the window
        flags: deque[bool] = deque(maxlen=self._window.maxlen)
        try:
            while not self._done.is_set():
                try:
                    frame = self.mic.read(timeout=0.2)
                except queue.Empty:
                    continue
                if self.result.kind:
                    self._extra.append(frame)  # after a wake: keep, to hand back
                    continue
                if self._feed is not None:
                    self._feed(frame)
                self._window.append(frame)
                voiced = self.vad.is_speech(frame)
                flags.append(voiced)
                speech = sum(flags)
                if self.use_wake:
                    det = self.wake.detect(frame)
                    if det is not None:
                        if self._confirm is None or self._confirm(det):
                            if self._done.is_set():
                                break
                            log.info("Interrupted by %s (%.2f)", det.phrase, det.peak)
                            self.result = BargeResult("wake", det)
                            self._cut()
                            continue
                        self.wake.start_cooldown()  # as the main loop does after a rejected wake
                since_check += 1
                if self.stop_words and since_check >= self.every and speech >= 3:
                    since_check = 0
                    text, secs = self.stt.transcribe(np.concatenate(list(self._window)))
                    found = ends_with_stop(text, self.spoken)
                    if found and not self._done.is_set():
                        log.info("Interrupted by %r (heard %r, %.2fs)", found, text, secs)
                        self.result = BargeResult("stop", heard=text)
                        self._cut()
        except Exception:
            log.exception("Barge-in listener failed")
