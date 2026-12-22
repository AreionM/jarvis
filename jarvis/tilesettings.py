"""Settings for the desktop tile: what can be changed from the app, and how it is saved.

The tile sends `get_settings` and `set_setting` over the link (jarvis/tilebus.py).
This module is the Python side of both:

- `SCHEMA` is an explicit allowlist. A key that is not in it cannot be changed, and
  nothing here ever touches API keys or tokens (those stay in Credential Manager).
- `set_setting` checks the value by type and range, builds the new file with `tomlkit`
  (which keeps your comments and layout), runs the whole result through
  `jarvis.config.load_config` (so a bad edit can't break start-up), then replaces
  config.toml atomically and keeps one backup, config.toml.bak.
- `ConfigWatcher` notices hand edits so Jarvis can tell the tile.

Nothing here is wired into the voice loop.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import re
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import tomlkit

from .config import DEFAULT_CONFIG_PATH, Config, load_config
from .tilebus import RequestError

log = logging.getLogger(__name__)

MAX_TEXT = 300
MAX_ITEMS = 200


class _NoDefault:
    def __repr__(self) -> str:
        return "NO_DEFAULT"


NO_DEFAULT: Any = _NoDefault()

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

# ---------------------------------------------------------------------------
# Hotkeys (pynput format: "<ctrl>+<alt>+m")

_MODIFIERS = {"ctrl": "<ctrl>", "control": "<ctrl>", "alt": "<alt>", "shift": "<shift>",
              "cmd": "<cmd>", "win": "<cmd>", "windows": "<cmd>", "super": "<cmd>"}
_SPECIAL = {
    "space", "enter", "esc", "tab", "backspace", "delete", "home", "end", "insert", "pause",
    "page_up", "page_down", "up", "down", "left", "right", "print_screen", "scroll_lock",
    "menu", "media_play_pause", "media_next", "media_previous", "media_volume_up",
    "media_volume_down", "media_volume_mute",
} | {f"f{i}" for i in range(1, 25)}
_SPECIAL_ALIASES = {"escape": "esc", "return": "enter", "del": "delete", "pgup": "page_up",
                    "pgdn": "page_down", "prtsc": "print_screen"}


def normalize_hotkey(text: str) -> str:
    """"Ctrl+Alt+M" -> "<ctrl>+<alt>+m". Empty means no hotkey. Raises ValueError in plain words."""
    text = text.strip()
    if not text:
        return ""
    mods: list[str] = []
    key = ""
    for raw in text.split("+"):
        tok = raw.strip()
        if not tok:
            raise ValueError("a hotkey looks like Ctrl+Alt+M")
        low = tok.lower().strip("<>")
        if low in _MODIFIERS:
            mod = _MODIFIERS[low]
            if mod in mods:
                raise ValueError(f"{low} appears twice")
            mods.append(mod)
            continue
        if key:
            raise ValueError("a hotkey has one main key plus Ctrl, Alt or Shift")
        low = _SPECIAL_ALIASES.get(low, low)
        if low in _SPECIAL:
            key = f"<{low}>"
        elif len(tok) == 1 and tok.isprintable() and not tok.isspace():
            key = tok.lower()
        else:
            raise ValueError(f"I don't know the key {tok!r}")
    if not mods:
        raise ValueError("a hotkey needs Ctrl, Alt or Shift too, so it can't clash with typing")
    if not key:
        raise ValueError("a hotkey needs a main key, like M")
    order = ["<ctrl>", "<alt>", "<shift>", "<cmd>"]
    return "+".join([m for m in order if m in mods] + [key])


# ---------------------------------------------------------------------------
# The schema

@dataclass(frozen=True)
class Item:
    key: str
    section: str
    label: str
    help: str
    type: str  # bool | int | float | choice | text | list | map | hotkey | device
    restart: bool = True
    choices: tuple[str, ...] = ()
    labels: tuple[str, ...] = ()  # choice: what the app shows for each choice (same order)
    min: float | None = None
    max: float | None = None
    optional: bool = False  # text/device: empty clears the setting
    item_choices: tuple[str, ...] = ()  # list: allowed entries
    advanced: bool = False
    # Where it lives in config.toml; None for special items that have their own reader/writer.
    path: tuple[str, ...] | None = None
    group: str = ""  # the settings page it's on (from SECTION_GROUP)
    words: str = ""  # extra search words: what someone might type to find it
    default: Any = NO_DEFAULT  # what "Reset" puts back; NO_DEFAULT for lists you build yourself

    def describe(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "key": self.key, "group": self.group, "section": self.section, "label": self.label,
            "help": self.help, "type": self.type, "restart": self.restart,
        }
        if self.choices:
            if self.labels:
                d["choices"] = [{"value": c, "label": lab} for c, lab in zip(self.choices, self.labels, strict=True)]
            else:
                d["choices"] = list(self.choices)
        if self.item_choices:
            d["item_choices"] = list(self.item_choices)
        if self.min is not None:
            d["min"] = self.min
        if self.max is not None:
            d["max"] = self.max
        if self.optional:
            d["optional"] = True
        if self.advanced:
            d["advanced"] = True
        if self.words:
            d["keywords"] = self.words.split()
        if self.default is not NO_DEFAULT:
            d["default"] = list(self.default) if isinstance(self.default, (list, tuple)) else self.default
        return d


def _i(key: str, section: str, label: str, help: str, type: str, **kw: Any) -> Item:
    path = kw.pop("path", None)
    if path is None and "." in key:
        path = tuple(key.split("."))
    return Item(key, section, label, help, type, path=path, group=SECTION_GROUP[section], **kw)


CHANNELS = ("mic", "pc_audio", "music")
ENGINES = ("piper", "kokoro", "elevenlabs", "cartesia")
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "never")

# Each section belongs to one group: a page in the app's settings (the list on the left).
# The order here is the order of the pages; the tile adds its own "Tile" page after General.
SECTION_GROUP: dict[str, str] = {
    "You": "General", "Startup": "General", "Web lookups": "General",
    "Question history": "General", "For testing": "General",
    "Wake word": "Wake word", "Wake check": "Wake word", "Only my voice": "Wake word",
    "Microphone": "Listening", "When you talk": "Listening", "Follow-ups": "Listening",
    "Speech recognition": "Speech recognition", "Whisper": "Speech recognition",
    "Replies": "Voice", "Voice": "Voice", "Online voices": "Voice",
    "Hotkeys": "Hotkeys",
    "Spotify": "Music", "Browser music": "Music",
    "Apps": "Apps and games", "Games": "Apps and games", "Steam": "Apps and games",
    "Temperatures": "Apps and games",
    "Ducking": "Audio mixer", "Mixer channels": "Audio mixer",
    "Discord mic": "Discord", "Discord link": "Discord", "Call alerts": "Discord",
    "Briefing": "Briefing", "Weather": "Briefing", "News": "Briefing", "Briefing page": "Briefing",
}
GROUPS: tuple[str, ...] = tuple(dict.fromkeys(SECTION_GROUP.values()))

SCHEMA: tuple[Item, ...] = (
    # --- General
    _i("user.name", "You", "What Jarvis calls you",
       "Your first name or a nickname. Jarvis uses it when it talks about you. Leave it empty "
       "for no name.", "text", optional=True, words="name nickname me owner"),
    _i("startup.logon", "Startup", "Start Jarvis when I sign in",
       "Starts Jarvis automatically when you sign in to Windows.", "bool", restart=False,
       path=None, words="logon boot autostart windows login launch"),
    _i("tile.enabled", "Startup", "Open the tile when Jarvis starts",
       "Off means Jarvis runs with only the tray icon.", "bool", words="widget window tray show"),
    _i("web.enabled", "Web lookups", "Let Jarvis search the web",
       "Jarvis can look things up online when you ask a question it can't answer from memory "
       "(\"when does that game come out?\"). Each search costs about 1 US cent on your Claude "
       "account. Only the lookup goes online: it can't act on your PC.", "bool", restart=True,
       words="internet search google look up online questions"),
    _i("web.daily_cap", "Web lookups", "Most searches per day",
       "Jarvis stops searching for the day after this many. 0 means none.", "int",
       min=0, max=500, restart=False, words="limit cost budget spend"),
    _i("web.max_searches", "Web lookups", "Most searches per question",
       "A question can use up to this many searches before Jarvis answers.", "int",
       min=1, max=8, restart=False, advanced=True, words="limit cost"),
    _i("history.enabled", "Question history", "Remember my questions",
       "Jarvis keeps your questions and its answers on this PC so it can recall them later "
       "(\"what was that game I asked about yesterday?\"). Say \"forget what I've asked\" or run "
       "uv run jarvis tool history clear to wipe them.", "bool", restart=True,
       words="memory recall past questions privacy"),
    _i("history.keep_days", "Question history", "How long to keep them (days)",
       "Older questions are dropped.", "int", min=1, max=365, restart=False, advanced=True,
       words="memory privacy"),
    _i("tile.log", "For testing", "Record the tile's messages",
       "Writes every message between Jarvis and the tile to logs/tile.jsonl, for finding "
       "problems. Leave it off normally.", "bool", advanced=True, words="debug log troubleshoot"),
    # --- Wake word
    _i("wake.threshold", "Wake word", "Wake sensitivity",
       "How sure Jarvis must be before it wakes. Lower hears you more easily but may wake by "
       "itself; higher wakes less often but may miss you.", "float", min=0.1, max=0.9,
       words="threshold hotword false wakes trigger misses sensitive"),
    _i("wake.bare_jarvis", "Wake word", "Wake on just \"Jarvis\"",
       "Also wake when you say plain \"Jarvis\" without \"hey\". Turn it off if Jarvis wakes too often.",
       "bool", words="hey hotword plain"),
    _i("wake.bare_threshold", "Wake word", "Sensitivity for just \"Jarvis\"",
       "Same idea as wake sensitivity, for the plain \"Jarvis\" wake. Lower hears you more easily.",
       "float", min=0.1, max=0.9, advanced=True, words="threshold hotword"),
    _i("wake.chime", "Wake word", "Chime when it hears the wake word",
       "Play a short sound when Jarvis wakes, so you know it is listening.", "bool",
       words="sound beep ding"),
    _i("wake.cooldown_s", "Wake word", "Pause after a command (seconds)",
       "Seconds to ignore the wake word after a command, so one \"hey Jarvis\" can't count twice.",
       "float", min=0.0, max=10.0, words="cooldown double twice"),
    _i("wake.peak_frames", "Wake word", "Wake settling time",
       "How many 80 ms steps Jarvis waits for the wake score to peak before it decides.", "int",
       min=0, max=5, advanced=True, words="peak frames delay"),
    _i("wake.check", "Wake check", "Confirm the wake word was spoken",
       "After a wake, the speech model listens to the last moment and drops the wake unless it "
       "hears \"Jarvis\". Stops whistles and noises from waking Jarvis or muting your mic, for "
       "about a tenth of a second more delay.", "bool",
       words="false wakes whistle noise verify double check"),
    _i("wake.check_window_s", "Wake check", "How much to listen back (seconds)",
       "How many seconds before the wake the check listens to for \"Jarvis\".", "float",
       min=0.3, max=3.0, advanced=True, words="window false wakes"),
    _i("wake.check_match", "Wake check", "How close to \"Jarvis\" it must sound",
       "From 0.05 (anything close) to 1 (exactly \"Jarvis\"). Higher drops more false wakes but "
       "may drop real ones.", "float", min=0.05, max=1.0, advanced=True,
       words="match strict false wakes"),
    _i("wake.verifier", "Only my voice", "Only wake for my voice",
       "After you have trained Jarvis on your own voice clips, a wake must also sound like you. "
       "Does nothing until you have trained it.", "bool", words="verifier speaker personal trained"),
    _i("wake.verifier_threshold", "Only my voice", "Voice check strictness",
       "How closely a wake must sound like you. Higher is stricter.", "float", min=0.0, max=0.95,
       advanced=True, words="verifier speaker"),
    # --- Listening
    _i("audio.input_device", "Microphone", "Microphone",
       "Which microphone Jarvis listens to. Pick one from the list, or leave empty to use the "
       "computer's default.", "device", optional=True, words="mic input device headset"),
    _i("record.start_timeout_s", "When you talk", "How long to wait for you to start (seconds)",
       "Jarvis gives up if you haven't started talking this many seconds after the wake word.",
       "float", min=1.0, max=15.0, restart=False, words="timeout no command heard wait"),
    _i("record.end_silence_s", "When you talk", "Pause that ends a command (seconds)",
       "How long you must be quiet before Jarvis decides you're done. Shorter feels faster; "
       "if it cuts you off mid-sentence, make this longer.", "float", min=0.2, max=2.0,
       restart=False, words="silence cut off speed fast slow endpoint delay"),
    _i("record.max_s", "When you talk", "Longest command (seconds)",
       "Jarvis stops listening after this long, however much you are still saying.", "float",
       min=3.0, max=30.0, restart=False, words="maximum length limit"),
    _i("record.vad_threshold", "When you talk", "Speech detection level",
       "How much a sound must look like speech to count as you talking. Raise it in a noisy room.",
       "float", min=0.1, max=0.9, advanced=True, words="vad noise voice activity"),
    _i("record.short_end_silence_s", "When you talk", "Pause allowed after a short start (seconds)",
       "While you've only said a word or two, Jarvis waits this long before deciding you're done, "
       "so a pause after \"Jarvis\" doesn't cut you off.", "float", min=0.2, max=2.5, restart=False,
       advanced=True, words="silence cut off"),
    _i("record.short_speech_s", "When you talk", "What counts as a short start (seconds)",
       "How much speech Jarvis needs before it uses the normal pause.", "float", min=0.0, max=2.0,
       restart=False, advanced=True),
    _i("followup.enabled", "Follow-ups", "Listen for a follow-up",
       "After Jarvis answers a question out loud, it listens a few seconds more so you can ask "
       "another without saying \"Jarvis\" again.", "bool", restart=False,
       words="conversation follow up again ask more"),
    _i("followup.window_s", "Follow-ups", "How long to wait for a follow-up (seconds)",
       "How long Jarvis waits for you to start talking after an answer.", "float",
       min=1.0, max=15.0, restart=False, words="conversation window"),
    _i("followup.max_turns", "Follow-ups", "Follow-ups in a row",
       "How many follow-ups Jarvis takes before you need the wake word again.", "int",
       min=1, max=10, restart=False, words="conversation turns"),
    _i("followup.memory_s", "Follow-ups", "How long Jarvis remembers the conversation (seconds)",
       "The last few exchanges stay in Claude's context this long, so \"and tomorrow?\" makes sense.",
       "float", min=10.0, max=600.0, restart=False, advanced=True, words="context memory"),
    _i("bargein.enabled", "Follow-ups", "Let me interrupt Jarvis",
       "While Jarvis is talking you can say \"stop\", or \"Jarvis\" and a new command, and he "
       "stops at once. If he hears himself through your speakers and cuts himself off, turn this "
       "off or use headphones.", "bool", restart=False,
       words="barge in interrupt stop talking silence shut up cut off"),
    _i("bargein.stop_words", "Follow-ups", "Stop when I say \"stop\"",
       "Words like stop, shut up and enough cut Jarvis off while he talks.", "bool", restart=False,
       advanced=True, words="interrupt silence"),
    _i("bargein.wake", "Follow-ups", "Stop when I say \"Jarvis\"",
       "Saying \"Jarvis\" while he talks cuts him off and takes your new command.", "bool",
       restart=False, advanced=True, words="interrupt wake word"),
    # --- Speech recognition
    _i("stt.engine", "Speech recognition", "Speech recognizer",
       "Parakeet is fast (about a fifth of a second per command). Whisper is the older, slower "
       "choice. Parakeet needs a one-time download: uv run jarvis stt download.", "choice",
       choices=("parakeet", "whisper"), labels=("Parakeet (fast)", "Whisper"),
       words="stt transcribe transcription model engine"),
    _i("stt.cpu_threads", "Speech recognition", "Processor threads",
       "How many processor threads recognition may use. Fewer leaves more for games.", "int",
       min=1, max=16, words="cpu cores performance"),
    _i("stt.vocabulary", "Speech recognition", "Words to expect",
       "Names and words Jarvis should listen for, such as app or game names it mishears.", "list",
       words="mishears hints names words vocabulary"),
    _i("stt.add_game_names", "Speech recognition", "Expect my installed game names",
       "Also give the recognizer the names of your installed games, most recently played first.",
       "bool", words="steam games hints"),
    _i("stt.max_game_names", "Speech recognition", "How many game names",
       "The most game names to add. The recognizer only reads about 200 words of hints.", "int",
       min=0, max=100, advanced=True),
    _i("stt.model", "Whisper", "Whisper model",
       "Only used when the recognizer is Whisper. Bigger models understand you better but take "
       "longer. \"small.en\" is a good balance; \"base.en\" is faster.", "choice",
       choices=("tiny.en", "base.en", "small.en", "medium.en"), words="stt size"),
    _i("stt.compute_type", "Whisper", "Number format",
       "How the recognition model does its sums. Leave this unless you know you need to change it.",
       "choice", choices=("int8", "float32"), advanced=True),
    _i("stt.beam_size", "Whisper", "Search width",
       "Higher is a little more accurate and a little slower.", "int", min=1, max=5, advanced=True,
       words="beam"),
    # --- Voice
    _i("replies.mode", "Replies", "How much Jarvis talks",
       "Smart: a chime for routine things, speech only when there is news. Quiet: chimes only. "
       "Talkative: speaks every reply.", "choice", choices=("smart", "quiet", "talkative"),
       labels=("Smart", "Quiet", "Talkative"), restart=False,
       words="quiet mode talk speak chime silent"),
    _i("replies.thinking_tick", "Replies", "Tick while thinking",
       "A soft tick when a command needs a few seconds, so you know Jarvis heard you.", "bool",
       restart=False, words="sound working on it"),
    _i("replies.engine", "Voice", "Voice engine",
       "Who speaks. Piper and Kokoro run on this computer; ElevenLabs and Cartesia are online "
       "voices that need a key (set with `jarvis keys`).", "choice", choices=ENGINES,
       labels=("Piper", "Kokoro", "ElevenLabs", "Cartesia"), words="tts speech text to speech"),
    _i("replies.fallback", "Voice", "Voice when offline",
       "What speaks when an online voice can't be reached. It must work without internet.",
       "choice", choices=("piper", "kokoro", "none"), labels=("Piper", "Kokoro", "None (chimes only)"),
       words="offline internet backup tts"),
    _i("replies.volume", "Voice", "Voice volume",
       "How loud Jarvis speaks, from 0 to 1, on top of the mixer's own volume.", "float",
       min=0.0, max=1.0, restart=False, words="loud quiet level"),
    _i("replies.speed", "Voice", "Voice speed",
       "1 is normal; 1.15 is a bit faster.", "float", min=0.5, max=2.0, restart=False,
       words="fast slow rate"),
    _i("replies.voice", "Voice", "Piper voice",
       "Name of the Piper voice, for example en_GB-alan-medium. Download it once with "
       "`jarvis voice download`.", "text", words="tts"),
    _i("replies.voices.kokoro", "Voice", "Kokoro voice",
       "Name of the Kokoro voice, for example bm_george. Empty uses the default.", "text",
       optional=True, words="tts"),
    _i("replies.voices.elevenlabs", "Online voices", "ElevenLabs voice",
       "The voice id from `jarvis voice list elevenlabs`. Empty uses the default.", "text",
       optional=True, words="tts cloud"),
    _i("replies.voices.cartesia", "Online voices", "Cartesia voice",
       "The voice id from `jarvis voice list cartesia`.", "text", optional=True, words="tts cloud"),
    _i("replies.elevenlabs_model", "Online voices", "ElevenLabs model",
       "Which ElevenLabs model to use. Turbo is the default; Flash is quicker.", "choice",
       choices=("eleven_v4_turbo", "eleven_flash_v2_5"), labels=("Turbo v4", "Flash v2.5"),
       advanced=True, words="tts cloud"),
    _i("replies.cartesia_model", "Online voices", "Cartesia model",
       "Which Cartesia model to use.", "text", advanced=True, words="tts cloud"),
    _i("replies.cloud_timeout_s", "Online voices", "How long to wait for an online voice (seconds)",
       "After this long, Jarvis uses the offline voice instead.", "float", min=1.0, max=15.0,
       advanced=True, words="timeout internet slow"),
    _i("replies.stream", "Online voices", "Start speaking straight away",
       "Play an online voice's reply as it arrives instead of waiting for the whole sentence.",
       "bool", advanced=True, words="streaming latency fast"),
    # --- Hotkeys
    _i("hotkeys.mute_listening", "Hotkeys", "Mute listening",
       "Stops and starts Jarvis hearing the wake word. Works everywhere, even in a game. "
       "Empty turns it off.", "hotkey", words="shortcut keyboard keybind"),
    _i("hotkeys.push_to_talk", "Hotkeys", "Talk now",
       "Press, then say a command without the wake word. Empty turns it off.", "hotkey",
       words="push to talk ptt shortcut keyboard keybind"),
    _i("hotkeys.stop_talking", "Hotkeys", "Stop Jarvis talking",
       "Cuts Jarvis off while he is speaking. Works everywhere, even in a game. Empty turns it off.",
       "hotkey", words="interrupt silence quiet shut up shortcut keyboard keybind"),
    _i("hotkeys.toggle_tile", "Hotkeys", "Show or hide the tile",
       "Shows or hides this tile from anywhere, even in a game. Empty turns it off.", "hotkey",
       words="widget shortcut keyboard keybind"),
    # --- Music
    _i("spotify.music_volume", "Spotify", "Music volume controls",
       "What \"turn the music down\" changes: Spotify's own volume, or the music channel "
       "in your audio mixer.", "choice", choices=("spotify", "mixer"),
       labels=("Spotify's own volume", "Mixer music channel"), default="spotify",
       words="volume louder quieter"),
    _i("spotify.playlists", "Spotify", "Playlist shortcuts",
       "Playlists you own or follow are found by name. Add one here to give it a nickname or "
       "to reach one Spotify hides from apps. Paste the share link or the id.", "map",
       restart=False, words="discover weekly nickname"),
    _i("music.browser", "Browser music", "Show music playing in a browser",
       "Also show and control music from a browser (like YouTube) on the tile, through Windows' "
       "media controls.", "bool", words="youtube web"),
    _i("music.browser_label", "Browser music", "Name for browser music",
       "What the music card calls browser music. Windows doesn't say which site it is.", "text",
       advanced=True, words="youtube label"),
    # --- Apps and games
    _i("apps.programs", "Apps", "Apps Jarvis may open and close",
       "Name you say, and the program it starts. Only apps listed here can be opened or closed.",
       "map", restart=False, path=("apps",), words="programs open close launch whitelist"),
    _i("apps.nicknames", "Apps", "App nicknames",
       "Other names you can say for an app. Nickname, and the app it means.", "map",
       restart=False, path=("apps",), words="alias also mishears"),
    _i("apps.processes", "Apps", "Program to close",
       "Only needed when the program that keeps running isn't the one that starts it. "
       "App name, and the program name to close.", "map", restart=False, advanced=True,
       path=("apps",), words="process exe quit"),
    _i("games.aliases", "Games", "Game nicknames",
       "Nickname, and the installed game's name.", "map", restart=False,
       words="alias mishears steam"),
    _i("steam.path", "Steam", "Steam folder",
       "Leave empty and Jarvis finds Steam itself.", "text", optional=True, default="",
       words="games library install path"),
    _i("pc.sensors_url", "Temperatures", "Temperature source",
       "Where Jarvis reads CPU and GPU temperatures: a hardware monitor's web server on this PC "
       "(LibreHardwareMonitor: Options > Remote Web Server).", "text", restart=False,
       advanced=True, words="gpu cpu temps hardware monitor sensors"),
    # --- Audio mixer
    _i("ducking.enabled", "Ducking", "Lower the PC audio while I talk to Jarvis",
       "Turns PC audio down while you speak and while Jarvis answers, then puts it back exactly.",
       "bool", restart=False, words="duck quieter game music volume"),
    _i("ducking.targets", "Ducking", "Channels to lower",
       "Which mixer channels get turned down.", "list", item_choices=CHANNELS, restart=False,
       words="duck"),
    _i("ducking.db", "Ducking", "How much to lower while listening (dB)",
       "10 is about half as loud.", "float", min=0.0, max=40.0, restart=False,
       words="duck decibels depth"),
    _i("ducking.reply_db", "Ducking", "How much to lower while Jarvis answers (dB)",
       "Smaller, because Jarvis's voice plays through the same channel.", "float",
       min=0.0, max=40.0, restart=False, words="duck decibels depth"),
    _i("voicemeeter.mic", "Mixer channels", "Microphone channel",
       "The mixer input that carries your microphone, written like Strip[0].", "text",
       words="strip input mic"),
    _i("voicemeeter.pc_audio", "Mixer channels", "PC audio channel",
       "The mixer input that carries all computer sound, written like Strip[3].", "text",
       words="strip input"),
    _i("voicemeeter.music", "Mixer channels", "Music channel",
       "The mixer input for music alone, written like Strip[4].", "text",
       words="strip input"),
    _i("voicemeeter.speakers", "Mixer channels", "Speakers output",
       "The mixer output for your speakers, written like Bus[0].", "text",
       words="bus output"),
    _i("voicemeeter.headphones", "Mixer channels", "Headphones output",
       "The mixer output for your headphones, written like Bus[1].", "text",
       words="bus output headset"),
    # --- Discord
    _i("discord.mute_mic_while_listening", "Discord mic", "Mute my mic while Jarvis listens",
       "Mutes your microphone in the mixer while Jarvis records a command, so friends on a call "
       "don't hear it. (The wake word itself still gets through.)", "bool", restart=False,
       words="call friends voice chat"),
    _i("discord.enabled", "Discord link", "Connect to the Discord app",
       "Lets Jarvis mute, deafen, join and leave calls, say who's talking and read your Discord "
       "messages out. Needs a one-time setup first (docs/discord.md, then `jarvis discord login`).",
       "bool", words="rpc link integration"),
    _i("discord.read_messages", "Discord link", "Keep my Discord messages for Jarvis",
       "Keeps the messages Discord pops up (in memory only, never saved) so \"read my Discord\" "
       "and the briefing can use them.", "bool", restart=False, words="notifications dms"),
    _i("discord.asks_to_reminders", "Discord link", "Turn invites into reminders",
       "When a friend asks something like \"wanna game tonight?\", put it on the briefing as a "
       "reminder.", "bool", restart=False, words="game tonight invite"),
    _i("discord.watch_servers", "Call alerts", "Servers to watch",
       "Server names whose voice channels Jarvis keeps an eye on. Their voice channels are "
       "shared out between them. Changes apply at once.", "list", restart=False,
       words="guilds voice channels monitor"),
    _i("discord.watch_limit", "Call alerts", "Most channels to watch",
       "The most voice channels to watch in all. 0 means no limit.", "int", min=0, max=500,
       restart=False, advanced=True, words="limit channels cap"),
    _i("discord.watch_channels", "Call alerts", "Extra channels to watch",
       "Voice channel ids (Discord: Settings > Advanced > Developer Mode, then right-click a "
       "channel > Copy Channel ID).", "list", advanced=True, restart=False, words="voice channel id"),
    _i("discord.friends", "Call alerts", "My Discord friends",
       "Discord names or ids that count as friends for the call alert. Discord won't let this app read "
       "your friends list, so you can also say \"add everyone in <call> as friends\" while they're in "
       "a call. With nobody listed, everyone counts.", "list", restart=False, words="friends list people names"),
    _i("discord.nicknames", "Call alerts", "Nicknames for people",
       "What you call someone, and who they are on Discord. Say \"call that person Metal Wolf\" and Jarvis "
       "saves it here. Jarvis uses the nickname when it reads messages and says who's in a call, and you can say it.",
       "map", restart=False, words="nickname name call person friend alias"),
    _i("discord.call_alert", "Call alerts", "Tell me when friends join a call",
       "A quiet note on the tile when enough friends are in a watched voice channel you're not in. "
       "It names who is there, friends first.",
       "bool", restart=False, words="friends voice channel notify"),
    _i("discord.call_alert_friends", "Call alerts", "How many friends count",
       "How many friends must be in the channel before Jarvis tells you (1 = any friend).", "int",
       min=1, max=50, restart=False, words="friends"),
    _i("discord.call_alert_cooldown_min", "Call alerts", "Quiet time after an alert (minutes)",
       "Minutes before Jarvis tells you about the same channel again.", "int", min=1, max=1440,
       restart=False, advanced=True, words="cooldown"),
    # --- Briefing (v1.6)
    _i("briefing.enabled", "Briefing", "Daily briefing",
       "A short spoken briefing plus a page with more: reminders, weather, your games' news and "
       "sales, headlines and a recap. Say \"brief me\" any time.", "bool",
       words="morning news summary"),
    _i("briefing.offer", "Briefing", "Offer it each day",
       "The first time you're at the PC each day, Jarvis says \"Your briefing's ready\" and waits "
       "for a yes.", "bool", restart=False, words="morning"),
    _i("briefing.offer_from_hour", "Briefing", "Not before (hour)",
       "Don't offer the briefing before this hour, so a late night doesn't count as the next "
       "morning. 0 to 23.", "int", min=0, max=23, restart=False, advanced=True,
       words="time morning"),
    _i("briefing.hold_in_game", "Briefing", "Wait while I'm in a game",
       "Hold the offer while a Steam game is running; ask when it closes.", "bool", restart=False,
       words="gaming"),
    _i("briefing.hold_in_call", "Briefing", "Wait while I'm in a call",
       "Hold the offer while Discord (or another call app) is using the microphone.", "bool",
       restart=False, words="voice chat"),
    _i("briefing.weekly_day", "Briefing", "Weekly recap day",
       "On this day the briefing is the bigger weekly recap.", "choice", choices=DAYS,
       labels=tuple(d.capitalize() for d in DAYS), restart=False, words="week summary stats"),
    _i("briefing.location", "Weather", "Weather location",
       "Auto asks Windows where the PC is (Settings > Privacy > Location must allow desktop apps) "
       "and uses the city below if it can't. City always uses the city. Off leaves weather out.",
       "choice", choices=("auto", "city", "off"), labels=("Auto", "My city", "Off"),
       restart=False, words="forecast gps where"),
    _i("briefing.city", "Weather", "City",
       "Your town or city, for the weather when Windows location is off.", "text", optional=True,
       restart=False, words="town forecast"),
    _i("briefing.units", "Weather", "Units",
       "Auto uses Fahrenheit and a 12-hour clock in the US, Celsius and 24 hours elsewhere.",
       "choice", choices=("auto", "metric", "imperial"), labels=("Auto", "Metric", "Imperial"),
       restart=False, words="celsius fahrenheit temperature clock"),
    _i("briefing.topics", "News", "News topics",
       "Extra things to look for in the news, besides what you've asked Jarvis about lately.",
       "list", restart=False, words="interests headlines"),
    _i("briefing.news_feeds", "News", "News feeds",
       "RSS feed addresses for the news section (https only).", "list", restart=False,
       advanced=True, words="rss sites headlines"),
    _i("briefing.style", "Briefing page", "Page look",
       "Redline is the default; cyan swaps the colours; ghost is lighter; banner has a red header.",
       "choice", choices=("redline", "cyan", "ghost", "banner"),
       labels=("Redline", "Cyan", "Ghost", "Banner"), restart=False, words="theme colour color"),
    _i("briefing.screen", "Briefing page", "Open the page on",
       "Second opens it on your other screen (the main one if there's only one).", "choice",
       choices=("second", "main"), labels=("Second screen", "Main screen"), restart=False,
       words="monitor display"),
)

SCHEMA_BY_KEY: dict[str, Item] = {it.key: it for it in SCHEMA}
assert len(SCHEMA_BY_KEY) == len(SCHEMA), "duplicate schema key"


def _code_default(item: Item) -> Any:
    """The value Jarvis uses when config.toml doesn't set this key (from jarvis/config.py)."""
    if item.default is not NO_DEFAULT or item.type == "map" or item.path is None:
        return item.default
    from . import config as c

    section, _, rest = item.key.partition(".")
    cls = {f.name: f.type for f in dataclasses.fields(c.Config)}.get(section)
    dc = getattr(c, cls, None) if isinstance(cls, str) else cls
    if dc is None or not dataclasses.is_dataclass(dc):
        return NO_DEFAULT
    if section == "replies" and rest.startswith("voices."):
        return ""
    f = {f.name: f for f in dataclasses.fields(dc)}.get(rest)
    if f is None:
        return NO_DEFAULT
    if f.default is not dataclasses.MISSING:
        return "" if f.default is None else f.default
    if f.default_factory is not dataclasses.MISSING:
        return f.default_factory()
    return NO_DEFAULT


