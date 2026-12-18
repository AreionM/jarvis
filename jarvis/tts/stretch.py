"""Faster speech without raising the pitch (WSOLA), for voices whose API has no speed setting."""

from __future__ import annotations

import numpy as np


def speed_up(audio: np.ndarray, rate: int, factor: float) -> np.ndarray:
    """Plays `audio` `factor` times faster (1.2 = 20% faster) and keeps the voice's pitch.

    Overlap-add of short Hann-windowed pieces; each piece is taken from the input at the spot
    that best continues the previous one, which avoids the warbling of a plain cut-and-blend.
    """
    if abs(factor - 1.0) < 0.01 or len(audio) < rate // 10:
        return audio
    frame = int(0.030 * rate) // 2 * 2
    hop = frame // 2
    tol = int(0.010 * rate)
    step = hop * factor
    window = np.hanning(frame).astype(np.float32)
    padded = np.concatenate([np.zeros(tol, np.float32), audio.astype(np.float32), np.zeros(frame + tol, np.float32)])
    n_frames = int((len(audio) - frame) / step) + 2
    out = np.zeros(n_frames * hop + frame, np.float32)
    norm = np.zeros_like(out)
    prev = tol  # where the last piece started, in `padded`
    for k in range(n_frames):
        target = tol + int(round(k * step))
        if k == 0:
            start = target
        else:
            want = padded[prev + hop : prev + hop + frame]  # what the last piece would play next
            lo = max(0, target - tol)
            region = padded[lo : target + tol + frame]
            if len(region) < frame + 1 or len(want) < frame:
                break
            scores = np.correlate(region, want, mode="valid")
            start = lo + int(np.argmax(scores))
        piece = padded[start : start + frame]
        if len(piece) < frame:
            break
        out[k * hop : k * hop + frame] += piece * window
        norm[k * hop : k * hop + frame] += window
        prev = start
    end = int(len(audio) / factor)
    result = (out[:end] / np.maximum(norm[:end], 1e-3)).astype(np.float32)
    return np.clip(result, -1.0, 1.0)


class StreamStretcher:
    """speed_up() for audio that arrives in pieces (a streamed cloud reply).

    feed() takes the next piece and returns the sped-up audio that is final so far;
    finish() returns the rest. Joined together the output matches speed_up() on the whole
    clip, so streaming doesn't change how the voice sounds."""

    def __init__(self, rate: int, factor: float):
        self.factor = factor
        self.passthrough = abs(factor - 1.0) < 0.01
        self.frame = int(0.030 * rate) // 2 * 2
        self.hop = self.frame // 2
        self.tol = int(0.010 * rate)
        self.step = self.hop * factor
        self.window = np.hanning(self.frame).astype(np.float32)
        self._in = np.zeros(self.tol, np.float32)  # `padded` from speed_up, growing
        self._in_len = 0  # real input samples so far
        self._out = np.zeros(0, np.float32)
        self._norm = np.zeros(0, np.float32)
        self._emitted = 0  # output samples already returned
        self._k = 0
        self._prev = self.tol
        self._done = False

    def feed(self, audio: np.ndarray) -> np.ndarray:
        audio = audio.astype(np.float32)
        if self.passthrough:
            return audio
        self._in = np.concatenate([self._in, audio])
        self._in_len += len(audio)
        self._run(final=False)
        return self._take(self._k * self.hop)

    def finish(self) -> np.ndarray:
        if self.passthrough:
            return np.zeros(0, np.float32)
        self._in = np.concatenate([self._in, np.zeros(self.frame + self.tol, np.float32)])
        self._run(final=True)
        return self._take(int(self._in_len / self.factor))

    def _run(self, final: bool) -> None:
        f, hop, tol = self.frame, self.hop, self.tol
        n_frames = int((self._in_len - f) / self.step) + 2 if final else None
        while not self._done:
            k = self._k
            if n_frames is not None and k >= n_frames:
                break
            target = tol + int(round(k * self.step))
            # Wait for enough input to choose this piece the same way speed_up would.
            if not final and target + tol + f > len(self._in):
                break
            if k == 0:
                start = target
            else:
                want = self._in[self._prev + hop : self._prev + hop + f]
                lo = max(0, target - tol)
                region = self._in[lo : target + tol + f]
                if len(region) < f + 1 or len(want) < f:
                    self._done = True
                    break
                start = lo + int(np.argmax(np.correlate(region, want, mode="valid")))
            piece = self._in[start : start + f]
            if len(piece) < f:
                self._done = True
                break
            need = k * hop + f
            if len(self._out) < need:
                grow = need - len(self._out)
                self._out = np.concatenate([self._out, np.zeros(grow, np.float32)])
                self._norm = np.concatenate([self._norm, np.zeros(grow, np.float32)])
            self._out[k * hop : need] += piece * self.window
            self._norm[k * hop : need] += self.window
            self._prev = start
            self._k += 1

    def _take(self, upto: int) -> np.ndarray:
        upto = min(upto, len(self._out))
        if upto <= self._emitted:
            return np.zeros(0, np.float32)
        a, b = self._emitted, upto
        chunk = self._out[a:b] / np.maximum(self._norm[a:b], 1e-3)
        self._emitted = upto
        return np.clip(chunk, -1.0, 1.0).astype(np.float32)
