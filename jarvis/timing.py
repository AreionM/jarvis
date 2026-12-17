"""Per-stage timing for one command, written to commands.jsonl as `timings`.

Stages (seconds): record (from the wake word firing until the endpointer
stops; includes the end-of-speech wait) -> stt -> brain (Claude, if used or
tried) -> tools -> reply (speech or chime). `after_speech` is what you wait for
once you stop talking. `total` runs from the wake word firing to the end of
the reply. `jarvis bench --log` summarises them.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable, Iterator


class Stopwatch:
    def __init__(self, clock: Callable[[], float] = time.perf_counter):
        self._clock = clock
        self.start = clock()
        self.stages: dict[str, float] = {}

    @contextlib.contextmanager
    def stage(self, name: str) -> Iterator[None]:
        t = self._clock()
        try:
            yield
        finally:
            self.add(name, self._clock() - t)

    def add(self, name: str, seconds: float) -> None:
        self.stages[name] = self.stages.get(name, 0.0) + seconds

    def elapsed(self) -> float:
        return self._clock() - self.start

    def as_dict(self, total: bool = True) -> dict[str, float]:
        out = {k: round(v, 3) for k, v in self.stages.items()}
        if total:
            out["total"] = round(self.elapsed(), 3)
        return out
