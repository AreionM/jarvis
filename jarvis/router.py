"""Fast path: fixed phrases handled without calling Claude (about 1 s, works offline).

Patterns must match the *whole* command, so anything with more to it
("skip this and turn it up a lot") goes to Claude instead of half-working.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Call:
    name: str
    args: dict[str, Any] = field(default_factory=dict)


SMALL_STEP_DB = 3.0
BIG_STEP_DB = 10.0
TINY_STEP_DB = 1.5

_TARGET_WORDS = {
    "volume": "pc_audio", "sound": "pc_audio", "audio": "pc_audio", "it": "pc_audio", "game": "pc_audio",
    "games": "pc_audio", "pc": "pc_audio", "computer": "pc_audio", "everything": "pc_audio",
    "music": "music", "spotify": "music", "song": "music",
    "mic": "mic", "microphone": "mic", "me": "mic", "my mic": "mic", "my microphone": "mic",
    "speakers": "speakers", "speaker": "speakers",
    "headphones": "headphones", "headset": "headphones",
}
_WHAT = r"(?:the |my )?(?P<what>volume|sound|audio|it|games?|pc|computer|everything|music|spotify|song|mic|microphone|me|speakers?|headphones|headset)"
_STEP = r"(?: (?:a )?(?P<step>lot|bunch|ton|bit|little|little bit|touch|tad))?"


_WAKE_WORDS = r"(?:jarvis's|jarvis|jervis|jarvus|javis)"
_LEADING_WAKE = re.compile(
    rf"^\W*(?:(?:hey|hi|ok|okay|yo)\W+)?{_WAKE_WORDS}\b[\s,.!?:;-]*", re.IGNORECASE)


def strip_wake(text: str) -> str:
    """Drop a leading "hey/okay Jarvis" that leaked into the transcript, keeping the
    command's own words and capitals: "Jarvis, play music." -> "play music."
    A bare "Jarvis" (the wake word and nothing else) becomes ""."""
    t = text.strip()
    for _ in range(2):  # "Jarvis. Hey Jarvis, pause" -> "pause"
        stripped = _LEADING_WAKE.sub("", t, count=1)
        if stripped == t:
            break
        t = stripped.strip()
    return t


def clean(text: str) -> str:
    t = text.lower()
    t = re.sub(r"[^a-z0-9' ]+", " ", t)
    t = re.sub(r"^(?:(?:hey|ok|okay) )?jarvis\b", " ", t.strip())
    t = re.sub(r"\b(?:please|thanks|thank you|now)\b", " ", t)
    # Polite or casual openers and endings that don't change the command:
    # "just pause the music", "can you skip this song", "go ahead and mute my mic for me".
    t = re.sub(r"^\s*(?:(?:can|could|would|will) you |go ahead and |just |quickly |hey )+", " ", t)
    t = re.sub(r" (?:for me|real quick|quickly)\s*$", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _group(m: re.Match, name: str) -> str | None:
    return m.groupdict().get(name)


def _step(word: str | None) -> float:
    if word in ("lot", "bunch", "ton"):
        return BIG_STEP_DB
    if word in ("bit", "little", "little bit", "touch", "tad"):
        return TINY_STEP_DB
    return SMALL_STEP_DB


def _target(word: str | None, default: str = "pc_audio") -> str:
    return _TARGET_WORDS.get(word or "", default)


_RULES: list[tuple[re.Pattern[str], Any]] = []


def rule(*patterns: str):
    def register(fn):
        for pattern in patterns:
            _RULES.append((re.compile(rf"^(?:{pattern})$"), fn))
        return fn

    return register


@rule(r"(?:skip|next)(?: (?:this|the|to the next))?(?: (?:one|song|track))?|skip it")
def _next(m):
    return Call("media", {"action": "next"})


@rule(r"(?:previous|last|go back)(?: (?:one|song|track))?|play the (?:previous|last) (?:song|track)|back")
def _previous(m):
    return Call("media", {"action": "previous"})


@rule(r"(?:pause|stop)(?: (?:the )?(?:music|song|spotify|it|playback))?")
def _pause(m):
    return Call("media", {"action": "pause"})


@rule(r"(?:resume|unpause|continue|play)(?: (?:the |my |some )?(?:music|song|spotify|it|playback|tunes))?"
      r"|start (?:the |my |some )?(?:music|tunes|playback)|keep playing")
def _play(m):
    return Call("media", {"action": "play"})


@rule(rf"(?:turn )?{_WHAT}? ?(?:volume )?(?P<dir>up|down){_STEP}", rf"turn (?P<dir>up|down) {_WHAT}{_STEP}")
def _volume(m):
    direction = m["dir"]
    db = _step(_group(m, "step")) * (1 if direction == "up" else -1)
    return Call("set_volume", {"target": _target(_group(m, "what")), "mode": "change", "db": db})


@rule(rf"(?P<dir>louder|quieter|softer){_STEP}", rf"(?:make )?{_WHAT} (?P<dir>louder|quieter|softer){_STEP}")
def _louder(m):
    direction = m["dir"]
    db = _step(_group(m, "step")) * (1 if direction == "louder" else -1)
    return Call("set_volume", {"target": _target(_group(m, "what")), "mode": "change", "db": db})


@rule(rf"(?P<un>un)?mute(?: {_WHAT})?")
def _mute(m):
    return Call("mute", {"target": _target(_group(m, "what")), "on": not m["un"]})


@rule(
    r"(?:(?:switch|swap|change|move|put|send|play)(?: (?:it|the sound|sound|audio|the audio|output|the output))?"
    r"(?: (?:to|on|over to|through))? )?(?:the )?(?P<where>speakers?|headphones|headset|both)"
    r"(?: please)?"
)
def _output(m):
    where = m["where"]
    where = "speakers" if where.startswith("speaker") else "headphones" if where in ("headphones", "headset") else "both"
    return Call("output", {"where": where})


@rule(
    r"what(?:'s| is) (?:playing|this song|the song|this)",
    r"what song is (?:this|playing)",
    r"(?:who is|who's) this",
)
def _now_playing(m):
    return Call("now_playing", {})


@rule(r"(?:play|put on|shuffle) (?:my )?(?:liked|saved|liked songs|saved songs|likes|favorite songs|favourite songs)(?: songs)?")
def _liked(m):
    return Call("play_my_music", {"source": "liked", "shuffle": True})


@rule(r"(?:go to )?sleep|go to bed|stop listening")
def _sleep(m):
    return Call("assistant", {"action": "sleep"})


@rule(r"wake up|start listening|i'm back")
def _wake(m):
    return Call("assistant", {"action": "wake"})


@rule(r"(?:be )?quiet(?: mode)?|shh+|shush|stop talking")
def _quiet(m):
    return Call("assistant", {"action": "quiet"})


@rule(r"talk to me|talkative(?: mode)?|chatty mode")
def _talk(m):
    return Call("assistant", {"action": "talkative"})


@rule(r"normal mode|smart mode")
def _smart(m):
    return Call("assistant", {"action": "smart"})


@rule(
    r"(?:change|switch|swap) (?:your |the )?voice",
    r"(?:next|another|different) voice",
    r"try (?:a |another )?(?:different |new |other )?voice",
)
def _voice_next(m):
    return Call("voice", {"action": "next", "name": ""})


@rule(
    r"(?:change|switch|swap|set|use|try) (?:your |the )?voice(?: to| over to)? (?P<name>[a-z0-9 ]+?)(?: voice)?",
    r"(?:change|switch|swap|set|use|try) (?:to |over to )?(?:the )?(?P<name>[a-z0-9 ]+?) voice",
    r"(?:use|try) (?:the )?(?P<name>kokoro|piper|eleven ?labs|cartesia|george|daniel|lewis|alan)",
)
def _voice_set(m):
    name = m.group("name").strip()
    if len(name) < 3 or name in {"the", "your", "my", "voice", "headphones", "speakers"}:
        return None  # not a voice name: let Claude work out what was meant
    return Call("voice", {"action": "set", "name": name})


@rule(r"(?:which|what) voice (?:is this|are you using|is that)|what do you sound like")
def _voice_which(m):
    return Call("voice", {"action": "which", "name": ""})


@rule(
    r"(?:add (?:a )?(?:new )?feature(?: idea| request)?|(?:new )?feature (?:idea|request)|idea for jarvis)"
    r"(?: for jarvis| to jarvis)? (?!(?:idea|request)$)(?P<idea>.{3,})"
)
def _feature_idea(m):
    return Call("feature_idea", {"idea": m["idea"].strip()})


@rule(r"(?:what(?:'s| is) )?(?:is )?(?:anything |my )?(?:steam )?downloading(?: (?:on )?steam)?",
      r"what(?:'s| are) (?:my )?(?:steam )?downloads",
      r"how(?:'s| is) (?:my |the )?(?:steam )?download(?:s)?(?: going)?",
      r"is (?:anything|steam) downloading")
def _steam_downloads(m):
    return Call("steam_info", {"action": "downloads", "name": ""})


@rule(r"(?:like|love|save|heart) (?:this|the|that)(?: song| track)?|like it")
def _like(m):
    return Call("like_song", {"playlist": ""})


@rule(r"cancel (?:the |my )?(?:sleep )?timer", r"(?:turn off|stop) (?:the |my )?sleep timer")
def _timer_cancel(m):
    return Call("sleep_timer", {"action": "cancel", "minutes": 0})


@rule(r"(?:stop|pause) (?:the )?(?:music|song|spotify|playback) in (?P<n>\d+|an?|half an?) ?(?P<u>minutes?|mins?|hours?|hrs?)",
      r"(?:set )?(?:a )?sleep timer(?: for| of)? (?P<n>\d+|an?|half an?) ?(?P<u>minutes?|mins?|hours?|hrs?)")
def _timer_set(m):
    n = {"a": 1, "an": 1, "half a": 0.5, "half an": 0.5}.get(m["n"], None)
    n = float(m["n"]) if n is None else n
    return Call("sleep_timer", {"action": "set", "minutes": n * (60 if m["u"].startswith(("h",)) else 1)})


@rule(r"(?:switch|go|change) to (?:the )?(?P<src>youtube|spotify|browser)(?: music| audio| player)?",
      r"(?:show|use|control) (?:the )?(?P<src>youtube|spotify|browser)(?: music| audio| player)?",
      r"(?:show|use|control) (?:the )?(?P<src>auto)(?:matic)?(?: music| player| source)?")
def _music_source(m):
    return Call("music_source", {"source": m["src"]})


@rule(r"(?:play )?(?:my |the )usual(?: music| playlist)?", r"play (?:my )?(?:usual|normal) (?:stuff|music|playlist)")
def _usual(m):
    return Call("habit", {"action": "play_usual"})


@rule(r"(?:launch|start|open|play|fire up) (?:what|whatever) i (?:played|launched|ran) (?:last|before)",
      r"(?:launch|start|play) (?:my )?last game", r"(?:launch|start) the (?:last|previous) game")
def _last_game(m):
    return Call("habit", {"action": "launch_last"})


_BRIEF = r"(?:(?:daily|morning|today's|todays) )?(?:briefing|brief|news briefing)"


@rule(r"brief me|(?:give me|run|start|do) (?:my |the |a )?" + _BRIEF + r"|(?:what's|what is|whats) (?:in )?(?:my |the )?" + _BRIEF,
      r"(?:my |the )?" + _BRIEF)
def _briefing_both(m):
    return Call("briefing", {"action": "both"})


@rule(r"(?:regenerate|refresh|update|rebuild|redo|remake|make|build) (?:my |the )?" + _BRIEF + r"(?: again| now)?",
      r"(?:make|build|get) (?:me )?(?:a )?(?:new|fresh) " + _BRIEF)
def _briefing_refresh(m):
    return Call("briefing", {"action": "refresh"})


@rule(r"(?:read|say|tell me) (?:me )?(?:my |the )?" + _BRIEF + r"(?: (?:out|out loud|again))?")
def _briefing_read(m):
    return Call("briefing", {"action": "read"})


@rule(r"(?:open|show|show me|bring up|pull up|display) (?:my |the )?" + _BRIEF + r"(?: page)?")
def _briefing_open(m):
    return Call("briefing", {"action": "open"})


_OUT = r"(?: (?:like|outside|out there|out|right|now))*"


@rule(r"(?:what's|what is|whats|how's|how is|hows) the weather" + _OUT, r"(?:the )?weather(?: report| check)?",
      r"(?:what's|what is|whats) it like outside", r"(?:what's|what is|whats) the temperature" + _OUT,
      r"how (?:cold|hot|warm) is it" + _OUT)
def _weather_now(m):
    return Call("weather", {"when": "now", "focus": "general"})


@rule(r"(?:will|is) it (?:going to |gonna )?rain(?P<when> today| tonight| tomorrow| this week)?",
      r"(?:do i|will i) need an umbrella(?P<when> today| tonight| tomorrow)?", r"is it raining(?: outside| out)?")
def _weather_rain(m):
    when = (_group(m, "when") or "").strip().replace("this week", "week")
    return Call("weather", {"when": when or ("now" if "raining" in m.group(0) else "today"), "focus": "rain"})


@rule(r"(?:what's|what is|whats|how's|how is|hows) the (?:weather|forecast)(?: like)?(?: outside)?(?: for)? (?P<when>today|tonight|tomorrow|this week)",
      r"(?:what's|what is|whats) the temperature(?: like)? (?P<when>today|tonight|tomorrow)",
      r"how (?:cold|hot|warm) (?:is it|will it be)(?: going to be)? (?P<when>today|tonight|tomorrow)",
      r"(?:what's|what is|whats) the weather (?:going to be|gonna be) like (?P<when>today|tonight|tomorrow|this week)",
      r"(?:the )?(?:weather|forecast) (?:for )?(?P<when>today|tonight|tomorrow|this week)")
def _weather_when(m):
    return Call("weather", {"when": m.group("when").replace("this week", "week"), "focus": "general"})


@rule(r"(?:(?:give me|show me|read|open) )?(?:my |the )?(?:weekly (?:recap|briefing|brief|summary)|week in review)")
def _briefing_weekly(m):
    return Call("briefing", {"action": "weekly"})


_CALL = r"(?:the |this |my )?(?:discord |voice )?(?:call|chat|voice chat|vc|voice channel)"


@rule(rf"leave {_CALL}", rf"(?:hang up|disconnect from) {_CALL}", r"leave discord")
def _discord_leave(m):
    return Call("discord", {"action": "leave"})


@rule(r"(?:are|is) (?:any|some|one) of my (?:discord )?friends (?:in|on) (?:a |the |any )?(?:discord )?(?:call|chat|voice chat|vc|voice channel|voice)s?",
      r"(?:are|is) (?:my )?(?:discord )?friends (?:in|on) (?:a |the |any )?(?:discord )?(?:call|chat|voice chat|vc|voice channel|voice)s?",
      r"(?:who of my friends|which friends) (?:is|are) (?:in|on) (?:a |the )?(?:call|vc|voice chat)")
def _discord_friends(m):
    return Call("discord", {"action": "friends_in_call"})


@rule(r"(?:who(?:'s| is)|who else is) (?:in|on) (?:the |this |my )?(?:discord |voice )?(?:call|chat|voice chat|vc|voice channel|discord)")
def _discord_who(m):
    return Call("discord", {"action": "who"})


@rule(r"(?:is |are )?(?:any ?one|any ?body|someone|somebody) (?:in|on) (?:a |the |any )?(?:discord )?(?:call|chat|voice chat|vc|voice channel|voice)s?")
def _discord_anyone(m):
    return Call("discord", {"action": "who", "name": "anyone"})


@rule(r"who(?:'s| is) (?:in|on) (?:the )?(?:vc|voice chat|voice|calls?|voice channels?) (?:in|on|at) (?:the )?(.+?)(?: server)?")
def _discord_who_server(m):
    return Call("discord", {"action": "who", "name": m.group(1)})


@rule(r"(?:read|check) (?:me )?(?:my |the )?(?:new )?discord (?:messages|notifications)", r"any (?:new )?discord messages")
def _discord_messages(m):
    return Call("discord", {"action": "messages"})


@rule(r"(?:what are |list |read |show )?(?:my |the )?reminders",
      r"(?:do i have |have i got )?any reminders(?: today)?", r"what do i (?:need|have) to (?:do|remember)(?: today)?")
def _reminders_list(m):
    return Call("reminder", {"action": "list", "text": "", "when": ""})


@rule(r"what do you (?:remember|know about me)|what(?:'s| is) in your memory|list (?:your |my )?memories")
def _memories(m):
    return Call("remember", {"action": "list", "text": ""})


@rule(r"remember (?:that )?(?P<fact>.{3,})")
def _remember(m):
    if m["fact"].strip() in ("it", "that", "this", "me", "you"):
        return None
    return Call("remember", {"action": "remember", "text": m["fact"].strip()})


@rule(r"forget (?:that |about )?(?P<fact>.{3,})")
def _forget(m):
    fact = m["fact"].strip()
    if fact in ("it", "that", "this", "me", "you", "about it") or fact.startswith(
            ("this ", "that ", "the song", "the playlist", "the music", "the game", "the track")):
        return None  # "forget this song": not about memory
    return Call("remember", {"action": "forget", "text": m["fact"].strip()})


# -- the PC itself ------------------------------------------------------------------

_PC = r"(?:the |my )?(?:pc|computer|machine|workstation)"


@rule(rf"lock(?: up)?(?: {_PC})?")
def _pc_lock(m):
    return Call("pc", {"action": "lock"})


@rule(rf"(?:put|send) {_PC} to sleep", rf"(?:put|send) {_PC} (?:into|in) sleep(?: mode)?", rf"sleep {_PC}")
def _pc_sleep(m):
    return Call("pc", {"action": "sleep"})


@rule(rf"(?:shut ?down|power off|turn off) {_PC}", r"shut ?down")
def _pc_shutdown(m):
    return Call("pc", {"action": "shutdown"})


@rule(rf"(?:restart|reboot) {_PC}", r"reboot")
def _pc_restart(m):
    return Call("pc", {"action": "restart"})


@rule(r"(?:switch|change|flip|go to) (?:the |to the |to )?(?:other |next |last |previous )?windows?")
def _pc_window(m):
    return Call("pc", {"action": "switch_window"})


@rule(r"(?:quit|exit|close|stop|kill) (?:the |this |my )?(?:game|current game|running game)")
def _pc_quit_game(m):
    return Call("pc", {"action": "quit_game"})


@rule(r"(?:what(?:'s| is) )?(?:the |my )?(?:gpu|graphics card|video card) temp(?:erature)?",
      r"how hot is (?:the |my )?(?:gpu|graphics card|video card)")
def _pc_gpu(m):
    return Call("pc", {"action": "gpu_temp"})


@rule(r"(?:what(?:'s| is) )?(?:the |my )?(?:cpu|processor) temp(?:erature)?",
      r"how hot is (?:the |my )?(?:cpu|processor)")
def _pc_cpu(m):
    return Call("pc", {"action": "cpu_temp"})


# -- desktop tile ("widget") ------------------------------------------------------

_TILE = r"(?:the |my |your )?(?:tile|widget)"  # not "overlay": that means Steam or Discord to a gamer
_FORM = r"(?P<form>full(?: size| tile)?|big|compact|(?:mini|small|tiny) pill|pill|(?:top |bottom )?banner(?: (?:at|on) (?:the )?(?:top|bottom))?)"


@rule(rf"(?:show|bring up|bring back|pop up|unhide) (?:me )?{_TILE}")
def _tile_show(m):
    return Call("tile", {"action": "show"})


@rule(rf"(?:hide|close|minimi[sz]e|put away|get rid of|dismiss) {_TILE}")
def _tile_hide(m):
    return Call("tile", {"action": "hide"})


@rule(
    rf"(?:make|turn) {_TILE} (?:a (?:bit |little )?|one size )?(?P<d>bigger|larger|smaller|tinier)",
    rf"(?P<d>grow|enlarge|expand|shrink) {_TILE}",
    rf"{_TILE} (?P<d>bigger|larger|smaller)",
)
def _tile_step(m):
    return Call("tile", {"action": "larger" if m["d"] in ("bigger", "larger", "grow", "enlarge", "expand") else "smaller"})


@rule(
    rf"(?:dock|put|move|snap|stick|pin|send) {_TILE} (?:to |on |at |over to )?(?:the )?(?P<side>left|right)(?: side| edge)?(?: of the screen)?",
    rf"{_TILE} (?:to|on|at) (?:the )?(?P<side>left|right)(?: side| edge)?",
    r"(?:side )?dock (?:to |on )?(?:the )?(?P<side>left|right)(?: side)?",
)
def _tile_side(m):
    return Call("tile", {"action": f"side_{m['side']}"})


@rule(
    rf"(?:(?:make|turn|set|switch|change|put|move) )?{_TILE}(?: (?:to|into|in|as))? (?:a |the )?{_FORM}(?: mode| size| form| view)?",
    rf"(?:switch to |go to |use )?(?:the |a )?{_FORM} (?:tile|widget)(?: mode| view)?",
    r"(?:switch to |go to |use )?(?P<form>compact|(?:mini |small |tiny )?pill|(?:top |bottom )?banner) mode",
)
def _tile_form(m):
    form = m["form"]
    if "banner" in form:
        action = "banner_bottom" if "bottom" in form else "banner_top"
    elif "pill" in form:
        action = "pill" if form == "pill" else "mini_pill"
    else:
        action = "compact" if form == "compact" else "full"
    return Call("tile", {"action": action})


def fast_path(text: str) -> Call | None:
    t = clean(text)
    if not t:
        return None
    for pattern, make in _RULES:
        m = pattern.match(t)
        if m:
            return make(m)
    return None
