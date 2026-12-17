"""Open and close apps from the [apps] whitelist in config.toml. Nothing else.

An entry is either a command line:
    notepad = "notepad.exe"
or a table, when the program that stays running isn't the one that starts it,
or to give the app other names you might say:
    discord = { open = "%LOCALAPPDATA%/Discord/Update.exe --processStart Discord.exe", process = "Discord.exe" }
    hwinfo = { open = "...HWiNFO64.EXE", also = ["hardware monitor", "temps"] }
"""

from __future__ import annotations

import logging
import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import PureWindowsPath
from typing import Callable

from ..fuzzy import best_match
from .base import Result, ToolError
from .steam import default_opener

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class App:
    name: str
    command: str
    process: str
    also: tuple[str, ...] = ()  # nicknames


def parse_apps(raw: dict) -> dict[str, App]:
    apps = {}
    for name, value in raw.items():
        also: list[str] = []
        if isinstance(value, str):
            command, process = value, ""
        elif isinstance(value, dict):
            extra = set(value) - {"open", "process", "also"}
            if extra or "open" not in value:
                raise ValueError(
                    f'[apps] {name} needs open = "..." (and optionally process = "..." and also = ["nickname"])'
                )
            command, process = value["open"], value.get("process", "")
            also = value.get("also", [])
            if isinstance(also, str):
                also = [also]
            if not all(isinstance(a, str) and a.strip() for a in also):
                raise ValueError(f'[apps] {name}: also should be a list of names, like also = ["temps"]')
        else:
            raise ValueError(f"[apps] {name} should be a command line in quotes")
        if not process and "://" not in command and not command.endswith(":"):
            process = PureWindowsPath(split_command(command)[0]).name
        apps[name.lower()] = App(name.lower(), command, process, tuple(a.strip().lower() for a in also))
    return apps


def split_command(command: str) -> list[str]:
    """Split a command line the Windows way, expanding %VARS%. No shell involved."""
    # %VAR% the Windows way, on any OS (os.path.expandvars only does that on Windows).
    expanded = re.sub(r"%([^%]+)%", lambda m: os.environ.get(m[1], m[0]), command)
    parts = shlex.split(expanded, posix=False)
    return [p[1:-1] if len(p) >= 2 and p[0] == p[-1] == '"' else p for p in parts]


def _spawn(args: list[str]) -> None:
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
    try:
        subprocess.Popen(args, creationflags=flags, close_fds=True)
    except OSError as e:
        if getattr(e, "winerror", None) != NEEDS_ADMIN:
            raise
        # The app asks for admin rights (HWiNFO does). Let Windows show its "allow" prompt.
        os.startfile(args[0], "open", subprocess.list2cmdline(args[1:]))  # type: ignore[attr-defined]


NEEDS_ADMIN = 740  # ERROR_ELEVATION_REQUIRED


class CloseDenied(Exception):
    """taskkill was refused, usually because the app runs as admin."""


TASKKILL_NOT_FOUND = 128


def _close_process(process: str) -> bool:
    """Ask the app to close (like clicking X, no force). False if it wasn't running."""
    if sys.platform != "win32":
        raise ToolError("Closing apps only works on Windows.")
    r = subprocess.run(
        ["taskkill", "/IM", process], capture_output=True, text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if r.returncode in (0, TASKKILL_NOT_FOUND):
        return r.returncode == 0
    log.warning("taskkill %s failed (%s): %s", process, r.returncode, r.stderr.strip())
    raise CloseDenied(process)


class Apps:
    def __init__(
        self,
        raw: dict,
        spawn: Callable[[list[str]], None] = _spawn,
        opener: Callable[[str], None] = default_opener,
        closer: Callable[[str], bool] = _close_process,
    ):
        self.apps = parse_apps(raw)
        self._spawn, self._open, self._close = spawn, opener, closer

    def names(self) -> list[str]:
        return sorted(self.apps)

    def find(self, name: str) -> App:
        spoken = {app.name: app for app in self.apps.values()}
        for app in self.apps.values():
            for nick in app.also:
                spoken.setdefault(nick, app)
        match = best_match(name, spoken)
        if not match:
            raise ToolError(f"{name} isn't in my list of apps.")
        return spoken[match[0]]

    def open(self, name: str) -> Result:
        app = self.find(name)
        if "://" in app.command or app.command.endswith(":"):
            self._open(app.command)  # a URI like steam:// or spotify:
        else:
            try:
                self._spawn(split_command(app.command))
            except OSError as e:
                log.warning("Couldn't start %s: %s", app.name, e)
                raise ToolError(f"I couldn't start {app.name}.") from e
        return Result.done(f"Opening {app.name}", app=app.name)

    def close(self, name: str, confirmed: bool = False) -> Result:
        app = self.find(name)
        if not app.process:
            raise ToolError(f"I don't know which program {app.name} runs as. Add process = \"...\" in config.toml.")
        if not confirmed:
            return Result(True, f"Close {app.name}?", news=True, needs_confirmation=True, data={"app": app.name})
        try:
            closed = self._close(app.process)
        except CloseDenied as e:
            raise ToolError(f"I couldn't close {app.name}. It runs as admin, so close it yourself.") from e
        if not closed:
            return Result.done(f"{app.name} isn't running.", news=True, app=app.name)
        return Result.done(f"Closing {app.name}", app=app.name)
