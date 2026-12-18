"""Sound levels for the tile's visualizer: 12 bands (0..1) about 12.5 times a second.

`bands()` turns a short block of audio into bars. `LevelFeed` plays the role of a clock for
Jarvis's own voice: audio is added as it is played, and a small thread sends the bands of
whatever is playing right now, so the bars move with the words rather than ahead of them.
Nothing here runs unless the tile asked for levels.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

import numpy as np

N_BANDS = 12
TICK_S = 0.08  # 12.5 per second, as tile/PROTOCOL.md says
LOW_HZ, HIGH_HZ = 80.0, 8000.0
FLOOR_DB, TOP_DB = -60.0, -12.0  # quieter than FLOOR is an empty bar, TOP and louder a full one


def bands(audio: np.ndarray, rate: int, n: int = N_BANDS) -> list[float]:
    """Loudness in n log-spaced bands between 80 Hz and 8 kHz (or half the rate), each 0..1."""
    raw = np.asarray(audio).reshape(-1)
    x = raw.astype(np.float32)
    if np.issubdtype(raw.dtype, np.integer):  # the mic gives int16 frames
        x /= 32768.0
    if x.size < 32:
        return [0.0] * n
    x = x * np.hanning(x.size).astype(np.float32)
    spec = np.abs(np.fft.rfft(x)) / (x.size / 4)  # a full-scale sine reads about 1
    freqs = np.fft.rfftfreq(x.size, 1.0 / rate)
    top = min(HIGH_HZ, rate / 2)
    edges = np.geomspace(LOW_HZ, top, n + 1)
    out: list[float] = []
    for lo, hi in zip(edges[:-1], edges[1:], strict=True):
        sel = spec[(freqs >= lo) & (freqs < hi)]
        if sel.size == 0:  # a band narrower than one FFT bin: use the nearest bin
            sel = spec[[int(np.argmin(np.abs(freqs - (lo + hi) / 2)))]]
        db = 20 * np.log10(float(np.sqrt(np.mean(sel**2))) + 1e-9)
        out.append(round(min(1.0, max(0.0, (db - FLOOR_DB) / (TOP_DB - FLOOR_DB))), 3))
    return out


class LevelFeed:
    """Sends the bands of audio as it plays. `add()` audio in order, `start()` when the first
    sample is heard, `stop()` when playback ends (it also ends by itself once it runs out)."""

    def __init__(self, emit: Callable[[list[float]], None], rate: int,
                 clock: Callable[[], float] = time.monotonic, tick_s: float = TICK_S):
        self.emit, self.rate, self.clock, self.tick_s = emit, rate, clock, tick_s
        self._chunks: list[np.ndarray] = []
        self._audio = np.zeros(0, dtype=np.float32)
        self._lock = threading.Lock()
        self._t0: float | None = None
        self._done = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def started(self) -> bool:
        return self._t0 is not None

    def add(self, audio: np.ndarray) -> None:
        with self._lock:
            self._chunks.append(np.asarray(audio, dtype=np.float32).reshape(-1))

    def start(self) -> None:
        if self._t0 is not None:
            return
        self._t0 = self.clock()
        self._thread = threading.Thread(target=self._run, name="levels", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._done.set()
        if self._thread is not None:
            self._thread.join(timeout=1)
            self._thread = None

    def tick(self) -> bool:
        """Send the bands for now. False once playback has passed the end of the audio."""
        assert self._t0 is not None
        with self._lock:
            if self._chunks:
                self._audio = np.concatenate([self._audio, *self._chunks])
                self._chunks = []
            audio = self._audio
        block = int(self.rate * self.tick_s)
        pos = int((self.clock() - self._t0) * self.rate)
        if pos >= len(audio):
            return False
        self.emit(bands(audio[pos:pos + block], self.rate))
        return True

    def _run(self) -> None:
        try:
            while not self._done.is_set():
                self.tick()  # past the end (a stream waiting for more): nothing to send yet
                self._done.wait(self.tick_s)
        except Exception:  # the visualizer must never get in the way of speech
            pass
        finally:
            try:
                self.emit([0.0] * N_BANDS)  # rest the bars
            except Exception:
                pass