SCHEMA = tuple(dataclasses.replace(it, default=_code_default(it)) for it in SCHEMA)
SCHEMA_BY_KEY = {it.key: it for it in SCHEMA}


# ---------------------------------------------------------------------------
# Coercion (value from the tile or the CLI -> clean Python value)

def _bad(item: Item, why: str) -> RequestError:
    return RequestError(f"{item.label}: {why}")


def _num(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v.strip())
        except ValueError:
            return None
    return None


def _fmt(x: float) -> str:
    return f"{x:g}"


def _range_error(item: Item) -> RequestError:
    if item.min is not None and item.max is not None:
        return RequestError(f"{item.label} must be between {_fmt(item.min)} and {_fmt(item.max)}")
    if item.min is not None:
        return RequestError(f"{item.label} must be at least {_fmt(item.min)}")
    return RequestError(f"{item.label} must be at most {_fmt(item.max or 0)}")


def _clean_text(item: Item, v: Any, what: str = "") -> str:
    if not isinstance(v, str):
        raise _bad(item, f"{what or 'this'} should be text")
    s = v.strip()
    if _CONTROL.search(s):
        raise _bad(item, "it can't contain line breaks or control characters")
    if len(s) > MAX_TEXT:
        raise _bad(item, f"it is too long (the limit is {MAX_TEXT} characters)")
    return s


