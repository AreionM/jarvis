"""Kokoro: a local neural voice (82M parameters, int8) that sounds more natural than Piper,
with several British male voices. Runs on the CPU. Model files live in models/kokoro/."""

from __future__ import annotations

import logging
from pathlib import Path

import numpy as np

from ..config import MODELS_DIR
from . import TTSError

log = logging.getLogger(__name__)

KOKORO_DIR = MODELS_DIR / "kokoro"
MODEL_FILE = "kokoro-v1.0.int8.onnx"
VOICES_FILE = "voices-v1.0.bin"
_RELEASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
THREADS = 4  # same cap as Whisper, to leave room for games


def download_model(folder: Path = KOKORO_DIR, out=print) -> Path:
    import httpx

    folder.mkdir(parents=True, exist_ok=True)
    for name in (MODEL_FILE, VOICES_FILE):
        target = folder / name
        if target.exists():
            continue
        out(f"Downloading {name} ...")
        tmp = target.with_suffix(target.suffix + ".part")
        with httpx.stream("GET", _RELEASE + name, follow_redirects=True, timeout=60) as r:
            r.raise_for_status()
            with tmp.open("wb") as f:
                for chunk in r.iter_bytes(1 << 20):
                    f.write(chunk)
        tmp.replace(target)
    return folder


class KokoroEngine:
    name = "kokoro"

    def __init__(self, voice: str = "bm_george", speed: float = 1.0, folder: Path = KOKORO_DIR):
        self.voice = voice
        self.speed = speed
        self.model_path = folder / MODEL_FILE
        self.voices_path = folder / VOICES_FILE
        self._kokoro = None

    def problem(self) -> str | None:
        if self.model_path.exists() and self.voices_path.exists():
            return None
        return "The Kokoro voice isn't downloaded. Run `uv run jarvis voice download kokoro`."

    def _load(self):
        if self._kokoro is None:
            import onnxruntime as ort
            from kokoro_onnx import Kokoro

            opts = ort.SessionOptions()
            opts.intra_op_num_threads = THREADS
            session = ort.InferenceSession(str(self.model_path), opts, providers=["CPUExecutionProvider"])
            self._kokoro = Kokoro.from_session(session, str(self.voices_path))
            log.info("Kokoro loaded (voice %s)", self.voice)
        return self._kokoro

    def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        try:
            k = self._load()
            lang = "en-gb" if self.voice[:1] == "b" else "en-us"
            audio, rate = k.create(text, voice=self.voice, speed=self.speed, lang=lang)
        except Exception as e:
            raise TTSError(f"Kokoro failed: {e}") from e
        return np.asarray(audio, dtype=np.float32), int(rate)
