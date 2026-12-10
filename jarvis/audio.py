"""Microphone capture, wake-word detection and command recording.

Everything here works on 16 kHz mono int16 audio in 80 ms frames (1280 samples),
which is what openWakeWord expects.
"""

from __future__ import annotations

import logging
import math
import queue
import warnings
from dataclasses import dataclass
from enum import Enum

import numpy as np

log = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
FRAME_SAMPLES = 1280  # 80 ms
FRAME_S = FRAME_SAMPLES / SAMPLE_RATE

# Host APIs in order of preference. WASAPI with auto-convert lets Windows resample
# the mic to 16 kHz; MME always resamples but truncates names to 31 characters.
_HOSTAPI_PREFERENCE = ["Windows WASAPI", "MME", "Windows DirectSound"]


# ---------------------------------------------------------------------------
# Devices
# ---------------------------------------------------------------------------


@dataclass
class InputDevice:
    index: int
    name: str
    hostapi: str
    default_samplerate: float


def list_input_devices() -> list[InputDevice]:
    import sounddevice as sd

    hostapis = sd.query_hostapis()
    devices = []
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0:
            devices.append(
                InputDevice(i, d["name"], hostapis[d["hostapi"]]["name"], d["default_samplerate"])
            )
    return devices


def pick_device(devices: list[InputDevice], name_part: str | None) -> InputDevice | None:
    """Pick the device whose name contains name_part, preferring WASAPI, then MME."""
    if not name_part:
        return None  # system default
    matches = [d for d in devices if name_part.lower() in d.name.lower()]
    if not matches:
        names = sorted({d.name for d in devices})
        raise LookupError(
            f"No input device matching {name_part!r}. Available: " + "; ".join(names)
        )

    def rank(d: InputDevice) -> int:
        try:
            return _HOSTAPI_PREFERENCE.index(d.hostapi)
        except ValueError:
            return len(_HOSTAPI_PREFERENCE)

    return min(matches, key=rank)


# ---------------------------------------------------------------------------
# Mic stream
# ---------------------------------------------------------------------------


class MicStream:
    """Reads the mic in a background callback and hands out 80 ms frames."""

    def __init__(self, device_name: str | None):
        import sounddevice as sd

        self._sd = sd
        self.device = pick_device(list_input_devices(), device_name)
        self._queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=200)  # ~16 s
        self.dropped_frames = 0
        self._stream = self._open()

    def _open(self):
        sd = self._sd
        index = self.device.index if self.device else None
        extra = None
        if self.device and self.device.hostapi == "Windows WASAPI":
            extra = sd.WasapiSettings(auto_convert=True)
        stream = sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype="int16",
            blocksize=FRAME_SAMPLES,
            device=index,
            extra_settings=extra,
            callback=self._callback,
        )
        label = f"{self.device.name} ({self.device.hostapi})" if self.device else "system default"
        log.info("Mic: %s", label)
        return stream

    def _callback(self, indata, frames, time_info, status) -> None:
        if status:
            log.debug("Mic status: %s", status)
        try:
            self._queue.put_nowait(indata[:, 0].copy())
        except queue.Full:
            self.dropped_frames += 1

    def __enter__(self) -> "MicStream":
        self._stream.start()
        return self

    def __exit__(self, *exc) -> None:
        self._stream.stop()
        self._stream.close()

    def read(self, timeout: float = 2.0) -> np.ndarray:
        return self._queue.get(timeout=timeout)

    def clear(self) -> None:
        """Throw away audio that piled up while we were busy (e.g. transcribing)."""
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                return


# ---------------------------------------------------------------------------
# Wake word
# ---------------------------------------------------------------------------


class WakeWord:
    def __init__(self, model_name: str, threshold: float, cooldown_s: float):
        import openwakeword

        if model_name not in openwakeword.models:
            raise ValueError(
                f"Unknown wake word model {model_name!r}. "
                f"Built in: {', '.join(openwakeword.models)}"
            )
        path = openwakeword.models[model_name]["model_path"]
        with warnings.catch_warnings():
            # openWakeWord asks for CUDA first; on an AMD PC that only produces a warning.
            warnings.filterwarnings("ignore", message=".*CUDAExecutionProvider.*")
            self._model = openwakeword.Model(wakeword_model_paths=[path])
        self._label = next(iter(self._model.models))
        self.threshold = threshold
        self._cooldown_frames = int(cooldown_s / FRAME_S)
        self._ignore = 0

    def score(self, frame: np.ndarray) -> float:
        return float(self._model.predict(frame)[self._label])

    def detect(self, frame: np.ndarray) -> float | None:
        """Feed one frame. Returns the score if the wake word fired, else None."""
        s = self.score(frame)
        if self._ignore > 0:
            self._ignore -= 1
            return None
        return s if s >= self.threshold else None

    def start_cooldown(self) -> None:
        # The model's feature window still holds "jarvis" for a moment after it fires,
        # so keep feeding audio but ignore detections for a short while.
        self._model.reset()
        self._ignore = self._cooldown_frames