def _parse_json_or(v: Any, want: type) -> Any:
    if isinstance(v, str) and v.strip()[:1] in ("[", "{"):
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v


def coerce(item: Item, v: Any) -> Any:
    """Check a value for this item and return it in its stored form, or raise RequestError."""
    t = item.type
    if t == "bool":
        if isinstance(v, bool):
            return v
        if isinstance(v, str) and v.strip().lower() in ("true", "yes", "on", "1"):
            return True
        if isinstance(v, str) and v.strip().lower() in ("false", "no", "off", "0"):
            return False
        raise _bad(item, "choose on or off")
    if t in ("int", "float"):
        n = _num(v)
        if n is None or n != n or n in (float("inf"), float("-inf")):
            raise _bad(item, "enter a number")
        if t == "int":
            if n != int(n):
                raise _bad(item, "enter a whole number")
            n = int(n)
        if (item.min is not None and n < item.min) or (item.max is not None and n > item.max):
            raise _range_error(item)
        return n if t == "int" else float(n)
    if t == "choice":
        s = _clean_text(item, v) if isinstance(v, str) else None
        if s is None:
            raise _bad(item, "pick one of the choices")
        for c in item.choices:
            if c.lower() == s.lower():
                return c
        raise _bad(item, "pick one of: " + ", ".join(item.choices))
    if t in ("text", "device"):
        s = _clean_text(item, v)
        if not s and not item.optional:
            raise _bad(item, "it can't be empty")
        return s
    if t == "hotkey":
        if not isinstance(v, str):
            raise _bad(item, "a hotkey looks like Ctrl+Alt+M")
        try:
            return normalize_hotkey(v)
        except ValueError as e:
            raise _bad(item, str(e)) from None
    if t == "list":
        v = _parse_json_or(v, list)
        if isinstance(v, str):
            v = [p for p in v.split(",")]
        if not isinstance(v, (list, tuple)):
            raise _bad(item, "it should be a list")
        if len(v) > MAX_ITEMS:
            raise _bad(item, f"too many entries (the limit is {MAX_ITEMS})")
        out: list[str] = []
        for entry in v:
            s = _clean_text(item, entry, "each entry")
            if not s:
                continue
            if item.item_choices and s not in item.item_choices:
                raise _bad(item, f"{s!r} isn't one of: " + ", ".join(item.item_choices))
            if s not in out:
                out.append(s)
        return out
    if t == "map":
        v = _parse_json_or(v, dict)
        if not isinstance(v, dict):
            raise _bad(item, "it should be a list of name and value pairs")
        if len(v) > MAX_ITEMS:
            raise _bad(item, f"too many entries (the limit is {MAX_ITEMS})")
        m: dict[str, str] = {}
        for k, val in v.items():
            ks = _clean_text(item, k, "each name")
            vs = _clean_text(item, val, f"the value for {k!r}")
            if not ks or not vs:
                raise _bad(item, "names and values can't be empty")
            if item.key.startswith("apps."):
                ks = ks.lower()
            if ks in m:
                raise _bad(item, f"{ks!r} appears twice")
            m[ks] = vs
        return m
    raise AssertionError(f"unknown type {t}")  # pragma: no cover


