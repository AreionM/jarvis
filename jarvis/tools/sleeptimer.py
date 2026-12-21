"""Sleep timer: "stop the music in 30 minutes". Pauses the music when time is up."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from .base import Result, ToolError

ACTIONS = ("set", "cancel", "status")
MAX_MINUTES = 12 * 60


class SleepTimer:
    def __init__(self, pause: Callable[[], object], clock: Callable[[], float] = time.monotonic,
                 start: Callable[[float, Callable[[], None]], threading.Timer] | None = None):
        self._pause, self._clock = pause, clock
        self._start = start or self._thread
        self._timer: threading.Timer | None = None
        self._ends = 0.0

    @staticmethod
    def _thread(seconds: float, fn: Callable[[], None]) -> threading.Timer:
        t = threading.Timer(seconds, fn)
        t.daemon = True
        t.start()
        return t

    def _fire(self) -> None:
        self._timer = None
        self._pause()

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
            return Result.done(f"The music stops in {left} minutes.", news=True)
        if not 0 < minutes <= MAX_MINUTES:
            raise ToolError("Give me a time between a minute and twelve hours.")
        if self._timer is not None:
            self._timer.cancel()
        self._ends = self._clock() + minutes * 60
        self._timer = self._start(minutes * 60, self._fire)
        shown = f"{minutes:g}"
        return Result.done(f"The music will stop in {shown} minutes.", news=True)
