"""Turns a transcribed command into actions: fast path first, else Claude."""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .brain import Brain, BrainError
from .commandlog import CommandLog
from .offline import exact_intent, local_intent
from .router import Call, clean, fast_path
from .routines import Routine, find_routine, parse_routines
from .tools import Result, Toolbox

log = logging.getLogger(__name__)

# What Whisper tends to "hear" in silence or noise. Treated as nothing heard.
HALLUCINATIONS = {"you", "thank you", "thanks", "thanks for watching", "thank you for watching", "bye", "okay",
                  "so", "uh", "um", "hmm", "i", "the"}


# Chatter that isn't a command on its own: a false wake that caught "Yeah." or "Mm-hmm."
# should just keep listening (or end quietly), not cost a Claude call and say "Didn't catch that".
FILLERS = {"yeah", "yea", "yep", "yup", "yes", "no", "nope", "nah", "oh", "ah", "uh", "um", "umm", "erm", "hmm",
           "hm", "mm", "mmm", "mhm", "huh", "okay", "ok", "so", "well", "wow", "ha", "haha", "lol", "right", "sure"}


def is_empty(text: str) -> bool:
    """Nothing usable: no words left, one of Whisper's silence phrases ("Thank you."), or only
    filler words ("Yeah.", "Mm-hmm.", "Oh.")."""
    bare = " ".join(re.sub(r"[^a-z' ]+", " ", text.lower()).split())
    return not clean(text) or bare in HALLUCINATIONS or only_filler(text)


def only_filler(text: str) -> bool:
    words = re.sub(r"[^a-z ]+", " ", text.lower().replace("'", "")).split()
    return bool(words) and all(w in FILLERS for w in words)


@dataclass
class Outcome:
    text: str
    route: str  # "fast", "claude", "asleep", "empty", "error"
    results: list[tuple[Call, Result]] = field(default_factory=list)
    reply: str = ""
    ok: bool = True
    news: bool = False
    # A call waiting for a spoken yes (closing an app), already marked confirmed.
    pending: Call | None = None
    seconds: float = 0.0
    usage: dict[str, int] = field(default_factory=dict)
    # Seconds spent in Claude ("brain") and in the tools ("tools").
    timings: dict[str, float] = field(default_factory=dict)
    # Say the reply even in quiet mode: you asked to hear it ("read my briefing").
    must_speak: bool = False


def _private(o: Any) -> bool:
    """Reading out Discord messages: what friends wrote stays out of the log and of Claude's context."""
    return any(c.name == "discord" and c.args.get("action") == "messages" for c, _ in o.results)


