"""Jarvis's own voice: which engine and voice speaks, changed by voice command."""

from __future__ import annotations

from ..tts import CLOUD_ENGINES, PRESETS, Choice, VoiceState, make_engine, resolve
from .base import Result, ToolError

ACTIONS = ("set", "next", "which")

_NAMES = {"piper": "Piper", "kokoro": "Kokoro", "elevenlabs": "ElevenLabs", "cartesia": "Cartesia"}


class VoiceTool:
    def __init__(self, state: VoiceState, factory=make_engine):
        self.state = state
        self._factory = factory

    def _ready(self, choice: Choice) -> str | None:
        return self._factory(choice.engine, choice.voice, self.state.cfg).problem()

    def _spoken_name(self, choice: Choice) -> str:
        friendly = next((n for n, c in PRESETS.items() if c == (choice.engine, choice.voice)), None)
        return f"{friendly.title()} on {_NAMES[choice.engine]}" if friendly else f"{_NAMES[choice.engine]}"

    def _usable(self) -> list[Choice]:
        """Voices that would work right now (local ones that are downloaded, cloud ones with keys)."""
        seen: list[Choice] = []
        cfg = self.state.cfg
        for c in [Choice(e, cfg.voice_for(e)) for e in ("piper", "kokoro", *CLOUD_ENGINES)] + [
            Choice(*p) for p in PRESETS.values()]:
            if c not in seen and self._ready(c) is None:
                seen.append(c)
        return seen

    def __call__(self, action: str, name: str = "") -> Result:
        if action not in ACTIONS:
            raise ToolError(f"Unknown voice action {action!r}.")
        if action == "which":
            return Result.done(f"I'm using {self._spoken_name(self.state.choice)}.", news=True)
        if action == "next":
            choices = self._usable()
            if len(choices) < 2:
                raise ToolError("I only have one voice ready.")
            choice = self.state.cycle(choices)
        else:
            found = resolve(name, self.state.cfg)
            if found is None:
                raise ToolError(f"I don't know a voice called {name}.")
            choice = found
            problem = self._ready(choice)
            if problem:
                raise ToolError(problem.split(" Run")[0].split(".")[0] + ".")
        self.state.set(choice)
        return Result.done(f"This is my {self._spoken_name(choice)} voice.", news=True, engine=choice.engine,
                           voice=choice.voice)
