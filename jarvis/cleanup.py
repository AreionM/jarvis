"""`jarvis cleanup`: what the uninstaller runs after stopping Jarvis.

Puts back PC audio that a stopped Jarvis left lowered (ducking), removes the start-at-logon
shortcut and, with --forget-keys, deletes every key and sign-in Jarvis stored in Windows
Credential Manager. Each step is tried on its own; one failing doesn't stop the others.
"""

from __future__ import annotations

import logging
from pathlib import Path

from .config import DEFAULT_CONFIG_PATH, load_config

log = logging.getLogger(__name__)


def restore_ducking(config_path: Path | str = DEFAULT_CONFIG_PATH) -> str:
    from .ducking import STATE_FILE, Ducker

    if not STATE_FILE.exists():
        return "PC audio: nothing to put back."
    from .tools import Toolbox

    cfg = load_config(config_path)
    Ducker(cfg.ducking, Toolbox(cfg).voicemeeter).recover()
    return "PC audio: put back to where it was."


def run(config_path: Path | str = DEFAULT_CONFIG_PATH, forget_keys: bool = False) -> int:
    steps = [restore_ducking]
    failed = 0
    for step in steps:
        try:
            print(step(config_path))
        except Exception as e:  # e.g. Voicemeeter closed, config broken
            failed += 1
            print(f"{step.__name__}: {e}")
    try:
        from . import startup

        if startup.shortcut_path().exists():
            startup.shortcut_path().unlink()
            print("Start at logon: removed.")
    except Exception as e:
        failed += 1
        print(f"Start at logon: {e}")
    if forget_keys:
        try:
            from . import creds

            print(f"Keys and sign-ins: deleted {creds.forget_all()}.")
        except Exception as e:
            failed += 1
            print(f"Keys: {e}")
    return 1 if failed else 0