# ---------------------------------------------------------------------------
# Reading

def _startup_on() -> bool:
    try:
        from . import startup

        return bool(startup.shortcut_path().exists())
    except Exception:  # not on Windows, no APPDATA: report "off" rather than fail
        return False


def _read(item: Item, cfg: Config) -> Any:
    k = item.key
    if k == "startup.logon":
        return _startup_on()
    if k == "apps.programs":
        from .tools.apps import parse_apps

        return {name: a.command for name, a in parse_apps(cfg.apps).items()}
    if k == "apps.processes":
        return {n.lower(): v["process"] for n, v in cfg.apps.items() if isinstance(v, dict) and v.get("process")}
    if k == "apps.nicknames":
        from .tools.apps import parse_apps

        return {nick: name for name, a in parse_apps(cfg.apps).items() for nick in a.also}
    if k == "games.aliases":
        return dict(cfg.games.get("aliases", {}))
    if k == "spotify.playlists":
        return dict(cfg.spotify.get("playlists", {}))
    if k == "steam.path":
        return str(cfg.steam.get("path", ""))
    if k == "spotify.music_volume":
        return str(cfg.spotify.get("music_volume", "spotify"))
    if k.startswith("replies.voices."):
        return cfg.replies.voices.get(k.rsplit(".", 1)[1], "")
    if k.startswith("voicemeeter."):
        return cfg.voicemeeter.get(k.split(".", 1)[1], "")
    section, name = k.split(".", 1)
    val = getattr(getattr(cfg, section), name)
    if val is None:
        return ""
    return list(val) if isinstance(val, list) else val


