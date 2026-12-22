"""Loads config.toml into typed settings."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.toml"
LOG_DIR = PROJECT_ROOT / "logs"
MODELS_DIR = PROJECT_ROOT / "models"


@dataclass
class AudioConfig:
    input_device: str | None = None


@dataclass
class WakeConfig:
    model: str = "hey_jarvis"
    threshold: float = 0.5
    cooldown_s: float = 1.5
    chime: bool = True
    # Also wake on "Jarvis" alone (an extra small detector), with its own threshold.
    bare_jarvis: bool = False
    bare_threshold: float = 0.5
    # After `jarvis wake train`: a wake must also sound like you. Off by default: on real
    # clips it turned down real wakes (see docs/wake-word.md).
    verifier: bool = False
    verifier_threshold: float = 0.5
    # Frames (80 ms) to wait for the score to peak before deciding.
    peak_frames: int = 2
    # After a wake, the speech recognizer listens to the last check_window_s seconds and the
    # wake is dropped (no chime, no mic mute) unless a word sounds like "Jarvis".
    check: bool = True
    check_window_s: float = 1.3
    check_match: float = 0.6

    def __post_init__(self) -> None:
        if not 0.3 <= self.check_window_s <= 3.0:
            raise ValueError("wake.check_window_s should be 0.3 to 3 seconds")
        if not 0 < self.check_match <= 1:
            raise ValueError("wake.check_match must be above 0 and at most 1")
        for name in ("threshold", "bare_threshold"):
            if not 0 < getattr(self, name) < 1:
                raise ValueError(f"wake.{name} must be between 0 and 1")
        if not 0 <= self.verifier_threshold < 1:
            raise ValueError("wake.verifier_threshold must be from 0 (never turns a wake down) to below 1")
        if not 0 <= self.peak_frames <= 5:
            raise ValueError("wake.peak_frames should be 0 to 5")


@dataclass
class RecordConfig:
    vad_threshold: float = 0.5
    start_timeout_s: float = 7.0
    end_silence_s: float = 0.5
    # Until this much speech is heard, wait short_end_silence_s instead (a pause right
    # after "Jarvis", or "play... Helldivers", shouldn't end the command).
    short_speech_s: float = 0.6
    short_end_silence_s: float = 0.75
    max_s: float = 10.0


@dataclass
class SttConfig:
    # "parakeet" (fast, needs `jarvis stt download`) or "whisper".
    engine: str = "parakeet"
    model: str = "small.en"  # the Whisper model
    compute_type: str = "int8"
    cpu_threads: int = 4
    beam_size: int = 1
    vocabulary: list[str] = field(default_factory=list)
    # Add installed Steam game names (most recently played first) to the vocabulary.
    add_game_names: bool = True
    max_game_names: int = 30

    def __post_init__(self):
        if self.engine not in ("parakeet", "whisper"):
            raise ValueError(f"stt.engine must be parakeet or whisper, not {self.engine!r}")


@dataclass
class RepliesConfig:
    mode: str = "smart"
    # A soft tick when a command needs Claude (a few seconds), so you know it heard you.
    thinking_tick: bool = True
    voice: str = "en_GB-alan-medium"  # the Piper voice
    volume: float = 0.8
    speed: float = 1.0
    # Which engine speaks: piper, kokoro (both on this PC), elevenlabs or cartesia (cloud).
    engine: str = "piper"
    # A local engine used when a cloud one can't be reached. "none" means chimes only.
    fallback: str = "piper"
    # Voice per engine, e.g. kokoro = "bm_george". Piper uses `voice` above unless listed here.
    voices: dict[str, str] = field(default_factory=dict)
    elevenlabs_model: str = "eleven_v4_turbo"
    cartesia_model: str = "sonic-3.6"
    # Seconds to wait for a cloud voice before using the local fallback.
    cloud_timeout_s: float = 4.0
    # Start playing a cloud reply as soon as the first audio arrives (ElevenLabs).
    stream: bool = True

    def voice_for(self, engine: str) -> str:
        defaults = {"piper": self.voice, "kokoro": "bm_george", "elevenlabs": "JBFqnCBsd6RMkjVDRZzb", "cartesia": ""}
        return self.voices.get(engine) or defaults.get(engine, "")

    def __post_init__(self) -> None:
        if self.mode not in {"smart", "quiet", "talkative"}:
            raise ValueError(f"replies.mode must be smart, quiet or talkative, not {self.mode!r}")
        engines = ("piper", "kokoro", "elevenlabs", "cartesia")
        if self.engine not in engines:
            raise ValueError(f"replies.engine must be one of {', '.join(engines)}, not {self.engine!r}")
        if self.fallback not in ("piper", "kokoro", "none"):
            raise ValueError("replies.fallback must be piper, kokoro or none (it has to work offline)")
        unknown = set(self.voices) - set(engines)
        if unknown:
            raise ValueError(f"Unknown engine(s) in [replies.voices]: {', '.join(sorted(unknown))}")
        if not 0 < self.speed <= 3:
            raise ValueError("replies.speed should be between 0.5 (slow) and 2 (fast)")


@dataclass
class UserConfig:
    # What Jarvis calls you ("" = it doesn't use a name).
    name: str = ""

    def __post_init__(self) -> None:
        self.name = " ".join(str(self.name).split())[:40]


@dataclass
class HotkeysConfig:
    mute_listening: str = "<ctrl>+<alt>+m"
    push_to_talk: str = "<ctrl>+<alt>+j"
    toggle_tile: str = "<ctrl>+<alt>+t"
    stop_talking: str = "<ctrl>+<alt>+s"  # cut off Jarvis while he is speaking


@dataclass
class TileConfig:
    # Open the desktop tile when Jarvis starts. Its own look and layout are set in the tile.
    enabled: bool = True
    # The tile program. Empty = the one built in tile/src-tauri/target/release.
    exe: str = ""
    # For testing: write every message between Jarvis and the tile to logs/tile.jsonl.
    log: bool = False


@dataclass
class PcConfig:
    # LibreHardwareMonitor's web server (Options > Remote Web Server) for GPU/CPU temperature.
    sensors_url: str = "http://localhost:8085/data.json"


@dataclass
class MusicConfig:
    # Also show and control what plays in a browser (YouTube), through Windows media controls.
    browser: bool = True
    # What the card calls the browser source (Windows doesn't say which site it is).
    browser_label: str = "YouTube"


@dataclass
class BargeInConfig:
    # Interrupt Jarvis while he talks: say "stop", or "Jarvis" and a new command.
    enabled: bool = True
    # Hear the word "stop" (and "shut up", "enough" ...) while he speaks.
    stop_words: bool = True
    # Hear "Jarvis" while he speaks: he stops and takes the new command.
    wake: bool = True
    # How often, while you seem to be talking, to check the last moment for a stop word.
    check_every_s: float = 0.5

    def __post_init__(self) -> None:
        if not 0.2 <= self.check_every_s <= 3.0:
            raise ValueError("bargein.check_every_s should be 0.2 to 3 seconds")


@dataclass
class FollowupConfig:
    # After Jarvis answers a question out loud, listen for a follow-up without the wake word.
    enabled: bool = True
    # How long to wait for you to start talking, and how many follow-ups in a row.
    window_s: float = 6.0
    max_turns: int = 3
    # How long the last few exchanges stay in Claude's context.
    memory_s: float = 60.0

    def __post_init__(self) -> None:
        if not 1.0 <= self.window_s <= 15.0:
            raise ValueError("followup.window_s should be 1 to 15 seconds")
        if not 1 <= self.max_turns <= 10:
            raise ValueError("followup.max_turns should be 1 to 10")


@dataclass
class WebConfig:
    # Jarvis can look things up on the web ("when does that game come out?"). Only the lookup
    # itself goes online; it can't act on the PC, and nothing it reads can give it orders.
    enabled: bool = True
    # The model that does the searching, and how many searches one question may use.
    model: str = "claude-haiku-5-5"
    max_searches: int = 3
    # Searches cost about 1 US cent each on your Claude account. This stops a bad day running up a bill.
    daily_cap: int = 25

    def __post_init__(self) -> None:
        if not 1 <= self.max_searches <= 8:
            raise ValueError("web.max_searches should be 1 to 8")
        if not 0 <= self.daily_cap <= 500:
            raise ValueError("web.daily_cap should be 0 to 500")


@dataclass
class HistoryConfig:
    # Jarvis keeps your questions and his answers on this PC (state/history.json) so he can
    # recall them later ("what was that game I asked about yesterday?").
    enabled: bool = True
    max_entries: int = 200
    keep_days: int = 90

    def __post_init__(self) -> None:
        if not 10 <= self.max_entries <= 1000:
            raise ValueError("history.max_entries should be 10 to 1000")
        if not 1 <= self.keep_days <= 365:
            raise ValueError("history.keep_days should be 1 to 365")


@dataclass
class BriefingConfig:
    # A short spoken briefing plus a page with more on the second screen (v1.6).
    enabled: bool = True
    # The first time you're at the PC each day, Jarvis says "Your briefing's ready" and waits for a yes.
    offer: bool = True
    # Not before this hour (0-23), so a late night doesn't count as the next morning.
    offer_from_hour: int = 5
    # Hold the offer while a Steam game runs or you're in a call (an app below using the mic).
    hold_in_game: bool = True
    hold_in_call: bool = True
    call_apps: list[str] = field(default_factory=lambda: ["discord", "teams", "zoom"])
    # The bigger weekly recap replaces the daily one on this day.
    weekly_day: str = "sunday"
    # Weather: "auto" asks Windows for your location and uses city when it can't.
    location: str = "auto"
    city: str = ""
    # "auto" (Fahrenheit and mph in the US, else Celsius and km/h), "metric" or "imperial".
    units: str = "auto"
    # News feeds (RSS) read for the news section. Gaming by default.
    news_feeds: list[str] = field(default_factory=lambda: [
        "https://www.pcgamer.com/rss/",
        "https://www.rockpapershotgun.com/feed",
        "https://www.eurogamer.net/feed",
    ])
    # Extra topics to look for in the news, besides what you've asked Jarvis about lately.
    topics: list[str] = field(default_factory=list)
    # The page's look: redline (default), cyan, ghost or banner.
    style: str = "redline"
    # Where the page opens: "second" screen (falls back to the main one) or "main".
    screen: str = "second"
    # Past issues and the stats behind the recap are kept this many days, on this PC only.
    keep_days: int = 30

    def __post_init__(self) -> None:
        if not 0 <= self.offer_from_hour <= 23:
            raise ValueError("briefing.offer_from_hour should be 0 to 23")
        days = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "never")
        if self.weekly_day.lower() not in days:
            raise ValueError(f"briefing.weekly_day must be a day of the week or never, not {self.weekly_day!r}")
        if self.location not in ("auto", "city", "off"):
            raise ValueError("briefing.location must be auto, city or off")
        if self.units not in ("auto", "metric", "imperial"):
            raise ValueError("briefing.units must be auto, metric or imperial")
        if self.style not in ("redline", "cyan", "ghost", "banner"):
            raise ValueError("briefing.style must be redline, cyan, ghost or banner")
        if self.screen not in ("second", "main"):
            raise ValueError("briefing.screen must be second or main")
        if not 1 <= self.keep_days <= 365:
            raise ValueError("briefing.keep_days should be 1 to 365")
        bad = [u for u in self.news_feeds if not str(u).startswith("https://")]
        if bad:
            raise ValueError(f"briefing.news_feeds must be https:// addresses, not {bad[0]!r}")


@dataclass
class DiscordConfig:
    mute_mic_while_listening: bool = False
    # The deeper link (v1.7) talks to the Discord app on this PC through its local connection, using
    # a Discord app you register yourself (docs/discord.md). Off until that is set up.
    enabled: bool = False
    # Servers (by name) whose voice channels Jarvis keeps an eye on. At most watch_limit channels are
    # watched, taking turns between servers.
    watch_servers: list[str] = field(default_factory=list)
    # Channel ids to watch as well (Discord: Settings > Advanced > Developer Mode, right-click a channel).
    watch_channels: list[str] = field(default_factory=list)
    # The most voice channels to watch in all. 0 = no limit.
    watch_limit: int = 0
    # Who counts as a friend for the call alert: Discord names or user ids. Discord doesn't let an app
    # like this read your friends list, so say "add everyone in <call> as friends" while they're in it
    # (saved in state/discord-friends.json), or list them here. With nobody listed, everyone counts.
    friends: list[str] = field(default_factory=list)
    # Names you call people instead of their Discord name: Discord user id (or their name) -> nickname.
    # Say "call that person Metal Wolf" and Jarvis saves it by id, so it survives a name change.
    nicknames: dict[str, str] = field(default_factory=dict)
    # Tell me (quietly, on the tile) when this many people are in a watched voice channel I'm not in.
    call_alert: bool = True
    call_alert_friends: int = 1
    call_alert_cooldown_min: int = 30
    # Keep the messages Discord pops up (in memory only) so "read my Discord" and the briefing can use them.
    read_messages: bool = True
    # Turn "wanna game tonight?" style messages into a reminder on the briefing.
    asks_to_reminders: bool = True
    # Where Discord sends you back after you allow Jarvis. Add the same address under OAuth2 > Redirects.
    redirect_uri: str = "http://127.0.0.1"

    def __post_init__(self) -> None:
        if not 0 <= self.watch_limit <= 500:
            raise ValueError("discord.watch_limit should be 0 (no limit) to 500")
        if not 1 <= self.call_alert_friends <= 50:
            raise ValueError("discord.call_alert_friends should be 1 to 50")
        if not 1 <= self.call_alert_cooldown_min <= 1440:
            raise ValueError("discord.call_alert_cooldown_min should be 1 to 1440 minutes")


@dataclass
class DuckingConfig:
    enabled: bool = True
    # Which Voicemeeter channels (names from [voicemeeter]) to lower while you talk to Jarvis.
    targets: list[str] = field(default_factory=lambda: ["pc_audio"])
    # How far to lower them while Jarvis listens, in dB (10 is about half as loud).
    db: float = 12.0
    # How far while Jarvis answers. Smaller, because its voice plays through the same channel.
    reply_db: float = 6.0

    def __post_init__(self) -> None:
        if self.db < 0 or self.reply_db < 0:
            raise ValueError("ducking.db and ducking.reply_db are how many dB to lower by, so 0 or more")


@dataclass
class Config:
    audio: AudioConfig
    wake: WakeConfig
    record: RecordConfig
    stt: SttConfig
    replies: RepliesConfig
    hotkeys: HotkeysConfig
    discord: DiscordConfig
    ducking: DuckingConfig
    # Sections used from phase 3 on, kept as plain dicts until their tools exist.
    voicemeeter: dict[str, str]
    spotify: dict[str, Any]
    apps: dict[str, Any]
    games: dict[str, Any]
    steam: dict[str, Any] = field(default_factory=dict)
    tile: TileConfig = field(default_factory=TileConfig)
    pc: PcConfig = field(default_factory=PcConfig)
    routines: dict[str, Any] = field(default_factory=dict)
    music: MusicConfig = field(default_factory=MusicConfig)
    followup: FollowupConfig = field(default_factory=FollowupConfig)
    bargein: BargeInConfig = field(default_factory=BargeInConfig)
    web: WebConfig = field(default_factory=WebConfig)
    history: HistoryConfig = field(default_factory=HistoryConfig)
    briefing: BriefingConfig = field(default_factory=BriefingConfig)
    user: UserConfig = field(default_factory=UserConfig)


def _build(cls, data: dict[str, Any] | None):
    data = data or {}
    known = {f.name for f in fields(cls)}
    unknown = set(data) - known
    if unknown:
        raise ValueError(f"Unknown setting(s) in [{cls.__name__}]: {', '.join(sorted(unknown))}")
    return cls(**data)


_SECTIONS = {"audio", "wake", "record", "stt", "replies", "hotkeys", "discord", "ducking", "voicemeeter", "spotify", "apps", "games", "steam", "tile", "pc", "routines", "music", "followup", "bargein", "web", "history", "briefing", "user"}


def load_config(path: Path | str = DEFAULT_CONFIG_PATH) -> Config:
    path = Path(path)
    with path.open("rb") as f:
        raw = tomllib.load(f)
    unknown = set(raw) - _SECTIONS
    if unknown:
        raise ValueError(f"Unknown section(s) in config.toml: {', '.join(sorted(unknown))}")
    # Catch mistakes in the tool sections at start-up, not on the first voice command.
    from .tools.apps import parse_apps
    from .tools.voicemeeter import check_channels

    check_channels(dict(raw.get("voicemeeter", {})))
    parse_apps(raw.get("apps", {}))
    from .routines import parse_routines

    parse_routines(raw.get("routines", {}))
    return Config(
        audio=_build(AudioConfig, raw.get("audio")),
        wake=_build(WakeConfig, raw.get("wake")),
        record=_build(RecordConfig, raw.get("record")),
        stt=_build(SttConfig, raw.get("stt")),
        replies=_build(RepliesConfig, raw.get("replies")),
        hotkeys=_build(HotkeysConfig, raw.get("hotkeys")),
        discord=_build(DiscordConfig, raw.get("discord")),
        ducking=_build(DuckingConfig, raw.get("ducking")),
        voicemeeter=raw.get("voicemeeter", {}),
        spotify=raw.get("spotify", {}),
        apps=raw.get("apps", {}),
        games=raw.get("games", {}),
        steam=raw.get("steam", {}),
        tile=_build(TileConfig, raw.get("tile")),
        pc=_build(PcConfig, raw.get("pc")),
        routines=raw.get("routines", {}),
        music=_build(MusicConfig, raw.get("music")),
        followup=_build(FollowupConfig, raw.get("followup")),
        bargein=_build(BargeInConfig, raw.get("bargein")),
        web=_build(WebConfig, raw.get("web")),
        history=_build(HistoryConfig, raw.get("history")),
        briefing=_build(BriefingConfig, raw.get("briefing")),
        user=_build(UserConfig, raw.get("user")),
    )
