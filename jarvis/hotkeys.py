"""Global hotkeys (work inside games): mute listening, push to talk."""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable
from typing import Any

from .config import Config

log = logging.getLogger(__name__)


def start_hotkeys(cfg: Config, loop: Any, toggle_tile: Callable[[], None] | None = None) -> Any | None:
    """Start listening for the hotkeys in a background thread. None if unavailable."""
    bindings = {}
    if cfg.hotkeys.mute_listening:
        bindings[cfg.hotkeys.mute_listening] = loop.toggle_mute
    if cfg.hotkeys.push_to_talk:
        bindings[cfg.hotkeys.push_to_talk] = loop.talk_now
    if cfg.hotkeys.toggle_tile and toggle_tile is not None:
        bindings[cfg.hotkeys.toggle_tile] = toggle_tile
    if cfg.hotkeys.stop_talking:
        bindings[cfg.hotkeys.stop_talking] = loop.stop_talking
    if not bindings:
        return None
    if sys.platform != "win32":
        log.info("Hotkeys are only set up on Windows")
        return None
    try:
        from pynput import keyboard

        listener = keyboard.GlobalHotKeys(bindings)
        listener.daemon = True
        listener.start()
    except Exception as e:  # a bad hotkey string or no pynput shouldn't stop Jarvis
        log.warning("Hotkeys not available: %s", e)
        return None
    log.info("Hotkeys: %s", ", ".join(bindings))
    return listener
