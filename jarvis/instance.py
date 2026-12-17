"""Only one Jarvis at a time: a lock on state/jarvis.lock held for as long as it runs.

The operating system drops the lock when the process ends, even in a crash, so there is
never a stale lock to clean up.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import IO

from .config import PROJECT_ROOT

LOCK_FILE = PROJECT_ROOT / "state" / "jarvis.lock"


class Instance:
    """Hold this object (and keep it referenced) while running."""

    def __init__(self, handle: IO[str]):
        self._handle = handle

    def release(self) -> None:
        try:
            _unlock(self._handle)
            self._handle.close()
        except OSError:
            pass


def _lock(handle: IO[str]) -> None:
    if sys.platform == "win32":
        import msvcrt

        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(handle: IO[str]) -> None:
    if sys.platform == "win32":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def acquire(path: Path = LOCK_FILE) -> Instance | None:
    """The lock, or None if another Jarvis already holds it."""
    path.parent.mkdir(exist_ok=True)
    handle = open(path, "a+")  # noqa: SIM115 - kept open on purpose
    try:
        handle.seek(0)
        _lock(handle)
    except OSError:
        handle.close()
        return None
    return Instance(handle)


def is_running(path: Path = LOCK_FILE) -> bool:
    held = acquire(path)
    if held is None:
        return True
    held.release()
    return False
