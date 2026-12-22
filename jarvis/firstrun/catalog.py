"""Well-known Windows apps the setup screen can find and offer to add to [apps].

Each entry is a spoken name, places the program usually lives (with Windows %VARS%, tried in
order), the process to close (when it differs from the program that starts it) and nicknames.
Only programs that exist on this PC are offered. Built-in Windows tools are always there.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class KnownApp:
    name: str
    paths: tuple[str, ...]  # program path (may carry arguments after the quoted exe)
    process: str = ""
    also: tuple[str, ...] = ()
    builtin: bool = False  # part of Windows: offered without looking for it
    kind: str = "app"  # app | game launcher | browser | tool


@dataclass
class FoundApp:
    name: str
    command: str
    process: str = ""
    also: list[str] = field(default_factory=list)
    kind: str = "app"

    def as_dict(self) -> dict[str, object]:
        return {"name": self.name, "command": self.command, "process": self.process, "also": self.also,
                "kind": self.kind}


CATALOG: tuple[KnownApp, ...] = (
    KnownApp("discord", ('"%LOCALAPPDATA%\\Discord\\Update.exe" --processStart Discord.exe',), "Discord.exe"),
    KnownApp("spotify", ('"%APPDATA%\\Spotify\\Spotify.exe"',)),
    KnownApp("steam", ('"%ProgramFiles(x86)%\\Steam\\steam.exe"', '"%ProgramFiles%\\Steam\\steam.exe"'),
             kind="game launcher"),
    KnownApp("epic games", ('"%ProgramFiles(x86)%\\Epic Games\\Launcher\\Portal\\Binaries\\Win64\\EpicGamesLauncher.exe"',
                            '"%ProgramFiles%\\Epic Games\\Launcher\\Portal\\Binaries\\Win64\\EpicGamesLauncher.exe"'),
             also=("epic",), kind="game launcher"),
    KnownApp("battle net", ('"%ProgramFiles(x86)%\\Battle.net\\Battle.net Launcher.exe"',),
             "Battle.net.exe", also=("battlenet", "blizzard"), kind="game launcher"),
    KnownApp("ea app", ('"%ProgramFiles%\\Electronic Arts\\EA Desktop\\EA Desktop\\EALauncher.exe"',),
             "EADesktop.exe", also=("ea",), kind="game launcher"),
    KnownApp("ubisoft connect", ('"%ProgramFiles(x86)%\\Ubisoft\\Ubisoft Game Launcher\\UbisoftConnect.exe"',),
             also=("ubisoft",), kind="game launcher"),
    KnownApp("chrome", ('"%ProgramFiles%\\Google\\Chrome\\Application\\chrome.exe"',
                        '"%LOCALAPPDATA%\\Google\\Chrome\\Application\\chrome.exe"'), also=("google chrome",),
             kind="browser"),
    KnownApp("firefox", ('"%ProgramFiles%\\Mozilla Firefox\\firefox.exe"',), kind="browser"),
    KnownApp("edge", ('"%ProgramFiles(x86)%\\Microsoft\\Edge\\Application\\msedge.exe"',
                      '"%ProgramFiles%\\Microsoft\\Edge\\Application\\msedge.exe"'), also=("microsoft edge",),
             kind="browser"),
    KnownApp("opera gx", ('"%LOCALAPPDATA%\\Programs\\Opera GX\\opera.exe"',), also=("opera",), kind="browser"),
    KnownApp("brave", ('"%ProgramFiles%\\BraveSoftware\\Brave-Browser\\Application\\brave.exe"',
                       '"%LOCALAPPDATA%\\BraveSoftware\\Brave-Browser\\Application\\brave.exe"'), kind="browser"),
    KnownApp("obs", ('"%ProgramFiles%\\obs-studio\\bin\\64bit\\obs64.exe"',), also=("obs studio",)),
    KnownApp("medal", ('"%LOCALAPPDATA%\\Medal\\current\\Medal.exe"',)),
    KnownApp("vs code", ('"%LOCALAPPDATA%\\Programs\\Microsoft VS Code\\Code.exe"',
                         '"%ProgramFiles%\\Microsoft VS Code\\Code.exe"'), also=("visual studio code", "code")),
    KnownApp("notepad plus plus", ('"%ProgramFiles%\\Notepad++\\notepad++.exe"',), also=("notepad++",)),
    KnownApp("voicemeeter", ('"%ProgramFiles(x86)%\\VB\\Voicemeeter\\voicemeeterpro.exe"',
                             '"%ProgramFiles(x86)%\\VB\\Voicemeeter\\voicemeeter.exe"')),
    KnownApp("whatsapp", ('"%LOCALAPPDATA%\\WhatsApp\\WhatsApp.exe"',)),
    KnownApp("telegram", ('"%APPDATA%\\Telegram Desktop\\Telegram.exe"',)),
    KnownApp("task manager", ("taskmgr.exe",), builtin=True, kind="tool"),
    KnownApp("calculator", ("calc.exe",), "CalculatorApp.exe", builtin=True, kind="tool"),
    KnownApp("notepad", ("notepad.exe",), builtin=True, kind="tool"),
    KnownApp("file explorer", ("explorer.exe",), also=("explorer", "files"), builtin=True, kind="tool"),
    KnownApp("paint", ("mspaint.exe",), builtin=True, kind="tool"),
)


def _expand(text: str, env: Mapping[str, str]) -> str:
    return re.sub(r"%([^%]+)%", lambda m: env.get(m[1], m[0]), text)


def _program(command: str) -> str:
    """The program part of a command line: the quoted path, or the first word."""
    command = command.strip()
    if command.startswith('"'):
        end = command.find('"', 1)
        return command[1:end] if end > 0 else command[1:]
    return command.split(" ", 1)[0]


def find_installed(env: Mapping[str, str] | None = None, exists=os.path.isfile,
                   catalog: tuple[KnownApp, ...] = CATALOG) -> list[FoundApp]:
    """The catalog apps present on this PC, in catalog order. Commands keep their %VARS% so the
    config stays readable and works if the user folder moves."""
    env = os.environ if env is None else env
    found = []
    for app in catalog:
        for path in app.paths:
            program = _expand(_program(path), env)
            if app.builtin or ("%" not in program and exists(program)):
                found.append(FoundApp(app.name, path, app.process, list(app.also), app.kind))
                break
    return found


def merge_into(current: dict[str, object], chosen: list[FoundApp]) -> dict[str, object]:
    """[apps] with the chosen apps added. Apps already there (any spelling) are left as they are."""
    out = dict(current)
    have = {str(k).lower() for k in out}
    for app in chosen:
        if app.name.lower() in have:
            continue
        entry: dict[str, object] = {}
        if app.process or app.also:
            entry["open"] = app.command
            if app.process:
                entry["process"] = app.process
            if app.also:
                taken = have | {app.name.lower()}
                nicks = [a for a in app.also if a.lower() not in taken]
                if nicks:
                    entry["also"] = nicks
            out[app.name] = entry if set(entry) != {"open"} else app.command
        else:
            out[app.name] = app.command
        have.add(app.name.lower())
    return out


_EDITIONS = {"voicemeeterpro.exe": "banana", "voicemeeter8.exe": "potato", "voicemeeter8x64.exe": "potato",
             "voicemeeter.exe": "basic", "voicemeeter_x64.exe": "basic", "voicemeeterpro_x64.exe": "banana"}


def running_process_names() -> set[str]:
    import psutil

    names = set()
    for proc in psutil.process_iter(["name"]):
        name = proc.info.get("name")
        if name:
            names.add(name.lower())
    return names


def voicemeeter_edition(env: Mapping[str, str] | None = None, exists=os.path.isfile,
                        running: set[str] | None = None) -> str:
    """Which Voicemeeter this PC uses: "banana", "potato" or "basic" when one is running,
    "installed" when it is installed but not running (every edition's installer brings the
    smaller ones too, so the files don't say which you use), or "" for none.
    Jarvis's default mixer channels ([voicemeeter]) fit Banana."""
    running = running_process_names() if running is None else running
    for exe, edition in _EDITIONS.items():
        if exe in running:
            return edition
    env = os.environ if env is None else env
    for var in ("ProgramFiles(x86)", "ProgramFiles"):
        base = env.get(var)
        if base and any(exists(str(Path(base) / "VB" / "Voicemeeter" / exe)) for exe in _EDITIONS):
            return "installed"
    return ""