def get_settings(path: Path | str = DEFAULT_CONFIG_PATH) -> dict[str, Any]:
    """{"values": {key: value}, "schema": [item, ...]} for the tile."""
    try:
        cfg = load_config(path)
    except (OSError, ValueError, TypeError) as e:
        raise RequestError(f"I can't read config.toml: {e}") from None
    return {
        "values": {it.key: _read(it, cfg) for it in SCHEMA},
        "schema": [it.describe() for it in SCHEMA],
        "groups": list(GROUPS),
    }


def schema_json() -> dict[str, Any]:
    """The schema and page order, without anyone's values (safe to keep in the repo)."""
    return {"groups": list(GROUPS), "schema": [it.describe() for it in SCHEMA]}


def list_input_devices() -> list[str]:
    """Names of the microphones Windows reports, for the "device" picker. [] if it can't tell."""
    try:
        from .audio import list_input_devices as _list

        devices = _list()
        # Windows lists every mic once per audio system (MME, DirectSound, WASAPI, WDM-KS), and MME
        # cuts names at 31 characters. WASAPI has one entry per real mic with the full name (and is
        # what Jarvis opens first), so show only those when there are any.
        wasapi = [d for d in devices if "wasapi" in d.hostapi.lower()]
        names: list[str] = []
        for d in wasapi or devices:
            if d.name not in names:
                names.append(d.name)
        return names
    except Exception as e:  # no sounddevice, no audio system: the picker just shows nothing
        log.debug("Couldn't list microphones: %s", e)
        return []


