"""Things Jarvis remembers because you said "remember ...". Kept on this PC in state/memory.json
(git ignores state/), at most MAX_FACTS short facts. Only the ones that look relevant to a command
are sent to Claude with it."""

from __future__ import annotations

import json
import re
import threading
from datetime import datetime
from pathlib import Path

from .config import PROJECT_ROOT
from .tools.base import Result, ToolError

MAX_FACTS = 50
MAX_LEN = 200
_STOP = {"the", "a", "an", "is", "my", "me", "i", "to", "of", "and", "in", "on", "it", "for", "that", "what", "whats",
         "do", "you", "are", "was", "at", "this", "about", "your", "have", "with", "tell"}


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9']+", text.lower().replace("'", "")) if w not in _STOP}


class Memory:
    def __init__(self, path: Path = PROJECT_ROOT / "state" / "memory.json"):
        self.path = path
        self._lock = threading.Lock()
        self._facts: list[dict[str, str]] | None = None

    def _load(self) -> list[dict[str, str]]:
        if self._facts is None:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                self._facts = [f for f in data if isinstance(f, dict) and f.get("fact")]
            except (OSError, ValueError):
                self._facts = []
        return self._facts

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._facts, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def facts(self) -> list[str]:
        with self._lock:
            return [f["fact"] for f in self._load()]

    def remember(self, fact: str) -> Result:
        fact = " ".join(fact.split()).strip(" .")
        if len(fact) < 3:
            raise ToolError("What should I remember?")
        if len(fact) > MAX_LEN:
            raise ToolError("That's too long to remember. Keep it short.")
        with self._lock:
            facts = self._load()
            if any(f["fact"].lower() == fact.lower() for f in facts):
                return Result.done("I already know that.", news=True)
            if len(facts) >= MAX_FACTS:
                raise ToolError("My memory is full. Ask me to forget something first.")
            facts.append({"fact": fact, "at": datetime.now().astimezone().isoformat(timespec="seconds")})
            self._save()
        return Result.done("OK, I'll remember that.", news=True)

    def forget(self, what: str) -> Result:
        with self._lock:
            facts = self._load()
            want = _words(what)
            scored = sorted(((len(want & _words(f["fact"])), -len(_words(f["fact"])), i) for i, f in enumerate(facts)),
                            reverse=True)
            if not want or not scored or scored[0][0] == 0:
                raise ToolError("I don't remember anything like that.")
            gone = facts.pop(scored[0][2])
            self._save()
        return Result.done(f"Forgot: {gone['fact']}.", news=True)

    def describe(self) -> Result:
        facts = self.facts()
        if not facts:
            return Result.done("I'm not remembering anything yet.", news=True)
        shown = facts[:5]
        more = f", and {len(facts) - 5} more" if len(facts) > 5 else ""
        return Result.done("I remember: " + "; ".join(shown) + more + ".", news=True)

    def relevant(self, text: str, limit: int = 8) -> list[str]:
        """Only the facts that share a word with the command, so nothing private goes along with
        "skip" or "volume up"."""
        facts = self.facts()
        want = _words(text)
        scored = sorted(((len(want & _words(f)), i, f) for i, f in enumerate(facts)), reverse=True)
        return [f for score, _, f in scored[:limit] if score > 0]
