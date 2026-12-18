"""Speech-to-text on the CPU.

Two engines, picked by `[stt] engine`:

- "parakeet" (default): NVIDIA's Parakeet TDT 0.6B v2 (int8) run by sherpa-onnx. Its time
  grows with the length of what you said, so a two-second command takes about 0.15-0.3 s.
  The model (~480 MB download, ~650 MB on disk) lives in models/stt/, fetched with
  `uv run jarvis stt download`.
- "whisper": faster-whisper. Whisper always works on a 30-second window however short the
  command, which is why small.en took ~1.9 s per command on the Ryzen. Kept as the fallback,
  and used whenever the Parakeet model isn't downloaded.

Measured in the cloud sandbox (4 threads, 18 synthetic commands, ~1.8 s each): Parakeet
157 ms and 5 word errors in 68 (all spellings of game names that fuzzy matching still finds),
Moonshine base 119 ms with 10 errors (mishears "mute my mic"), Whisper base.en (ONNX, no
prompt) 167 ms with 3 errors but "Helldivers 2" came out as "Haldevas 2", which matches
"Hades II". Details in docs/speed.md.
"""

from __future__ import annotations

import hashlib
import logging
import re
import shutil
import tarfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

import numpy as np

from .config import MODELS_DIR, SttConfig

log = logging.getLogger(__name__)

STT_DIR = MODELS_DIR / "stt"
PARAKEET_NAME = "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8"
PARAKEET_DIR = STT_DIR / PARAKEET_NAME
PARAKEET_URL = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/{PARAKEET_NAME}.tar.bz2"
PARAKEET_SHA256 = "6fc4426b54aa549a0019b8a75b8dea59164e71790a37ac56a045ad57f915f714"
PARAKEET_FILES = ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt")


class SpeechToText(Protocol):
    label: str

    def transcribe(self, audio: np.ndarray) -> tuple[str, float]:
        """int16 mono 16 kHz in; (text, seconds taken) out."""
        ...


def parakeet_ready(folder: Path = PARAKEET_DIR) -> bool:
    return all((folder / f).exists() for f in PARAKEET_FILES)


def load_transcriber(cfg: SttConfig, out: Callable[[str], None] | None = None) -> SpeechToText:
    """The engine [stt] asks for, or Whisper if Parakeet isn't downloaded yet."""
    if cfg.engine == "parakeet":
        if parakeet_ready():
            try:
                return ParakeetTranscriber(cfg)
            except Exception as e:  # damaged download, missing runtime: Whisper still works
                log.exception("Parakeet failed to load")
                msg = f"The fast speech model didn't load ({e}), so Jarvis uses Whisper. Try: uv run jarvis stt download --again"
                if out:
                    out(msg)
                return WhisperTranscriber(cfg)
        msg = "The fast speech model isn't downloaded, so Jarvis uses Whisper. Run: uv run jarvis stt download"
        log.warning(msg)
        if out:
            out(msg)
    return WhisperTranscriber(cfg)


class ParakeetTranscriber:
    def __init__(self, cfg: SttConfig, folder: Path = PARAKEET_DIR):
        import sherpa_onnx

        start = time.perf_counter()
        self._rec = sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=str(folder / "encoder.int8.onnx"),
            decoder=str(folder / "decoder.int8.onnx"),
            joiner=str(folder / "joiner.int8.onnx"),
            tokens=str(folder / "tokens.txt"),
            model_type="nemo_transducer",
            num_threads=cfg.cpu_threads,
        )
        self.label = "Parakeet"
        # The first decode builds the model's kernels; do it now, not on your first command.
        self.transcribe(np.zeros(8000, dtype=np.int16))
        log.info("Parakeet loaded in %.1fs", time.perf_counter() - start)

    def transcribe(self, audio: np.ndarray) -> tuple[str, float]:
        start = time.perf_counter()
        stream = self._rec.create_stream()
        stream.accept_waveform(16000, audio.astype(np.float32) / 32768.0)
        self._rec.decode_stream(stream)
        return clean_text(stream.result.text), time.perf_counter() - start


