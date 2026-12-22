"""Claude picks the tool for anything the fast path doesn't recognise.

One request per command: Claude returns tool calls, Jarvis runs them, and the
tools' own short messages become the reply. No second round trip, so a
command costs one small cached request (about $0.0003-0.0006).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

from .router import Call

log = logging.getLogger(__name__)

MODEL = "claude-haiku-5-5"

SYSTEM = """You are Jarvis, a voice assistant on {owner} Windows gaming PC. You hear one spoken command at a time, \
transcribed by speech recognition, so expect misheard words (game names especially) and fix them from context.

Do what the command asks by calling the tools. Rules:
- Use only the tools given. If nothing fits, don't call a tool; reply in one short sentence saying you can't do that.
- Several actions in one command means several tool calls, in the order spoken.
- Volume words: "a bit" is about 2 dB, "turn it down" about 3 dB, "a lot" about 10 dB. "Game", "PC", "Discord" \
and "everything" mean pc_audio; "music" or "Spotify" mean music. "Mute me" means the mic.
- Music: one of the user's own playlists by name -> play_playlist; any other song, artist or album -> play_music; \
their liked songs, favourites or recent plays -> play_my_music; questions about their listening -> my_listening.
- A question you can simply answer (the time or date, a quick fact, a sum, something {user} told you to remember) \
needs no tool: answer it in one short spoken sentence. The current date and time come with each command; \
"Things you remember" lists facts {user} asked you to keep. Remembering or forgetting a fact uses the remember tool.
- "Play my usual" and "launch what I played last" use the habit tool.
- "Remind me ..." uses the reminder tool: put the time in when, worked out from the current date and time. \
"Brief me" or anything about the daily briefing or weekly recap uses the briefing tool.
- If the command is cut off or makes no sense, reply "Didn't catch that." without calling a tool.
- Never ask follow-up questions. Never explain. Replies are spoken aloud, so keep any text under 25 words, \
plain words, no lists or markdown."""


class BrainError(Exception):
    """A spoken reason the brain couldn't decide ("I can't reach Claude right now")."""


@dataclass
class Decision:
    calls: list[Call] = field(default_factory=list)
    reply: str = ""
    usage: dict[str, int] = field(default_factory=dict)


def _api_key() -> str:
    from keyring.errors import KeyringError

    from . import creds

    try:
        key = creds.get("anthropic_api_key")
    except KeyringError as e:
        raise BrainError("I can't read Windows Credential Manager.") from e
    if not key:
        raise BrainError("My Claude key isn't set. Run jarvis keys.")
    return key


def system_prompt(user_name: str = "") -> str:
    """The system prompt, with the user's name if they gave one ("Sam's PC"), else "the user's"."""
    name = " ".join(user_name.split())
    owner = f"{name}'s" if name else "the user's"
    return SYSTEM.replace("{owner}", owner).replace("{user}", name or "the user")


class Brain:
    def __init__(self, tools: list[dict[str, Any]], game_names: list[str] | None = None, client: Any = None,
                 model: str = MODEL, user_name: str = ""):
        self.model = model
        self._client = client
        # Prompt caching: tools and system are identical on every request, so mark the
        # end of each for caching. (Below the model's minimum cacheable size the API
        # simply doesn't cache; nothing breaks.)
        self.tools = [dict(t) for t in tools]
        if self.tools:
            self.tools[-1] = {**self.tools[-1], "cache_control": {"type": "ephemeral"}}
        system_text = system_prompt(user_name)
        if game_names:
            system_text += "\n\nInstalled Steam games: " + "; ".join(game_names) + "."
        self.system = [{"type": "text", "text": system_text, "cache_control": {"type": "ephemeral"}}]

    def _get_client(self):
        if self._client is None:
            import anthropic

            # The key comes from Credential Manager and is passed explicitly, so no
            # ANTHROPIC_API_KEY environment variable is ever needed (or read).
            # Short connect timeout so "no internet" is noticed in a few seconds, not 20.
            self._client = anthropic.Anthropic(
                api_key=_api_key(), timeout=anthropic.Timeout(10.0, connect=2.5), max_retries=1
            )
        return self._client

    last_contact = 0.0  # monotonic time of the last request that reached Claude

    def warm(self) -> bool:
        """Open the connection to Claude ahead of a command (TLS and all) with a free
        token count of the real system prompt and tools. Never raises."""
        try:
            self._get_client().messages.count_tokens(
                model=self.model, system=self.system, tools=self.tools,
                messages=[{"role": "user", "content": "hello"}],
            )
        except Exception as e:  # no key, no internet: the command itself will say so
            log.info("Couldn't warm up Claude: %s", e)
            return False
        self.last_contact = time.monotonic()
        return True

    def decide(self, text: str, context: str = "") -> Decision:
        import anthropic

        try:
            response = self._get_client().messages.create(
                model=self.model,
                max_tokens=1024,
                system=self.system,
                tools=self.tools,
                tool_choice={"type": "auto"},
                output_config={"effort": "low"},
                messages=[{"role": "user", "content": f"{context}\n\nCommand: {text}" if context else text}],
            )
        except anthropic.AuthenticationError as e:
            raise BrainError("My Claude key isn't working.") from e
        except anthropic.PermissionDeniedError as e:
            raise BrainError("Claude refused the key. Check the Console account.") from e
        except anthropic.RateLimitError as e:
            raise BrainError("Claude is rate limiting me. Try again in a minute.") from e
        except anthropic.APIStatusError as e:
            log.warning("Claude API error %s: %s", e.status_code, e.message)
            if e.status_code == 400 and "credit" in str(e.message).lower():
                raise BrainError("The Claude account is out of credit.") from e
            raise BrainError("Claude had a problem. Try again.") from e
        except anthropic.APIConnectionError as e:  # includes timeouts
            raise BrainError("I can't reach Claude right now.") from e

        self.last_contact = time.monotonic()
        decision = Decision(usage=_usage(response))
        if getattr(response, "stop_reason", None) == "refusal":
            decision.reply = "I can't do that."
            return decision
        texts = []
        for block in response.content:
            if block.type == "tool_use":
                args = block.input if isinstance(block.input, dict) else {}
                # Only the spoken yes may set `confirmed`, never the model.
                args = {k: v for k, v in args.items() if k != "confirmed"}
                decision.calls.append(Call(block.name, args))
            elif block.type == "text" and block.text.strip():
                texts.append(block.text.strip())
        if not decision.calls:
            decision.reply = " ".join(texts) or "Didn't catch that."
        return decision


def _usage(response: Any) -> dict[str, int]:
    u = getattr(response, "usage", None)
    if u is None:
        return {}
    out = {}
    for name in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
        v = getattr(u, name, None)
        if isinstance(v, int):
            out[name] = v
    return out
