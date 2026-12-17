"""Start Jarvis at logon with a shortcut in your Startup folder, using pythonw (no console window).

A Startup-folder shortcut needs no admin rights; a Task Scheduler logon task does
(schtasks /SC ONLOGON answers "Access is denied" without them). Jarvis doesn't
need a start-up delay: it retries the mic until it appears and only connects to
Voicemeeter and Spotify when a command needs them.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from .config import PROJECT_ROOT

SHORTCUT_NAME = "Jarvis.lnk"
OLD_TASK_NAME = "Jarvis"  # earlier versions tried Task Scheduler

_MAKE_SHORTCUT = (
    "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:JARVIS_LNK); "
    "$s.TargetPath = $env:JARVIS_TARGET; $s.Arguments = $env:JARVIS_ARGS; "
    "$s.WorkingDirectory = $env:JARVIS_DIR; $s.WindowStyle = 7; "
    "$s.Description = 'Jarvis voice assistant'; $s.Save()"
)


def pythonw_path() -> Path:
    exe = Path(sys.executable)
    candidate = exe.with_name("pythonw.exe")
    return candidate if candidate.exists() else exe


def startup_folder() -> Path:
    return Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def shortcut_path() -> Path:
    return startup_folder() / SHORTCUT_NAME


def shortcut_spec(python: Path | None = None) -> dict[str, str]:
    """What the shortcut runs: pythonw -m jarvis run, from the project folder."""
    return {
        "JARVIS_LNK": str(shortcut_path()),
        "JARVIS_TARGET": str(python or pythonw_path()),
        "JARVIS_ARGS": "-m jarvis run",
        "JARVIS_DIR": str(PROJECT_ROOT),
    }


def _windows_only() -> None:
    if sys.platform != "win32":
        raise SystemExit("Start at logon is only for Windows.")


def install() -> int:
    _windows_only()
    spec = shortcut_spec()
    # Paths go in through environment variables, so nothing needs quoting.
    r = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", _MAKE_SHORTCUT],
        env={**os.environ, **spec}, capture_output=True, text=True,
    )
    if r.returncode != 0 or not shortcut_path().exists():
        print(r.stderr.strip() or "Couldn't create the Startup shortcut.")
        return 1
    print(f"Jarvis will start when you log on: {spec['JARVIS_TARGET']} {spec['JARVIS_ARGS']}")
    print(f"Shortcut: {spec['JARVIS_LNK']}")
    return 0


def remove() -> int:
    _windows_only()
    removed = False
    if shortcut_path().exists():
        shortcut_path().unlink()
        removed = True
    old = subprocess.run(["schtasks", "/Delete", "/TN", OLD_TASK_NAME, "/F"], capture_output=True, text=True)
    removed = removed or old.returncode == 0
    print("Jarvis won't start at logon any more." if removed else "Jarvis wasn't set to start at logon.")
    return 0


def status() -> int:
    if shortcut_path().exists():
        print(f"Starts at logon (shortcut: {shortcut_path()})")
    else:
        print("Not set to start at logon. Run: uv run jarvis startup install")
    return 0