def clean_text(text: str) -> str:
    """Drop the model's <unk> marks ("Notepad<unk>" for "Notepad++") and stray spaces."""
    return re.sub(r"\s+", " ", text.replace("<unk>", " ")).strip()


class WhisperTranscriber:
    def __init__(self, cfg: SttConfig):
        from faster_whisper import WhisperModel

        start = time.perf_counter()
        # First run downloads the model (~250 MB for small.en) into the Hugging Face cache.
        self._model = WhisperModel(
            cfg.model, device="cpu", compute_type=cfg.compute_type, cpu_threads=cfg.cpu_threads
        )
        self.label = f"Whisper {cfg.model}"
        self._beam_size = cfg.beam_size
        # A short prompt of expected words makes names like "Voicemeeter" land correctly.
        self._prompt = ", ".join(cfg.vocabulary) + "." if cfg.vocabulary else None
        log.info("Whisper %s loaded in %.1fs", cfg.model, time.perf_counter() - start)

    def transcribe(self, audio: np.ndarray) -> tuple[str, float]:
        """Returns (text, seconds taken)."""
        start = time.perf_counter()
        samples = audio.astype(np.float32) / 32768.0
        segments, _ = self._model.transcribe(
            samples,
            language="en",
            beam_size=self._beam_size,
            initial_prompt=self._prompt,
            condition_on_previous_text=False,
            # One pass only: the default retries at higher temperatures when unsure, which can double the time.
            temperature=0.0,
            max_new_tokens=64,
            without_timestamps=True,
            vad_filter=False,  # we already trimmed to the spoken part
        )
        text = " ".join(s.text.strip() for s in segments).strip()
        return text, time.perf_counter() - start


# Kept for older callers and scripts.
Transcriber = WhisperTranscriber


def download_parakeet(folder: Path = STT_DIR, out: Callable[[str], None] = print,
                      url: str = PARAKEET_URL, sha256: str = PARAKEET_SHA256, again: bool = False) -> Path:
    """Fetch and unpack the Parakeet model into models/stt/. Checks the archive's SHA-256
    and only unpacks the four files Jarvis uses."""
    import httpx

    target = folder / PARAKEET_NAME
    if again and target.exists():
        shutil.rmtree(target)
    if parakeet_ready(target):
        out(f"Already downloaded: {target}")
        return target
    folder.mkdir(parents=True, exist_ok=True)
    archive = folder / f"{PARAKEET_NAME}.tar.bz2.part"
    out("Downloading the speech model (about 480 MB, once)...")
    digest = hashlib.sha256()
    with httpx.stream("GET", url, follow_redirects=True, timeout=60) as r:
        r.raise_for_status()
        total = int(r.headers.get("content-length") or 0)
        done = shown = 0
        with archive.open("wb") as f:
            for chunk in r.iter_bytes(1 << 20):
                f.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                if total and done * 10 // total > shown:
                    shown = done * 10 // total
                    out(f"  {shown * 10}%")
    if digest.hexdigest() != sha256:
        archive.unlink(missing_ok=True)
        raise RuntimeError("The download didn't match the expected checksum; nothing was installed. Try again.")
    out("Unpacking...")
    # Unpack beside the target and move it into place at the end, so an interrupted unpack
    # never leaves a folder that looks complete.
    staging = folder / f"{PARAKEET_NAME}.unpacking"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    with tarfile.open(archive, "r:bz2") as tar:
        for member in tar.getmembers():
            name = Path(member.name).name
            if member.isfile() and name in PARAKEET_FILES:
                src = tar.extractfile(member)
                assert src is not None
                with src, (staging / name).open("wb") as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
    archive.unlink(missing_ok=True)
    if not parakeet_ready(staging):
        shutil.rmtree(staging)
        raise RuntimeError("The archive didn't contain the expected model files.")
    if target.exists():
        shutil.rmtree(target)
    staging.replace(target)
    out(f"Done: {target}")
    return target
