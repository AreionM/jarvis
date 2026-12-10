"""Shared types for tools."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class ToolError(Exception):
    """A failure with a short message that can be said out loud."""


@dataclass
class Result:
    ok: bool
    message: str  # short and speakable: "Launching Helldivers 2"
    # True when the message is news worth saying in smart mode (a song name, a
    # problem, "Spotify wasn't open, starting it"). Routine actions just chime.
    news: bool = False
    # Set when the action needs a spoken yes first (closing apps).
    needs_confirmation: bool = False
    data: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def done(cls, message: str, news: bool = False, **data: Any) -> "Result":
        return cls(True, message, news=news, data=data)

    @classmethod
    def failed(cls, message: str) -> "Result":
        return cls(False, message, news=True)
