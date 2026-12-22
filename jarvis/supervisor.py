"""Keeps Jarvis running: starts `jarvis run --no-restart` and starts it again if it dies.

Quitting from the tray menu exits with code 0, which is the only exit that is left alone.
"Restart Jarvis" (tray menu or the app's settings) exits with RESTART_EXIT and is started
again straight away. A crash (any other exit code, including a killed process) is retried after a short wait that
grows if it keeps failing quickly, so a broken install doesn't spin the CPU.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import time
from collections.abc import Callable

from . import crashlog

log = logging.getLogger(__name__)

HEALTHY_AFTER_S = 60.0  # ran this long: the next crash starts the back-off over
MAX_DELAY_S = 60.0
CRASHED = 3  # the app's exit code when it stopped on an error
CLOSED_FROM_OUTSIDE = 1  # Task Manager's End task / taskkill /F (also a plain Python error, now caught)
RESTART_EXIT = 75  # "please start me again" (a restart asked for, not a crash)
SUPERVISED_ENV = "JARVIS_SUPERVISED"  # set for the child, so it knows a restart will come back


def supervised() -> bool:
    """True when this process was started by the watchdog, so exiting with RESTART_EXIT restarts it."""
    return os.environ.get(SUPERVISED_ENV) == "1"


def child_command(config_path: str) -> list[str]:
    return [sys.executable, "-m", "jarvis", "--config", config_path, "run", "--no-restart"]


def supervise(
    command: list[str],
    start: Callable[[list[str]], int | tuple[int, int | None]] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    max_restarts: int | None = None,
    crash_report: Callable[..., list[str]] = crashlog.report_for,
) -> int:
    """Run `command` until it exits with 0. Returns 0 on a clean quit, or 1 if max_restarts ran out.
    `start` returns the exit code, or (exit code, pid) so a native crash's report can be found."""
    start = start or _start
    delay = 2.0
    restarts = 0
    while True:
        began = clock()
        got = start(command)
        code, pid = got if isinstance(got, tuple) else (got, None)
        if code == 0:
            log.info("Jarvis quit normally.")
            return 0
        ran = clock() - began
        if code == RESTART_EXIT:
            log.info("Restarting Jarvis, as asked.")
            delay = 2.0
            sleep(0.5)
            continue
        if ran >= HEALTHY_AFTER_S:
            delay = 2.0
        if code == CLOSED_FROM_OUTSIDE:
            # Task Manager's End task (and taskkill /F) exits with 1; a crash exits with CRASHED or a
            # Windows error code. Logged differently so the weekly recap only counts real crashes.
            log.warning("Jarvis was closed from outside (exit %s) after %.0f s. Restarting in %.0f s.", code, ran, delay)
        else:
            kind = crashlog.describe_exit(code)
            log.warning("Jarvis stopped unexpectedly (exit %s%s) after %.0f s. Restarting in %.0f s.",
                        code, f", {kind}" if kind else "", ran, delay)
            if kind:  # a Windows crash code: look for faulthandler's report
                _log_crash_report(pid, code, crash_report)
        restarts += 1
        if max_restarts is not None and restarts > max_restarts:
            return 1
        sleep(delay)
        delay = min(delay * 2, MAX_DELAY_S)


def _log_crash_report(pid: int | None, code: int, crash_report: Callable[..., list[str]]) -> None:
    """Copy what faulthandler wrote for the crashed process (all threads' Python stacks) into jarvis.log."""
    if pid is None:
        return
    try:
        lines = crash_report(pid, code)
    except Exception as e:  # the report is a bonus; never let it stop the restart
        log.debug("Couldn't read the crash report: %s", e)
        return
    if not lines:
        log.warning("No crash report from Jarvis (pid %s): Windows ended it without telling Python first.", pid)
        return
    log.warning("Crash report for pid %s (from logs/crash.log):\n    %s", pid, "\n    ".join(lines))


def should_detach(platform: str, executable: str, foreground: bool, no_restart: bool) -> bool:
    """True when `jarvis run` was started from a console window, which would close it with the window."""
    if foreground or no_restart or platform != "win32":
        return False
    return not executable.lower().endswith("pythonw.exe")


def detach_command(config_path: str, executable: str | None = None) -> list[str]:
    """The same app, run by pythonw (no console) so closing PowerShell doesn't end it."""
    from pathlib import Path

    exe = Path(executable or sys.executable)
    windowless = exe.with_name("pythonw.exe")
    return [str(windowless if windowless.exists() else exe), "-m", "jarvis", "--config", config_path, "run"]


def detach(command: list[str]) -> bool:
    """Start `command` fully separate from this console. False if it couldn't be started."""
    flags = (getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
             | getattr(subprocess, "CREATE_NO_WINDOW", 0))
    breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
    for extra in (breakaway, 0):  # leaving the terminal's job isn't always allowed
        try:
            subprocess.Popen(command, creationflags=flags | extra, close_fds=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except OSError as e:
            log.debug("Detach failed with flags %s: %s", extra, e)
    return False


def _start(command: list[str]) -> tuple[int, int | None]:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        # Only the child is told it is supervised (not the watchdog, so nothing else it starts is).
        env = {**os.environ, SUPERVISED_ENV: "1"}
        proc = subprocess.Popen(command, creationflags=flags, env=env)
    except OSError as e:
        log.error("Couldn't start Jarvis: %s", e)
        return 1, None
    try:
        return proc.wait(), proc.pid
    except BaseException:  # Ctrl+C in `run --foreground`: the windowless child wouldn't see it
        proc.kill()
        proc.wait()
        raise
