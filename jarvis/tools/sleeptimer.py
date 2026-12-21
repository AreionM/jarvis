"""Sleep timer: "stop the music in 30 minutes". Pauses the music when time is up."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

from .base import Result, ToolError

log = logging.getLogger(__name__)
ACTIONS = ("set", "cancel", "status")
MAX_MINUTES = 12 * 60


class SleepTimer:
    def __init__(self, pause: Callable[[], object], clock: Callable[[], float] = time.monotonic,
                 start: Callable[[float, Callable[[], None]], threading.Timer] | None = None):
        self._pause, self._clock = pause, clock
        self._start = start or self._thread
        self._timer: threading.Timer | None = None
        self._ends = 0.0
        self._lock = threading.Lock()

    @staticmethod
    def _thread(seconds: float, fn: Callable[[], None]) -> threading.Timer:
        t = threading.Timer(seconds, fn)
        t.daemon = True
        t.start()
        return t

    def remaining_s(self) -> float | None:
        """Seconds until the music stops, or None when no timer is set."""
        return None if self._timer is None else max(0.0, self._ends - self._clock())

    def _fire(self, mine: list) -> None:
        with self._lock:
            if self._timer is not mine[0]:  # replaced or cancelled while firing
                return
            self._timer = None
        try:
            self._pause()
        except Exception:
            log.exception("Sleep timer couldn't pause the music")

    def __call__(self, action: str, minutes: float = 0) -> Result:
        if action not in ACTIONS:
            raise ToolError(f"Unknown timer action {action!r}.")
        if action == "cancel":
            if self._timer is None:
                return Result.done("No sleep timer is set.", news=True)
            self._timer.cancel()
            self._timer = None
            return Result.done("Sleep timer cancelled.", news=True)
        if action == "status":
            if self._timer is None:
                return Result.done("No sleep timer is set.", news=True)
            left = max(1, round((self._ends - self._clock()) / 60))
            return Result.done(f"The music stops in {self._words(left)}.", news=True)
        if not 0 < minutes <= MAX_MINUTES:
            raise ToolError("Give me a time between a minute and twelve hours.")
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
            self._ends = self._clock() + minutes * 60
            mine: list = [None]
            self._timer = mine[0] = self._start(minutes * 60, lambda: self._fire(mine))
        return Result.done(f"The music will stop in {self._words(minutes)}.", news=True)

    @staticmethod
    def _words(minutes: float) -> str:
        if minutes >= 60 and minutes % 60 == 0:
            h = int(minutes // 60)
            return f"{h} hour" + ("s" if h != 1 else "")
        return f"{minutes:g} minute" + ("s" if minutes != 1 else "")
