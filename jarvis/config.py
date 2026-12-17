"""Loads config.toml into typed settings."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.toml"
LOG_DIR = PROJECT_ROOT / "logs"
MODELS_DIR = PROJECT_ROOT / "models"


@dataclass
class AudioConfig:
    input_device: str | None = None


@dataclass
class WakeConfig:
    model: str = "hey_jarvis"
    threshold: float = 0.5
    cooldown_s: float = 1.5
    chime: bool = True
    # Also wake on "Jarvis" alone (an extra small detector), with its own threshold.
    bare_jarvis: bool = False
    bare_threshold: float = 0.5
    # After `jarvis wake train`: a wake must also sound like you.
    verifier: bool = True
    verifier_threshold: float = 0.5
    # Frames (80 ms) to wait for the score to peak before deciding.
    peak_frames: int = 2

    def __post_init__(self) -> None:
        for name in ("threshold", "bare_threshold", "verifier_threshold"):
            if not 0 < getattr(self, name) < 1:
                raise ValueError(f"wake.{name} must be between 0 and 1")
        if not 0 <= self.peak_frames <= 5:
            raise ValueError("wake.peak_frames should be 0 to 5")


@dataclass
class RecordConfig:
    vad_threshold: float = 0.5
    start_timeout_s: float = 4.0
    end_silence_s: float = 0.7
    max_s: float = 10.0


@dataclass
class SttConfig:
    model: str = "small.en"
    compute_type: str = "int8"
    cpu_threads: int = 4
    beam_size: int = 1
    vocabulary: list[str] = field(default_factory=list)
    # Add installed Steam game names (most recently played first) to the vocabulary.
    add_game_names: bool = True
    max_game_names: int = 30


@dataclass
class RepliesConfig:
    mode: str = "smart"
    voice: str = "en_GB-alan-medium"
    volume: float = 0.8
    speed: float = 1.0

    def __post_init__(self) -> None:
        if self.mode not in {"smart", "quiet", "talkative"}:
            raise ValueError(f"replies.mode must be smart, quiet or talkative, not {self.mode!r}")
        if not 0 < self.speed <= 3:
            raise ValueError("replies.speed should be between 0.5 (slow) and 2 (fast)")


@dataclass
class HotkeysConfig:
    mute_listening: str = "<ctrl>+<alt>+m"
    push_to_talk: str = "<ctrl>+<alt>+j"


@dataclass
class DiscordConfig:
    mute_mic_while_listening: bool = False


@dataclass
class Config:
    audio: AudioConfig
    wake: WakeConfig
    record: RecordConfig
    stt: SttConfig
    replies: RepliesConfig
    hotkeys: HotkeysConfig
    discord: DiscordConfig
    # Sections used from phase 3 on, kept as plain dicts until their tools exist.
    voicemeeter: dict[str, str]
    spotify: dict[str, Any]
    apps: dict[str, Any]
    games: dict[str, Any]
    steam: dict[str, Any] = field(default_factory=dict)


def _build(cls, data: dict[str, Any] | None):
    data = data or {}
    known = {f.name for f in fields(cls)}
    unknown = set(data) - known
    if unknown:
        raise ValueError(f"Unknown setting(s) in [{cls.__name__}]: {', '.join(sorted(unknown))}")
    return cls(**data)


_SECTIONS = {"audio", "wake", "record", "stt", "replies", "hotkeys", "discord", "voicemeeter", "spotify", "apps", "games", "steam"}


def load_config(path: Path | str = DEFAULT_CONFIG_PATH) -> Config:
    path = Path(path)
    with path.open("rb") as f:
        raw = tomllib.load(f)
    unknown = set(raw) - _SECTIONS
    if unknown:
        raise ValueError(f"Unknown section(s) in config.toml: {', '.join(sorted(unknown))}")
    # Catch mistakes in the tool sections at start-up, not on the first voice command.
    from .tools.apps import parse_apps
    from .tools.voicemeeter import check_channels

    check_channels(dict(raw.get("voicemeeter", {})))
    parse_apps(raw.get("apps", {}))
    return Config(
        audio=_build(AudioConfig, raw.get("audio")),
        wake=_build(WakeConfig, raw.get("wake")),
        record=_build(RecordConfig, raw.get("record")),
        stt=_build(SttConfig, raw.get("stt")),
        replies=_build(RepliesConfig, raw.get("replies")),
        hotkeys=_build(HotkeysConfig, raw.get("hotkeys")),
        discord=_build(DiscordConfig, raw.get("discord")),
        voicemeeter=raw.get("voicemeeter", {}),
        spotify=raw.get("spotify", {}),
        apps=raw.get("apps", {}),
        games=raw.get("games", {}),
        steam=raw.get("steam", {}),
    )
