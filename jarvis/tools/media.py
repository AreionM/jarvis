"""Windows media keys: play/pause, next, previous. Works with Spotify without the API."""

from __future__ import annotations

import sys
from typing import Callable

from .base import Result, ToolError

VK = {
    "next": 0xB0,  # VK_MEDIA_NEXT_TRACK
    "previous": 0xB1,  # VK_MEDIA_PREV_TRACK
    "stop": 0xB2,  # VK_MEDIA_STOP
    "play_pause": 0xB3,  # VK_MEDIA_PLAY_PAUSE
}
ACTIONS = ("play", "pause", "next", "previous")
_KEYEVENTF_EXTENDEDKEY = 0x1
_KEYEVENTF_KEYUP = 0x2


def send_key(vk: int) -> None:
    if sys.platform != "win32":
        raise ToolError("Media keys only work on Windows.")
    import ctypes

    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    user32.keybd_event(vk, 0, _KEYEVENTF_EXTENDEDKEY, 0)
    user32.keybd_event(vk, 0, _KEYEVENTF_EXTENDEDKEY | _KEYEVENTF_KEYUP, 0)


class Media:
    """Play and pause share one toggle key, so when Spotify can tell us whether
    it's playing we only press it if the state needs to change."""

    def __init__(
        self,
        send: Callable[[int], None] = send_key,
        is_playing: Callable[[], bool | None] | None = None,
    ):
        self._send = send
        self._is_playing = is_playing

    def __call__(self, action: str) -> Result:
        if action not in ACTIONS:
            raise ToolError(f"Unknown media action {action!r}.")
        if action in ("play", "pause"):
            playing = None
            if self._is_playing is not None:
                try:
                    playing = self._is_playing()
                except Exception:  # Spotify unreachable: just press the key
                    playing = None
            if playing is not None and playing == (action == "play"):
                return Result.done("Already playing" if playing else "Already paused")
            self._send(VK["play_pause"])
            return Result.done("Playing" if action == "play" else "Paused")
        self._send(VK[action])
        return Result.done("Next track" if action == "next" else "Previous track")