# ---------------------------------------------------------------------------
# Recording a command
# ---------------------------------------------------------------------------


class Status(Enum):
    CONTINUE = "continue"
    DONE = "done"  # spoke, then went quiet
    NO_SPEECH = "no_speech"  # never started talking
    MAX_LENGTH = "max_length"  # talked past the cap


class Endpointer:
    """Decides when a spoken command has ended, from per-frame speech yes/no."""

    def __init__(self, frame_s: float, start_timeout_s: float, end_silence_s: float, max_s: float):
        self.frame_s = frame_s
        self.start_timeout_s = start_timeout_s
        self.end_silence_s = end_silence_s
        self.max_s = max_s
        self.elapsed = 0.0
        self.heard_speech = False
        self._silence = 0.0

    def update(self, is_speech: bool) -> Status:
        self.elapsed += self.frame_s
        if is_speech:
            self.heard_speech = True
            self._silence = 0.0
        elif self.heard_speech:
            self._silence += self.frame_s

        # Small epsilon so float drift in the running sums can't add an extra frame.
        eps = 1e-6
        if self.heard_speech and self._silence >= self.end_silence_s - eps:
            return Status.DONE
        if not self.heard_speech and self.elapsed >= self.start_timeout_s - eps:
            return Status.NO_SPEECH
        if self.elapsed >= self.max_s - eps:
            return Status.MAX_LENGTH
        return Status.CONTINUE


class SpeechDetector:
    """Silero VAD (bundled with openWakeWord)."""

    def __init__(self, threshold: float):
        from openwakeword import VAD

        self._vad = VAD()
        self.threshold = threshold

    def reset(self) -> None:
        self._vad.reset_states()

    def is_speech(self, frame: np.ndarray) -> bool:
        return float(self._vad.predict(frame, frame_size=FRAME_SAMPLES // 2)) >= self.threshold


@dataclass
class Recording:
    audio: np.ndarray  # int16, 16 kHz
    status: Status

    @property
    def seconds(self) -> float:
        return len(self.audio) / SAMPLE_RATE


def record_command(mic: MicStream, vad: SpeechDetector, endpointer: Endpointer) -> Recording:
    vad.reset()
    frames: list[np.ndarray] = []
    while True:
        frame = mic.read()
        frames.append(frame)
        status = endpointer.update(vad.is_speech(frame))
        if status is not Status.CONTINUE:
            # Trim trailing silence but keep a little so the last word isn't clipped.
            if status is Status.DONE:
                silence_frames = math.ceil(endpointer.end_silence_s / FRAME_S - 1e-6)
                keep = len(frames) - silence_frames + 2
                frames = frames[: max(keep, 1)]
            return Recording(np.concatenate(frames), status)


# ---------------------------------------------------------------------------
# Chime
# ---------------------------------------------------------------------------


def _tone(freqs: list[float], ms: int = 90, volume: float = 0.18, rate: int = 44_100) -> np.ndarray:
    parts = []
    for f in freqs:
        t = np.arange(int(rate * ms / 1000)) / rate
        wave = np.sin(2 * np.pi * f * t)
        fade = np.minimum(1, np.minimum(t, t[::-1]) / 0.01)  # 10 ms fade in/out, no clicks
        parts.append(wave * fade)
    return (np.concatenate(parts) * volume).astype(np.float32)


CHIMES = {
    "wake": _tone([880, 1320]),
    "ok": _tone([1320]),
    "fail": _tone([660, 440]),
}


def play_chime(kind: str) -> None:
    """Non-blocking; plays on the default output (Voicemeeter)."""
    try:
        import sounddevice as sd

        sd.play(CHIMES[kind], 44_100)
    except Exception as e:  # a missing chime should never stop Jarvis
        log.warning("Chime failed: %s", e)