# ---------------------------------------------------------------------------
# Writing

def _toml_value(v: Any) -> Any:
    if isinstance(v, str) and "\\" in v and "'" not in v:
        return tomlkit.string(v, literal=True)  # Windows paths read better unescaped
    return v


def _same(old: Any, new: Any) -> bool:
    """Equal and the same kind (True is not 1), so an unchanged value keeps its line as is."""
    return type(old) is type(new) and old == new


def _table(doc: Any, parts: tuple[str, ...], create: bool) -> Any:
    cur = doc
    for p in parts:
        if p not in cur:
            if not create:
                return None
            cur.add(p, tomlkit.table())
        cur = cur[p]
    return cur


def _put(table: Any, name: str, value: Any) -> None:
    """Set table[name], keeping any comment that sits on the same line."""
    if name in table:
        old = table[name]
        if _same(old.unwrap() if hasattr(old, "unwrap") else old, value):
            return
        comment = old.trivia.comment if hasattr(old, "trivia") else ""
        table[name] = _toml_value(value)
        new = table[name]
        if comment and hasattr(new, "trivia") and not new.trivia.comment:
            new.comment(comment.lstrip("# ").rstrip())
            new.trivia.comment_ws = old.trivia.comment_ws
    else:
        table[name] = _toml_value(value)