class CommandHandler:
    def __init__(
        self,
        toolbox: Toolbox,
        brain: Brain | None = None,
        commands: CommandLog | None = None,
        on_thinking: Callable[[], None] | None = None,
        make_brain: Callable[[Toolbox], Brain] | None = None,
    ):
        self.toolbox = toolbox
        self._brain = brain
        self._make_brain = make_brain or default_brain
        self.commands = commands
        # Called just before a command is sent to Claude (the slow route).
        self.on_thinking = on_thinking
        self._brain_lock = threading.Lock()
        self._warming = False
        self._warm_failed_at = -1e9
        self._recent: list[tuple[float, str, str]] = []  # (when, heard, said) for follow-ups

    @property
    def brain(self) -> Brain:
        with self._brain_lock:  # the warm-up thread and a command may ask at once
            if self._brain is None:
                self._brain = self._make_brain(self.toolbox)
            return self._brain

    def warm_brain(self, if_idle_s: float = 0.0) -> None:
        """Open the connection to Claude in the background, so the next command that needs
        it doesn't pay for setting it up. Skipped if Claude was reached in the last if_idle_s."""
        brain = self._brain
        now = time.monotonic()
        if self._warming or now - self._warm_failed_at < 300:  # after a failure, try again in 5 min
            return
        if brain is not None and now - getattr(brain, "last_contact", 0.0) < if_idle_s:
            return
        self._warming = True

        def work() -> None:
            ok = False
            try:
                warm = getattr(self.brain, "warm", None)
                ok = warm() if warm is not None else True
            except Exception as e:  # e.g. no key yet
                log.info("Claude warm-up skipped: %s", e)
            finally:
                if not ok:
                    self._warm_failed_at = time.monotonic()
                self._warming = False

        threading.Thread(target=work, name="claude-warm", daemon=True).start()

    def handle(self, text: str, **log_fields: Any) -> Outcome:
        """Decide, act and log in one go."""
        outcome = self.process(text)
        self.log(outcome, **log_fields)
        return outcome

    def process(self, text: str, claude_only: bool = False) -> Outcome:
        """Decide and act, without logging (the voice loop logs after the reply, with its timings).
        claude_only skips the fast path and routines: a follow-up heard without the wake word
        must not turn chatter into "skip" or "mute"."""
        start = time.perf_counter()
        outcome = self._handle(text.strip(), claude_only)
        outcome.seconds = time.perf_counter() - start
        if outcome.route == "claude" and outcome.reply and outcome.ok and not _private(outcome):
            self._note_history(outcome)
            now = time.monotonic()
            self._recent = [r for r in self._recent if now - r[0] < 300][-4:] + [(now, text.strip(), outcome.reply)]
        return outcome

    def _handle(self, text: str, claude_only: bool = False) -> Outcome:
        if is_empty(text):
            # Chatter ("Yeah.") is almost always a false wake: end with the soft fail chime only.
            reply = "" if only_filler(text) else "Didn't catch that."
            return Outcome(text, "empty", reply=reply, ok=False, news=bool(reply))

        if not self.toolbox.assistant.asleep and not claude_only:
            routine = find_routine(text, self.routines)
            if routine is not None:
                return self._run_routine(Outcome(text, "routine"), routine)

        call = None if claude_only else fast_path(text)
        if call is None and not self.toolbox.assistant.asleep and not claude_only:
            try:
                call = exact_intent(text, self.toolbox)
            except Exception as e:  # never let a shortcut break the normal route
                log.warning("Exact-name shortcut failed: %s", e)
        if self.toolbox.assistant.asleep and call != Call("assistant", {"action": "wake"}):
            return Outcome(text, "asleep", ok=False)

        if call is not None:
            return self._run(Outcome(text, "fast"), [call])

        if self.on_thinking:
            try:
                self.on_thinking()
            except Exception as e:  # a missing tick must never stop the command
                log.debug("on_thinking failed: %s", e)
        started = time.perf_counter()
        try:
            decision = self.brain.decide(text, self._context(text), run_tool=self._look)
        except BrainError as e:
            # No Claude (offline, key problem): try the simple local version.
            waited = {"brain": round(time.perf_counter() - started, 3)}  # time lost finding that out
            local = local_intent(text, self.toolbox)
            if local is not None:
                log.info("Claude unavailable (%s); handled locally as %s", e, local)
                return self._run(Outcome(text, "offline", timings=waited), [local])
            return Outcome(text, "error", reply=str(e), ok=False, news=True, timings=waited)
        outcome = Outcome(text, "claude", usage=decision.usage,
                          timings={"brain": round(time.perf_counter() - started, 3)})
        outcome.results.extend(decision.inspected)  # look-only steps Claude took first (logged)
        if not decision.calls:
            outcome.reply, outcome.news = decision.reply, True
            outcome.ok = decision.reply != "Didn't catch that."
            return outcome
        return self._run(outcome, decision.calls)

    def _look(self, call: Call) -> Result:
        """Run a look-only tool for Claude (it needs the result before deciding the next step)."""
        return self.toolbox.run(call.name, call.args)

    def _note_history(self, outcome: Outcome) -> None:
        """Keep a question and the spoken answer, for "what did I ask yesterday?". Only Claude's
        answers (quick answers and web lookups), never what friends wrote on Discord."""
        answered = any(c.name == "look_up" and r.ok for c, r in outcome.results) or not outcome.results
        if not (answered and outcome.reply and outcome.ok and not _private(outcome)):
            return
        try:
            self.toolbox.history.add(outcome.text, outcome.reply)
        except Exception as e:  # a notes problem must never stop a command
            log.debug("History not saved: %s", e)

    def _context(self, text: str) -> str:
        """What Claude is told with each command: the date and time, and any remembered facts that fit."""
        now = datetime.now()
        lines = [f"It is {now:%A %d %B %Y}, {now:%I:%M %p}.".replace(" 0", " ")]
        try:
            facts = self.toolbox.memory.relevant(text)
        except Exception as e:
            log.debug("Memory unavailable: %s", e)
            facts = []
        if facts:
            lines.append("Things you remember: " + "; ".join(facts) + ".")
        try:
            earlier = self.toolbox.history.relevant(text)
        except Exception as e:
            log.debug("History unavailable: %s", e)
            earlier = []
        if earlier:
            lines.append("Earlier questions that look related: " + "; ".join(earlier) + ".")
        cfg = getattr(self.toolbox.cfg, "followup", None)
        keep = cfg.memory_s if cfg else 60.0
        recent = [(h, s) for t, h, s in self._recent if time.monotonic() - t < keep][-3:]
        if recent:
            clean = [(h.replace('"', "'"), s.replace('"', "'")[:240]) for h, s in recent]
            lines.append("Just now: " + " ".join(f'The user said "{h}" and you replied "{s}".' for h, s in clean))
        return "\n".join(lines)

    @property
    def routines(self) -> dict[str, Routine]:
        cached = getattr(self, "_routines", None)
        if cached is None:
            cached = self._routines = parse_routines(self.toolbox.cfg.routines)
        return cached

    def _run_routine(self, outcome: Outcome, routine: Routine) -> Outcome:
        """Run the steps in order; a step that needs a spoken yes stops the routine there."""
        return self._run(outcome, list(routine.steps), keep_going=False)

    def _run(self, outcome: Outcome, calls: list[Call], keep_going: bool = True) -> Outcome:
        messages = []
        started = time.perf_counter()
        for call in calls:
            result = self.toolbox.run(call.name, call.args)
            outcome.results.append((call, result))
            messages.append(result.message)
            outcome.ok &= result.ok
            outcome.news |= result.news
            outcome.must_speak |= bool(result.ok and result.data.get("always_speak"))
            if result.needs_confirmation:
                outcome.pending = Call(call.name, {**call.args, "confirmed": True})
            if not keep_going and not result.ok:
                break  # a routine stops at the first step that fails
            if not keep_going and result.needs_confirmation:
                break
        outcome.timings["tools"] = round(time.perf_counter() - started, 3)
        outcome.reply = " ".join(m if m[-1] in ".?!" else m + "." for m in messages if m)
        return outcome

    def log(self, o: Outcome, **extra: Any) -> None:
        if self.commands is None:
            return
        self.commands.write(
            **extra,
            text=o.text,
            route=o.route,
            outcome="ok" if o.ok else "failed",
            tools=[{"tool": c.name, "args": c.args, "ok": r.ok,
                    "result": "(private)" if _private(o) else "(recalled)" if c.name == "recall" else r.message}
                   for c, r in o.results],
            reply="(private)" if _private(o) else o.reply,
            handle_s=round(o.seconds, 3),
            **({"usage": o.usage} if o.usage else {}),
            **({} if "timings" in extra else {"timings": o.timings} if o.timings else {}),
        )


def default_brain(toolbox: Toolbox) -> Brain:
    try:
        games = [g.name for g in toolbox.steam.games()]
    except Exception as e:  # no Steam is fine; Claude just won't know the names
        log.warning("Couldn't list Steam games for Claude: %s", e)
        games = []
    return Brain(toolbox.definitions(), games, user_name=toolbox.cfg.user.name)
