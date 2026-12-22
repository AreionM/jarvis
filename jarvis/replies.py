"""What Jarvis does after a command: a chime, a spoken reply, or nothing."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .commands import Outcome


@dataclass(frozen=True)
class Reply:
    speak: str = ""  # say this (falls back to `chime` if speech isn't available)
    chime: str = ""  # "ok", "fail" or "" for silence


def plan(mode: str, outcome: Outcome) -> Reply:
    """smart: chime for routine actions, speak when there's news or a problem.
    quiet: chimes only (but questions are always spoken). talkative: speak everything."""
    if outcome.route == "asleep":
        return Reply()
    chime = "ok" if outcome.ok else "fail"
    if outcome.pending:  # "Close Discord?" has to be heard to be answered
        return Reply(speak=outcome.reply, chime="ok")
    if outcome.must_speak and outcome.reply:  # you asked to hear it ("read my briefing")
        return Reply(speak=outcome.reply, chime=chime)
    if mode == "quiet":
        return Reply(chime=chime)
    if mode == "talkative" or outcome.news or not outcome.ok:
        return Reply(speak=outcome.reply, chime=chime) if outcome.reply else Reply(chime=chime)
    return Reply(chime=chime)


_YES = re.compile(r"\b(yes|yeah|yep|yup|sure|do it|go ahead|confirm|ok|okay|please|correct|affirmative)\b")
_NO = re.compile(r"\b(no|nope|don't|do not|cancel|stop|wait|never ?mind|leave it)\b")


def is_yes(text: str) -> bool:
    t = text.lower()
    return bool(_YES.search(t)) and not _NO.search(t)