def _drop(table: Any, name: str) -> None:
    if table is not None and name in table:
        del table[name]


def _write_apps(doc: Any, item: Item, value: dict[str, str]) -> None:
    apps = _table(doc, ("apps",), True)
    existing = {str(k).lower(): k for k in apps}
    k = item.key
    if k == "apps.programs":
        for name in list(existing):
            if name not in value:
                del apps[existing[name]]
        for name, cmd in value.items():
            if name in existing:
                entry = apps[existing[name]]
                if isinstance(entry, dict):  # keep its process and nicknames
                    entry["open"] = _toml_value(cmd)
                else:
                    apps[existing[name]] = _toml_value(cmd)
            else:
                apps[name] = _toml_value(cmd)
        return
    if k == "apps.processes":
        for name in value:
            if name not in existing:
                raise RequestError(f"{item.label}: there is no app called {name!r} yet")
        for name, key in existing.items():
            entry = apps[key]
            want = value.get(name)
            if want is None:
                if isinstance(entry, dict) and "process" in entry:
                    del entry["process"]
                    _collapse(apps, key)
            elif isinstance(entry, dict):
                entry["process"] = want
            else:
                apps[key] = _inline({"open": str(entry), "process": want})
        return
    # nicknames
    for nick, target in value.items():
        if target.lower() not in existing:
            raise RequestError(f"{item.label}: there is no app called {target!r} to give the nickname {nick!r}")
        if nick in existing:
            raise RequestError(f"{item.label}: {nick!r} is already the name of an app")
    by_app: dict[str, list[str]] = {}
    for nick, target in value.items():
        by_app.setdefault(target.lower(), []).append(nick)
    for name, key in existing.items():
        entry = apps[key]
        nicks = by_app.get(name, [])
        if nicks:
            if isinstance(entry, dict):
                entry["also"] = nicks
            else:
                apps[key] = _inline({"open": str(entry), "also": nicks})
        elif isinstance(entry, dict) and "also" in entry:
            del entry["also"]
            _collapse(apps, key)


def _inline(d: dict[str, Any]) -> Any:
    t = tomlkit.inline_table()
    for k, v in d.items():
        t[k] = _toml_value(v)
    return t


def _collapse(apps: Any, key: str) -> None:
    entry = apps[key]
    if isinstance(entry, dict) and set(entry) == {"open"}:
        apps[key] = _toml_value(str(entry["open"]))


def _write_map(doc: Any, path: tuple[str, ...], value: dict[str, str]) -> None:
    t = _table(doc, path, True)
    for k in [k for k in t if k not in value]:
        del t[k]
    for k, v in value.items():
        _put(t, k, v)


def _apply(doc: Any, item: Item, value: Any) -> None:
    k = item.key
    if k.startswith("apps."):
        _write_apps(doc, item, value)
    elif k in ("games.aliases", "spotify.playlists"):
        _write_map(doc, tuple(k.split(".")), value)
    elif item.type == "list":
        t = _table(doc, tuple(k.split(".")[:-1]), True)
        _put(t, k.split(".")[-1], list(value))
    elif item.optional and value == "":
        _drop(_table(doc, tuple(k.split(".")[:-1]), False), k.split(".")[-1])
    else:
        _put(_table(doc, tuple(k.split(".")[:-1]), True), k.split(".")[-1], value)


def _validate_whole(path: Path) -> None:
    """Load the candidate file with Jarvis's own loader, plus checks the loader doesn't make."""
    try:
        cfg = load_config(path)
    except (ValueError, TypeError) as e:
        raise RequestError(f"That doesn't work: {e}") from None
    except Exception as e:  # a TOML syntax error and the like
        raise RequestError(f"That would make config.toml unreadable ({e})") from None
    hk = cfg.hotkeys
    keys = [k for k in (hk.mute_listening, hk.push_to_talk, hk.toggle_tile, hk.stop_talking) if k]
    if len(keys) != len(set(keys)):
        raise RequestError("Two hotkeys can't be the same")
    for name, ch in cfg.voicemeeter.items():
        m = re.fullmatch(r"(Strip|Bus)\[(\d+)\]", ch)
        if m is None or int(m.group(2)) > 7:
            raise RequestError(f"Mixer channel {ch!r} should look like Strip[0] to Strip[7], or Bus[0] to Bus[7]")
        wants_bus = name in ("speakers", "headphones")
        if wants_bus != (m.group(1) == "Bus"):
            raise RequestError(f"The {name.replace('_', ' ')} channel should be a "
                               f"{'Bus (an output)' if wants_bus else 'Strip (an input)'}")
    for target in cfg.ducking.targets:
        if target not in CHANNELS:
            raise RequestError(f"Channels to lower: {target!r} isn't one of {', '.join(CHANNELS)}")


def _check_item(item: Item, value: Any) -> None:
    """Checks for one setting, made only when that setting is saved (a hand-edited odd value
    elsewhere must not block saving something else)."""
    if item.key == "pc.sensors_url" and not re.fullmatch(r"https?://\S+", value):
        raise RequestError("Temperature source should be a web address starting with http://")
    if item.key == "discord.watch_channels":
        for cid in value:
            if not cid.isdigit():
                raise RequestError(f"Extra channels to watch: {cid!r} should be a channel id (only digits)")


_write_lock = threading.Lock()


def set_setting(key: str, value: Any, path: Path | str = DEFAULT_CONFIG_PATH) -> dict[str, Any]:
    """Change one setting. Returns {"ok": True, "restart": bool}; raises RequestError in plain words."""
    item = SCHEMA_BY_KEY.get(key) if isinstance(key, str) else None
    if item is None:
        raise RequestError("That setting can't be changed from the app")
    clean = coerce(item, value)
    _check_item(item, clean)
    path = Path(path)

    if item.key == "startup.logon":
        return _set_startup(clean, item)

    changed = _edit(path, lambda doc: _apply(doc, item, clean))
    return {"ok": True, "restart": item.restart if changed else False}


def apply_live(live: Any, path: Path | str, key: str) -> str | None:
    """Copy one changed setting from config.toml into the running config. Only that setting moves,
    so a pending restart-only change in the same section stays pending. Dataclass sections are
    changed in place (the ducker and speaker hold them); dict sections are swapped for a new dict
    so a reader on another thread never sees one half updated.
    Returns the section name, or None when there is nothing to apply (start at logon)."""
    section, _, rest = key.partition(".")
    if section not in {f.name for f in dataclasses.fields(live)} or not rest:
        return None
    leaf = rest.split(".")[0]
    new = getattr(load_config(path), section)
    old = getattr(live, section)
    if isinstance(old, dict):
        updated = dict(old)
        if leaf in new:
            updated[leaf] = new[leaf]
        else:
            updated.pop(leaf, None)
        setattr(live, section, updated)
    else:
        setattr(old, leaf, getattr(new, leaf))
    return section


