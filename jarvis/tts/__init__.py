"""Spoken-reply voice engines you can swap: Piper and Kokoro run on this PC, ElevenLabs and
Cartesia run in the cloud (keys in Credential Manager, never in files).

An engine turns text into audio. `Speaker` (jarvis/speech.py) plays it and falls back to the
local engine when a cloud one can't be reached. `VoiceState` remembers which voice you picked
by voice command, so it survives a restart.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np

from ..config import PROJECT_ROOT, RepliesConfig

log = logging.getLogger(__name__)

STATE_FILE = PROJECT_ROOT / "state" / "voice.json"

LOCAL_ENGINES = ("piper", "kokoro")
CLOUD_ENGINES = ("elevenlabs", "cartesia")
ENGINES = LOCAL_ENGINES + CLOUD_ENGINES

# What you can say after "change your voice to ...". Engine names work too.
PRESETS: dict[str, tuple[str, str]] = {
    "george": ("kokoro", "bm_george"),
    "daniel": ("kokoro", "bm_daniel"),
    "lewis": ("kokoro", "bm_lewis"),
    "fable": ("kokoro", "bm_fable"),
    "emma": ("kokoro", "bf_emma"),
    "isabella": ("kokoro", "bf_isabella"),
    "alice": ("kokoro", "bf_alice"),
    "lily": ("kokoro", "bf_lily"),
    "alan": ("piper", "en_GB-alan-medium"),
}
_ALIASES = {"eleven labs": "elevenlabs", "eleven": "elevenlabs", "11 labs": "elevenlabs", "11labs": "elevenlabs",
            "kokoru": "kokoro", "coco": "kokoro", "cocoro": "kokoro", "piper": "piper", "cartesia": "cartesia",
            "local": "local", "offline": "local"}


class TTSError(Exception):
    """A voice engine couldn't produce speech. The message is safe to say out loud."""


class Engine(Protocol):
    name: str
    voice: str

    def problem(self) -> str | None:
        """Why this engine can't speak right now (missing model or key), or None if it's ready."""

    def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        """Float32 mono audio in -1..1 and its sample rate. Raises TTSError."""


def default_voice(cfg: RepliesConfig, engine: str) -> str:
    return cfg.voice_for(engine)


def make_engine(name: str, voice: str, cfg: RepliesConfig) -> Engine:
    if name == "piper":
        from .piper import PiperEngine

        return PiperEngine(voice, cfg.speed)
    if name == "kokoro":
        from .kokoro import KokoroEngine

        return KokoroEngine(voice, cfg.speed)
    if name == "elevenlabs":
        from .elevenlabs import ElevenLabsEngine

        return ElevenLabsEngine(voice, cfg.speed, cfg.elevenlabs_model, cfg.cloud_timeout_s)
    if name == "cartesia":
        from .cartesia import CartesiaEngine

        return CartesiaEngine(voice, cfg.speed, cfg.cartesia_model, cfg.cloud_timeout_s)
    raise ValueError(f"Unknown voice engine {name!r}; choose from {', '.join(ENGINES)}.")


@dataclass(frozen=True)
class Choice:
    engine: str
    voice: str

    @property
    def label(self) -> str:
        return f"{self.engine} {self.voice}" if self.voice else self.engine


def resolve(spoken: str, cfg: RepliesConfig) -> Choice | None:
    """Turns "kokoro", "eleven labs", "george" or "kokoro george" into an engine and voice."""
    from ..fuzzy import normalize

    t = normalize(spoken)
    t = t.replace(" voice", "").replace("voice ", "").strip()
    if not t:
        return None
    t = _ALIASES.get(t, t)
    if t == "local":
        local = cfg.fallback if cfg.fallback != "none" else "piper"
        return Choice(local, cfg.voice_for(local))
    if t in ENGINES:
        return Choice(t, cfg.voice_for(t))
    if t in PRESETS:
        return Choice(*PRESETS[t])
    words = t.split()
    if len(words) == 2:  # "kokoro george"
        engine = _ALIASES.get(words[0], words[0])
        if engine in ENGINES:
            preset = PRESETS.get(words[1])
            if preset and preset[0] == engine:
                return Choice(*preset)
            if engine in CLOUD_ENGINES or engine == "piper":
                return None
    for name, (engine, voice) in PRESETS.items():  # a name inside a longer phrase
        if name in words:
            return Choice(engine, voice)
    return None


class VoiceState:
    """The voice in use. Starts from config.toml; a voice command overrides it and is remembered."""

    def __init__(self, cfg: RepliesConfig, path: Path = STATE_FILE):
        self.cfg = cfg
        self.path = path
        self.choice = Choice(cfg.engine, cfg.voice_for(cfg.engine))
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            engine, voice = str(data["engine"]), str(data["voice"])
            if engine in ENGINES:
                self.choice = Choice(engine, voice)
                log.info("Using the voice you chose by command (%s); delete %s to go back to config.toml",
                         self.choice.label, self.path)
        except (OSError, ValueError, KeyError):
            pass

    def set(self, choice: Choice) -> None:
        self.choice = choice
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"engine": choice.engine, "voice": choice.voice}), encoding="utf-8")
            tmp.replace(self.path)
        except OSError as e:
            log.warning("Couldn't remember the voice choice: %s", e)

    def cycle(self, choices: list[Choice]) -> Choice:
        """The next voice in the list after the current one."""
        if self.choice in choices:
            return choices[(choices.index(self.choice) + 1) % len(choices)]
        return choices[0]
