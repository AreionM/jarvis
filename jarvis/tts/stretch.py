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