def _edit(path: Path, change: Callable[[Any], None]) -> bool:
    """Apply `change(doc)` to config.toml safely. True if the file changed.

    The new text is written beside the file, checked with the real loader, and only then
    swapped in (atomic). The old file is kept as config.toml.bak. Any failure leaves the
    original untouched.
    """
    with _write_lock:
        try:
            original = path.read_bytes()
            doc = tomlkit.parse(original.decode("utf-8"))
        except (OSError, ValueError) as e:
            raise RequestError(f"I can't read config.toml: {e}") from None
        change(doc)
        new = tomlkit.dumps(doc).encode("utf-8")
        if new == original:
            return False
        tmp: str | None = None
        try:
            fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
            with os.fdopen(fd, "wb") as f:
                f.write(new)
            _validate_whole(Path(tmp))
            backup = path.with_name(path.name + ".bak")
            backup.write_bytes(original)
            os.replace(tmp, path)
            tmp = None
        except RequestError:
            raise
        except OSError as e:
            raise RequestError(f"I couldn't save config.toml ({e}). Nothing was changed") from None
        finally:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
    return True


def _set_startup(on: bool, item: Item) -> dict[str, Any]:
    from . import startup

    try:
        code = startup.install() if on else startup.remove()
    except SystemExit as e:  # not Windows
        raise RequestError(str(e.code) if e.code else f"{item.label}: this only works on Windows") from None
    except Exception as e:
        raise RequestError(f"{item.label}: {e}") from None
    if code:
        raise RequestError(f"{item.label}: Windows wouldn't allow that change")
    return {"ok": True, "restart": item.restart}


# ---------------------------------------------------------------------------
# Teaching Jarvis a misheard word

def _installed_game_names(path: Path) -> list[str]:
    try:
        from .tools.steam import Steam

        cfg = load_config(path)
        steam = Steam(cfg.steam.get("path") or None)
        return [g.name for g in steam.games()]
    except Exception as e:  # Steam not installed or not found: only apps can be taught
        log.debug("No Steam games to match against: %s", e)
        return []


def teach_alias(heard: str, meant: str, path: Path | str = DEFAULT_CONFIG_PATH,
                games: list[str] | None = None) -> dict[str, Any]:
    """Remember that `heard` means `meant` (an installed game or an app on the list).

    `games` is the list of installed game names; leave it out to read it from Steam.
    Returns {"ok": True, "kind": "game" | "app", "heard", "meant"}.
    """
    from .fuzzy import best_match, normalize
    from .tools.apps import parse_apps

    path = Path(path)
    for what, text in (("What Jarvis heard", heard), ("What you meant", meant)):
        if not isinstance(text, str) or not text.strip():
            raise RequestError(f"{what} can't be empty")
        if _CONTROL.search(text) or len(text.strip()) > MAX_TEXT:
            raise RequestError(f"{what} should be a short piece of plain text")
    heard, meant = heard.strip(), meant.strip()
    key = heard.lower()
    if normalize(heard) == normalize(meant):
        raise RequestError("Those are the same word, so there is nothing to teach")

    try:
        cfg = load_config(path)
    except (OSError, ValueError, TypeError) as e:
        raise RequestError(f"I can't read config.toml: {e}") from None
    apps = parse_apps(cfg.apps)
    app_words = {n: n for n in apps} | {nick: a.name for a in apps.values() for nick in a.also}
    if key in apps or key in app_words:
        raise RequestError(f"{heard!r} is already the name of an app")

    app_hit = best_match(meant, app_words)
    game_names = games if games is not None else _installed_game_names(path)
    game_hit = best_match(meant, game_names) if game_names else None
    exact_app = app_hit is not None and app_hit[1] >= 0.98
    use_game = game_hit is not None and (not exact_app) and (app_hit is None or game_hit[1] > app_hit[1])

    if use_game and game_hit:
        target = game_hit[0]
        aliases = dict(cfg.games.get("aliases", {}))
        aliases[key] = target
        _edit(path, lambda doc: _write_map(doc, ("games", "aliases"), aliases))
        return {"ok": True, "kind": "game", "heard": key, "meant": target}
    if app_hit:
        app = app_words[app_hit[0]]
        nicks = {nick: a.name for a in apps.values() for nick in a.also}
        nicks[key] = app
        item = SCHEMA_BY_KEY["apps.nicknames"]
        _edit(path, lambda doc: _write_apps(doc, item, nicks))
        return {"ok": True, "kind": "app", "heard": key, "meant": app}
    raise RequestError(f"I don't know a game or app called {meant!r}. Check the spelling, "
                       "or add the app in Settings first")


# ---------------------------------------------------------------------------
# Hand edits

class ConfigWatcher:
    """Calls `callback()` when config.toml changes on disk (checked every `interval` seconds)."""

    def __init__(self, callback: Callable[[], None], path: Path | str = DEFAULT_CONFIG_PATH,
                 interval: float = 2.0):
        self.path = Path(path)
        self.callback = callback
        self.interval = interval
        self._sig = self._signature()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _signature(self) -> tuple[int, int] | None:
        try:
            st = self.path.stat()
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def poll_once(self) -> bool:
        """Check now. True (and the callback runs) if the file changed since last time."""
        sig = self._signature()
        if sig == self._sig:
            return False
        self._sig = sig
        try:
            self.callback()
        except Exception:
            log.exception("Settings change callback failed")
        return True

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="settings-watcher", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            self.poll_once()

    def stop(self) -> None:
        self._stop.set()


# ---------------------------------------------------------------------------
# CLI: jarvis settings list | get <key> | set <key> <value> | teach <heard> <meant>

def cli(action: str, key: str | None, value: str | None, path: Path | str) -> int:
    try:
        if action == "schema":  # the tile's mock and tests use this (tile/ui/src/schema.json)
            print(json.dumps(schema_json(), ensure_ascii=False, indent=1))
            return 0
        if action == "list":
            data = get_settings(path)
            for it in SCHEMA:
                print(f"{it.key:<34} {it.type:<7} {json.dumps(data['values'][it.key], ensure_ascii=False)}")
            return 0
        if not key:
            print("Say which setting. `jarvis settings list` shows them all.")
            return 2
        if action == "teach":
            if not key or value is None:
                print("Usage: jarvis settings teach <what Jarvis heard> <what you meant>")
                return 2
            done = teach_alias(key, value, path)
            print(f"Learned: {done['heard']} means {done['meant']} ({done['kind']}).")
            return 0
        if action == "get":
            if key not in SCHEMA_BY_KEY:
                print("That setting can't be changed from the app.")
                return 1
            print(json.dumps(get_settings(path)["values"][key], ensure_ascii=False))
            return 0
        if value is None:
            print("Say the new value: jarvis settings set <key> <value>")
            return 2
        result = set_setting(key, value, path)
    except RequestError as e:
        print(e)
        return 1
    print("Saved." + (" Applies after Jarvis restarts." if result["restart"] else ""))
    return 0
