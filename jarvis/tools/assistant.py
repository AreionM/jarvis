"""Jarvis's own state: asleep or awake, and how chatty replies are."""

from __future__ import annotations

from dataclasses import dataclass

from .base import Result, ToolError

ACTIONS = ("sleep", "wake", "quiet", "smart", "talkative")


@dataclass
class AssistantState:
    mode: str = "smart"  # smart / quiet / talkative (see [replies] in config.toml)
    asleep: bool = False

    def __call__(self, action: str) -> Result:
        if action not in ACTIONS:
            raise ToolError(f"Unknown assistant action {action!r}.")
        if action == "sleep":
            self.asleep = True
            return Result.done("Going to sleep. Say hey Jarvis, wake up.", news=True)
        if action == "wake":
            self.asleep = False
            return Result.done("I'm awake.", news=True)
        self.mode = action
        msg = {"quiet": "Quiet mode.", "smart": "Back to normal.", "talkative": "OK, I'll talk more."}[action]
        return Result.done(msg, news=True, mode=action)
