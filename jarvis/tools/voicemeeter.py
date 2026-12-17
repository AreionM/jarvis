"""Voicemeeter Banana: volume, mute and speakers/headphones switching.

Only the channels named in [voicemeeter] in config.toml can be touched.
Values are read live from Voicemeeter every time, never remembered.
"""

from __future__ import annotations

import logging
import re
import subprocess
import sys
from typing import Protocol

from .base import Result, ToolError

log = logging.getLogger(__name__)

TARGETS = ("mic", "pc_audio", "music", "speakers", "headphones")
OUTPUTS = ("speakers", "headphones", "both")
MIN_DB, MAX_DB = -60.0, 12.0
_CHANNEL = re.compile(r"^(Strip|Bus)\[(\d)\]$")
_SPOKEN = {"mic": "mic", "pc_audio": "PC audio", "music": "music", "speakers": "speakers", "headphones": "headphones"}
# Banana's process names (64-bit and 32-bit).
_PROCESSES = ("voicemeeterpro_x64.exe", "voicemeeterpro.exe")


class VoicemeeterClosed(ToolError):
    def __init__(self) -> None:
        super().__init__("Voicemeeter isn't running.")


class Mixer(Protocol):
    """The two calls Jarvis needs from the Voicemeeter Remote API."""

    def get(self, param: str) -> float: ...
    def set(self, param: str, value: float) -> None: ...


def voicemeeter_running() -> bool:
    if sys.platform != "win32":
        return False
    out = subprocess.run(
        ["tasklist", "/NH", "/FO", "CSV"], capture_output=True, text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ).stdout.lower()
    return any(f'"{p}"' in out for p in _PROCESSES)


class RemoteMixer:
    """voicemeeterlib, connected on first use. Won't start Voicemeeter by itself:
    if it's closed you hear "Voicemeeter isn't running" instead."""

    def __init__(self, kind: str = "banana"):
        self.kind = kind
        self._vm = None

    def _remote(self):
        if not voicemeeter_running():
            self.close()
            raise VoicemeeterClosed()
        if self._vm is None:
            try:
                import voicemeeterlib
            except ImportError as e:
                raise ToolError("The Voicemeeter library isn't installed (Windows only).") from e
            vm = voicemeeterlib.api(self.kind)
            vm.login()
            self._vm = vm
        return self._vm

    def get(self, param: str) -> float:
        try:
            return float(self._remote().get(param))
        except ToolError:
            raise
        except Exception as e:
            self.close()
            raise ToolError("Voicemeeter didn't answer.") from e

    def set(self, param: str, value: float) -> None:
        try:
            self._remote().set(param, value)
        except ToolError:
            raise
        except Exception as e:
            self.close()
            raise ToolError("Voicemeeter didn't answer.") from e

    def close(self) -> None:
        if self._vm is not None:
            try:
                self._vm.logout()
            except Exception:
                pass
            self._vm = None


def check_channels(channels: dict[str, str]) -> dict[str, str]:
    unknown = set(channels) - set(TARGETS)
    if unknown:
        raise ValueError(f"Unknown name(s) in [voicemeeter]: {', '.join(sorted(unknown))}")
    for name, ch in channels.items():
        if not _CHANNEL.match(ch):
            raise ValueError(f'[voicemeeter] {name} = "{ch}" should look like "Strip[3]" or "Bus[0]"')
    for name in ("speakers", "headphones"):
        if name in channels and not channels[name].startswith("Bus"):
            raise ValueError(f"[voicemeeter] {name} must be a Bus (an output)")
    return channels


class Voicemeeter:
    def __init__(self, channels: dict[str, str], mixer: Mixer | None = None):
        self.channels = check_channels(dict(channels))
        self.mixer = mixer or RemoteMixer()

    def _channel(self, target: str) -> str:
        if target not in self.channels:
            raise ToolError(f"{_SPOKEN.get(target, target)} isn't set up in config.toml.")
        return self.channels[target]

    def gain(self, target: str) -> float:
        return round(self.mixer.get(f"{self._channel(target)}.Gain"), 1)

    def set_volume(self, target: str, change_db: float | None = None, level_db: float | None = None) -> Result:
        if (change_db is None) == (level_db is None):
            raise ToolError("Give either a change or a level.")
        ch = self._channel(target)
        current = self.mixer.get(f"{ch}.Gain")
        new = level_db if level_db is not None else current + change_db  # type: ignore[operator]
        new = round(max(MIN_DB, min(MAX_DB, float(new))), 1)
        self.mixer.set(f"{ch}.Gain", new)
        news = new in (MIN_DB, MAX_DB) and new != level_db
        msg = f"{_cap(_SPOKEN[target])} at {new:g} dB" + (" (that's the limit)" if news else "")
        return Result.done(msg, news=news, target=target, before=round(current, 1), after=new)

    def mute(self, target: str, on: bool) -> Result:
        ch = self._channel(target)
        self.mixer.set(f"{ch}.Mute", 1.0 if on else 0.0)
        word = "muted" if on else "unmuted"
        return Result.done(f"{_cap(_SPOKEN[target])} {word}", target=target, muted=on)

    def is_muted(self, target: str) -> bool:
        return self.mixer.get(f"{self._channel(target)}.Mute") >= 0.5

    def output(self, where: str) -> Result:
        """Send PC audio (and music, if it has its own strip) to speakers, headphones or both."""
        if where not in OUTPUTS:
            raise ToolError(f"Unknown output {where!r}.")
        buses = {name: _bus_letter(self._channel(name)) for name in ("speakers", "headphones")}
        strips = sorted({self.channels[s] for s in ("pc_audio", "music") if s in self.channels})
        if not strips:
            raise ToolError("pc_audio isn't set up in config.toml.")
        for strip in strips:
            self.mixer.set(f"{strip}.{buses['speakers']}", 1.0 if where in ("speakers", "both") else 0.0)
            self.mixer.set(f"{strip}.{buses['headphones']}", 1.0 if where in ("headphones", "both") else 0.0)
        msg = {"speakers": "Sound on speakers", "headphones": "Sound on headphones", "both": "Sound on both"}[where]
        return Result.done(msg, where=where)

    def status(self) -> dict[str, dict[str, str | float | bool]]:
        out: dict[str, dict[str, str | float | bool]] = {}
        for name, ch in self.channels.items():
            out[name] = {"channel": ch, "gain_db": self.gain(name), "muted": self.is_muted(name)}
        return out


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def _bus_letter(bus: str) -> str:
    """Bus[0] -> A1, Bus[1] -> A2, Bus[2] -> A3 on Banana (Bus[3]/[4] are B1/B2)."""
    m = _CHANNEL.match(bus)
    if not m or m[1] != "Bus":
        raise ToolError(f"{bus} isn't a bus.")
    i = int(m[2])
    return f"A{i + 1}" if i < 3 else f"B{i - 2}"
