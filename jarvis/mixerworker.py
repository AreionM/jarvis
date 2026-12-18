"""MixerWorker: Voicemeeter changes on a background thread, so they never block audio.

API (every call returns at once, never raises, and is safe from any thread):

    worker.mute_mic(True)    # the instant the wake word fires
    worker.duck()            # right after (or worker.duck(db) for a given depth)
    worker.restore()         # when the command ends ...
    worker.mute_mic(False)   # ... and unmute
    worker.flush(timeout)    # wait until the queue is empty (tests, shutdown); True if it emptied
    worker.recover()         # at start: put back sound a crash left low (queued like the rest)
    worker.close()           # flush briefly, then stop the thread

The mic is only unmuted if this worker muted it: if you had muted it yourself before
the wake word, it stays muted afterwards.

Requests run in the order they were made, one at a time. Redundant requests that haven't
started yet are merged: only the last mute_mic counts, only the last duck counts, and a
restore cancels ducks queued before it. Each success is logged at INFO with its time
("Mic muted in 3 ms"), each failure at WARNING.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Callable

from .ducking import Ducker
from .tools.voicemeeter import Voicemeeter

log = logging.getLogger(__name__)


class MixerWorker:
    def __init__(self, vm: Voicemeeter, ducker: Ducker, mic: str = "mic", clock: Callable[[], float] = time.perf_counter):
        self.vm = vm
        self.ducker = ducker
        self.mic = mic
        self._clock = clock
        self._pending: deque[tuple[str, object]] = deque()
        self._cv = threading.Condition()
        self._busy = False
        self._closed = False
        self._mic_muted_by_us = False
        self._thread = threading.Thread(target=self._run, name="mixer-worker", daemon=True)
        self._thread.start()

    # -- requests ----------------------------------------------------------------

    def mute_mic(self, on: bool) -> None:
        self._put("mute", bool(on), replaces=("mute",))

    def duck(self, db: float | None = None) -> None:
        self._put("duck", db, replaces=("duck",))

    def restore(self) -> None:
        self._put("restore", None, replaces=("duck", "restore"))

    def recover(self) -> None:
        self._put("recover", None, replaces=("recover",))

    def warm(self) -> None:
        """Log in to Voicemeeter now (about 0.5 s the first time), so the first mute after
        a wake word takes milliseconds."""
        self._put("warm", None, replaces=("warm",))

    def flush(self, timeout: float = 5.0) -> bool:
        end = time.monotonic() + timeout
        with self._cv:
            while self._pending or self._busy:
                left = end - time.monotonic()
                if left <= 0:
                    return False
                self._cv.wait(left)
        return True

    def close(self, timeout: float = 2.0) -> None:
        """Put sound and mic back, wait briefly for that, then stop the thread."""
        self.restore()
        self.mute_mic(False)  # only acts if we muted it
        self.flush(timeout)
        with self._cv:
            self._closed = True
            self._cv.notify_all()
        self._thread.join(timeout)

    # -- internals ---------------------------------------------------------------

    def _put(self, kind: str, arg: object, replaces: tuple[str, ...]) -> None:
        with self._cv:
            if self._closed:
                return
            self._pending = deque(item for item in self._pending if item[0] not in replaces)
            self._pending.append((kind, arg))
            self._cv.notify_all()

    def _run(self) -> None:
        while True:
            with self._cv:
                while not self._pending and not self._closed:
                    self._cv.wait()
                if not self._pending:
                    return
                kind, arg = self._pending.popleft()
                self._busy = True
            try:
                self._do(kind, arg)
            except Exception as e:  # never let the thread die
                log.warning("Mixer %s failed: %s", kind, e)
            finally:
                with self._cv:
                    self._busy = False
                    self._cv.notify_all()

    def _do(self, kind: str, arg: object) -> None:
        t0 = self._clock()
        if kind == "mute":
            on = bool(arg)
            if on == self._mic_muted_by_us:
                return  # already where we want it
            try:
                if on and self.vm.is_muted(self.mic):
                    return  # muted by you already: leave it, and leave it muted afterwards
                self.vm.mute(self.mic, on)
            except Exception as e:
                log.warning("Couldn't %s the mic: %s", "mute" if on else "unmute", e)
                return
            self._mic_muted_by_us = on
            log.info("Mic %s in %s", "muted" if on else "unmuted", _ms(self._clock() - t0))
        elif kind == "duck":
            if not self.ducker.cfg.enabled:
                return
            ok = self.ducker.duck(arg if isinstance(arg, (int, float)) else None)
            if ok:
                log.info("Ducked PC audio in %s", _ms(self._clock() - t0))
        elif kind == "restore":
            if not self.ducker.active:
                return
            if self.ducker.restore():
                log.info("Restored PC audio in %s", _ms(self._clock() - t0))
        elif kind == "recover":
            self.ducker.recover()
        elif kind == "warm":
            try:
                self.vm.is_muted(self.mic)
                log.info("Voicemeeter ready in %s", _ms(self._clock() - t0))
            except Exception as e:  # closed or not installed: fine, calls fail fast later
                log.info("Voicemeeter not ready: %s", e)


def _ms(seconds: float) -> str:
    return f"{seconds * 1000:.0f} ms"

