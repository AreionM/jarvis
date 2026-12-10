"""Start Jarvis at logon with Task Scheduler, using pythonw (no console window)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

TASK_NAME = "Jarvis"


def pythonw_path() -> Path:
    exe = Path(sys.executable)
    candidate = exe.with_name("pythonw.exe")
    return candidate if candidate.exists() else exe


def task_command(python: Path | None = None) -> str:
    python = python or pythonw_path()
    return f'"{python}" -m jarvis run'


def install_args(python: Path | None = None) -> list[str]:
    # ONLOGON for the current user, normal (not admin) rights, replace if it exists.
    # 30 s delay so audio devices and Voicemeeter are up first.
    return ["schtasks", "/Create", "/TN", TASK_NAME, "/SC", "ONLOGON", "/DELAY", "0000:30",
            "/TR", task_command(python), "/RL", "LIMITED", "/F"]


def _schtasks(args: list[str]) -> subprocess.CompletedProcess:
    if sys.platform != "win32":
        raise SystemExit("Start at logon is only for Windows.")
    return subprocess.run(args, capture_output=True, text=True)


def install() -> int:
    r = _schtasks(install_args())
    print(r.stdout.strip() or r.stderr.strip())
    if r.returncode == 0:
        print(f"Jarvis will start when you log on: {task_command()}")
    return r.returncode


def remove() -> int:
    r = _schtasks(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"])
    print(r.stdout.strip() or r.stderr.strip())
    return r.returncode


def status() -> int:
    r = _schtasks(["schtasks", "/Query", "/TN", TASK_NAME, "/FO", "LIST"])
    print(r.stdout.strip() or "Not set to start at logon.")
    return 0
