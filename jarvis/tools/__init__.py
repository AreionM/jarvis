"""Actions Jarvis can take: Steam, Spotify, Voicemeeter, media keys, apps.

Every tool runs on its own from the command line (`uv run jarvis tool ...`)
and only accepts targets listed in config.toml. `Toolbox` is the one place
the router and Claude go through to use them.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from ..config import Config
from .base import Result, ToolError

log = logging.getLogger(__name__)

__all__ = ["Result", "ToolError", "Toolbox"]


# Desktop tile: show/hide, one size step, or a named form (the layouts in tile/PROTOCOL.md).
TILE_ACTIONS = ("show", "hide", "larger", "smaller", "full", "compact", "banner_top", "banner_bottom", "side_left", "side_right", "pill", "mini_pill")


def _plain(text: str, limit: int = 60) -> str:
    return " ".join(text.replace('"', "'").split())[:limit]


def _schema(props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


class Toolbox:
    """Builds each tool on first use, so a missing Spotify login or a closed
    Voicemeeter only matters when you actually ask for them."""

    def __init__(self, cfg: Config, **overrides: Any):
        self.cfg = cfg
        self._made: dict[str, Any] = dict(overrides)
        self._lock = threading.RLock()  # the Claude warm-up thread may build tools too
        from .assistant import AssistantState

        self._made.setdefault("assistant", AssistantState(mode=cfg.replies.mode))
        from ..tts import VoiceState

        self._made.setdefault("voice_state", VoiceState(cfg.replies))

    # -- tool objects -----------------------------------------------------

    def _get(self, key: str, make: Callable[[], Any]) -> Any:
        with self._lock:
            if key not in self._made:
                self._made[key] = make()
            return self._made[key]

    def forget(self, *keys: str) -> None:
        """Drop built tools so the next use builds them from the current config."""
        with self._lock:
            for key in keys:
                self._made.pop(key, None)

    def set_tile(self, control: Callable[[str], None] | None) -> None:
        """The running tile link's handler for the `tile` tool (None when the tile is off)."""
        with self._lock:
            if control is None:
                self._made.pop("tile", None)
            else:
                self._made["tile"] = control

    @property
    def steam(self):
        from .steam import Steam

        return self._get("steam", lambda: Steam(self.cfg.steam.get("path") or None, self.cfg.games.get("aliases", {})))

    @property
    def spotify(self):
        from .spotify import Spotify

        return self._get(
            "spotify",
            lambda: Spotify(
                self.cfg.spotify.get("redirect_uri", "http://127.0.0.1:8888/callback"),
                self.cfg.spotify.get("playlists", {}),
            ),
        )

    @property
    def voicemeeter(self):
        from .voicemeeter import Voicemeeter

        return self._get("voicemeeter", lambda: Voicemeeter(self.cfg.voicemeeter))

    @property
    def media(self):
        from .media import Media

        def is_playing():
            return self.spotify.is_playing()

        return self._get("media", lambda: Media(is_playing=is_playing))

    @property
    def apps(self):
        from .apps import Apps

        return self._get("apps", lambda: Apps(self.cfg.apps))

    @property
    def assistant(self):
        return self._made["assistant"]

    @property
    def voice_state(self):
        return self._made["voice_state"]

    @property
    def voice(self):
        from .voice import VoiceTool

        return self._get("voice", lambda: VoiceTool(self.voice_state))

    @property
    def pc(self):
        from .pc import Pc

        return self._get(
            "pc", lambda: Pc(running_game=self.steam.running, sensors_url=self.cfg.pc.sensors_url)
        )

    @property
    def browser(self):
        from .browsermedia import BrowserMedia

        return self._get("browser", lambda: BrowserMedia(self.cfg.music.browser_label) if self.cfg.music.browser else None)

    @property
    def music(self):
        """Which source (Spotify or the browser) the card shows and the media commands act on."""
        from ..musicsource import MusicSources

        def spotify_player():
            return self.spotify.player() if self.spotify.is_connected() else None

        return self._get("music", lambda: MusicSources(spotify_player, self.browser))

    @property
    def memory(self):
        from ..memory import Memory

        return self._get("memory", lambda: Memory())

    @property
    def web(self):
        from ..websearch import WebSearch

        return self._get("web", lambda: WebSearch(self.cfg.web))

    @property
    def history(self):
        from ..history import History

        return self._get("history", lambda: History(self.cfg.history))

    @property
    def habits(self):
        from ..habits import Habits

        return self._get("habits", lambda: Habits())

    @property
    def sleep_timer(self):
        from .sleeptimer import SleepTimer

        return self._get("sleep_timer", lambda: SleepTimer(lambda: self.media("pause")))

    @property
    def reminders(self):
        from ..reminders import Reminders

        return self._get("reminders", lambda: Reminders())

    @property
    def weather(self):
        from ..briefing.weather import WeatherNow

        return self._get("weather", lambda: WeatherNow(self.cfg.briefing))

    @property
    def briefing(self):
        """The running briefing service (the voice loop sets one up), else a file-only one."""
        from ..briefing.service import BriefingService

        return self._get("briefing", lambda: BriefingService(self.cfg, self, serve=False))

    def set_briefing(self, service: Any) -> None:
        with self._lock:
            self._made["briefing"] = service

    @property
    def discord_link(self):
        """The running Discord link (the voice loop starts it when [discord] enabled), else None."""
        with self._lock:
            return self._made.get("discord_link")

    def set_discord(self, link: Any) -> None:
        with self._lock:
            if link is None:
                self._made.pop("discord_link", None)
            else:
                self._made["discord_link"] = link

    @property
    def ideas(self):
        from .ideas import Ideas

        return self._get("ideas", lambda: Ideas())

    # -- dispatch -----------------------------------------------------------

    def run(self, name: str, args: dict[str, Any] | None = None) -> Result:
        args = dict(args or {})
        handler = getattr(self, f"_do_{name}", None)
        if handler is None or name not in {d["name"] for d in self.definitions()}:
            return Result.failed(f"I don't have a tool called {name}.")
        try:
            return handler(**args)
        except ToolError as e:
            return Result.failed(str(e))
        except TypeError as e:
            log.warning("Bad arguments for %s: %s (%s)", name, args, e)
            return Result.failed("That didn't make sense to me.")
        except Exception:
            log.exception("Tool %s failed", name)
            return Result.failed("Something went wrong.")

    def _do_launch_game(self, name: str) -> Result:
        return self.steam.launch(name)

    def browser_shown(self) -> bool:
        """Is the browser the music source commands act on right now? (Quick: no Spotify call when
        no browser tab has media controls, and a recent decision is reused.)"""
        return self.browser is not None and self.music.shown_fast() == "browser"

    def _do_media(self, action: str) -> Result:
        if self.browser_shown():
            self.browser.control(action)
            return Result.done("OK.")
        return self.media(action)

    def _do_play_playlist(self, name: str, shuffle: bool = True) -> Result:
        return self.spotify.play_playlist(name, shuffle)

    def _do_now_playing(self) -> Result:
        if self.browser_shown():
            card = self.music.update()
            if card and card["source"] == "browser":
                said = f"{card['title']} by {card['artist']}" if card.get("artist") else card["title"]
                return Result.done(f"{said} on {card['source_label']}", news=True)
        return self.spotify.now_playing()

    def _do_remember(self, action: str, text: str = "") -> Result:
        if action == "remember":
            return self.memory.remember(text)
        if action == "forget":
            return self.memory.forget(text)
        if action == "list":
            return self.memory.describe()
        raise ToolError(f"Unknown memory action {action!r}.")

    def _do_look_up(self, question: str) -> Result:
        return self.web.ask(question)

    def _do_check(self, subject: str, query: str) -> Result:
        """Look without acting: nothing is played, launched or changed."""
        if subject == "spotify":
            hit = self.spotify.search(query)
            # Anyone can name a playlist or song: keep it short and plain before Claude reads it.
            hit = {**hit, "name": _plain(hit["name"]), "by": _plain(hit["by"])}
            what = {"track": "song", "artist": "artist", "album": "album", "playlist": "playlist"}.get(hit["type"], "")
            by = f" by {hit['by']}" if hit["by"] and hit["type"] in ("track", "album") else ""
            return Result.done(f"Spotify's closest match for {query} is the {what} {hit['name']}{by}.", news=True)
        if subject == "steam_game":
            game = self.steam.find(query)
            return Result.done(f"Yes, {game.name} is installed.", news=True)
        if subject == "app":
            app = self.apps.find(query)
            return Result.done(f"Yes, {app.name} is in my list of apps.", news=True)
        raise ToolError(f"I can't check {subject!r}.")

    def _do_recall(self, topic: str = "", days: float = 7) -> Result:
        return self.history.recall(topic, days)

    def _do_clear_history(self, confirmed: bool = False) -> Result:
        return self.history.forget(confirmed)

    def _do_habit(self, action: str) -> Result:
        if action == "play_usual":
            return self.spotify.play_playlist(self.habits.usual_playlist(), True)
        if action == "launch_last":
            return self.steam.launch(self.habits.last_game())
        raise ToolError(f"Unknown habit {action!r}.")

    def _do_music_source(self, source: str) -> Result:
        pick = {"youtube": "browser", "browser": "browser", "spotify": "spotify", "auto": "auto"}.get(source.lower())
        if pick is None:
            raise ToolError("Pick auto, Spotify or YouTube.")
        self.music.set_pick(pick)
        return Result.done("Showing the most recent music." if pick == "auto" else f"Showing {source.title()}.")

    def _do_play_music(self, query: str, kind: str = "any", shuffle: bool = False, queue: bool = False) -> Result:
        return self.spotify.play_music(query, kind, shuffle, queue)

    def _do_play_my_music(self, source: str, shuffle: bool = True) -> Result:
        return self.spotify.play_my_music(source, shuffle)

    def _do_my_listening(self, kind: str, period: str = "month") -> Result:
        return self.spotify.listening(kind, period)

    def music_on_spotify(self) -> bool:
        """Music volume means Spotify's own slider ([spotify] music_volume = "spotify", the
        default) rather than the Voicemeeter strip named music."""
        return str(self.cfg.spotify.get("music_volume", "spotify")).lower() == "spotify"

    def _do_set_volume(self, target: str, mode: str, db: float) -> Result:
        if target == "music" and self.music_on_spotify():  # the fast path's "turn the music down"
            if mode == "change" and (r := self._browser_volume(mode, round(db * 10 / 3) or (5 if db > 0 else -5))):
                return r
            if mode == "change":
                # The same words as for decibels: a small step (3 dB) is 10 points, "a lot" 33.
                return self.spotify.change_volume(round(db * 10 / 3) or (5 if db > 0 else -5))
            if mode == "level":  # 0 dB is full, each -10 dB about a third quieter
                return self.spotify.set_volume(round(max(0.0, min(100.0, 100 * 10 ** (db / 30)))))
            raise ToolError("Volume mode must be change or level.")
        if mode == "change":
            return self.voicemeeter.set_volume(target, change_db=db)
        if mode == "level":
            return self.voicemeeter.set_volume(target, level_db=db)
        raise ToolError("Volume mode must be change or level.")

    def _browser_volume(self, mode: str, amount: float) -> Result | None:
        """Volume for the browser when it is the shown source (its own session in the Windows mixer)."""
        if not self.browser_shown():
            return None
        now = self.browser.volume(fresh=True)  # a relative step needs today's level, not a cached one
        if now is None:  # the tab is silent, so it has no mixer entry yet: leave the volume to Spotify
            return None
        percent = self.browser.set_volume(now + round(amount) if mode == "change" else round(amount))
        return Result.done(f"Browser volume {percent}%")

    def _do_music_volume(self, mode: str, amount: float) -> Result:
        if mode in ("change", "level") and (r := self._browser_volume(mode, amount)):
            return r
        if mode == "change":
            return self.spotify.change_volume(round(amount))
        if mode == "level":
            return self.spotify.set_volume(round(amount))
        raise ToolError("Volume mode must be change or level.")

    def _do_mute(self, target: str, on: bool) -> Result:
        if target == "music" and self.music_on_spotify():
            # The music isn't on its own mixer channel, so "mute the music" pauses Spotify.
            return self.media("pause" if on else "play")
        return self.voicemeeter.mute(target, on)

    def _do_output(self, where: str) -> Result:
        return self.voicemeeter.output(where)

    def _do_open_app(self, name: str) -> Result:
        return self.apps.open(name)

    def _do_close_app(self, name: str, confirmed: bool = False) -> Result:
        return self.apps.close(name, confirmed)

    def _do_assistant(self, action: str) -> Result:
        return self.assistant(action)

    def _do_voice(self, action: str, name: str = "") -> Result:
        return self.voice(action, name)

    def _do_like_song(self, playlist: str = "") -> Result:
        if playlist.strip():
            return self.spotify.add_current_to_playlist(playlist)
        return self.spotify.like_current()

    def _do_sleep_timer(self, action: str, minutes: float = 0) -> Result:
        return self.sleep_timer(action, minutes)

    def _do_steam_info(self, action: str, name: str = "") -> Result:
        if action == "downloads":
            return self.steam.downloads()
        if action == "playtime":
            return self.steam.playtime(name)
        raise ToolError(f"Unknown Steam question {action!r}.")

    def _do_pc(self, action: str, confirmed: bool = False) -> Result:
        return self.pc(action, confirmed)

    def _do_reminder(self, action: str, text: str = "", when: str = "") -> Result:
        return self.reminders(action, text, when)

    def _do_briefing(self, action: str, game: str = "") -> Result:
        return self.briefing(action, game)

    def _do_weather(self, when: str = "now", focus: str = "general") -> Result:
        return self.weather(when, focus)

    def _do_discord(self, action: str, name: str = "", amount: float | None = None, nickname: str = "") -> Result:
        link = self.discord_link
        if link is None:
            raise ToolError("The Discord link isn't running.")
        say, news = link.command(action, name, amount, nickname)
        return Result.done(say, news=news)

    def _do_feature_idea(self, idea: str) -> Result:
        return self.ideas.add(idea)

    def _do_tile(self, action: str) -> Result:
        if action not in TILE_ACTIONS:
            raise ToolError(f"Unknown tile action {action!r}.")
        control = self._made.get("tile")  # set by the running tile link (jarvis/tile.py)
        if control is None:
            raise ToolError("The tile isn't running.")
        control(action)
        return Result.done("OK.")

    # -- definitions for Claude --------------------------------------------

    def definitions(self) -> list[dict[str, Any]]:
        """Tool definitions in the Claude API format. Kept stable (same order,
        same text) so prompt caching works; only config changes alter them."""
        from .assistant import ACTIONS as ASSISTANT_ACTIONS
        from .media import ACTIONS as MEDIA_ACTIONS
        from .voice import ACTIONS as VOICE_ACTIONS
        from .voicemeeter import OUTPUTS

        vm_targets = [t for t in ("mic", "pc_audio", "music", "speakers", "headphones") if t in self.cfg.voicemeeter]
        # With music on Spotify's own volume, Claude uses music_volume for it instead.
        targets = [t for t in vm_targets if not (t == "music" and self.music_on_spotify())]
        tools: list[dict[str, Any]] = [
            {
                "name": "launch_game",
                "description": "Start an installed Steam game. Pass the game's name as best you can tell; "
                "spelling mistakes from speech recognition are fine, it is fuzzy-matched.",
                "input_schema": _schema({"name": {"type": "string", "description": "Game name or nickname"}}),
            },
            {
                "name": "media",
                "description": "Media keys for whatever is playing (usually Spotify): play, pause, next or previous track.",
                "input_schema": _schema({"action": {"type": "string", "enum": list(MEDIA_ACTIONS)}}),
            },
            {
                "name": "play_playlist",
                "description": "Play one of the user's own or followed Spotify playlists by name. Starts Spotify "
                "if needed. For any other music use play_music.",
                "input_schema": _schema(
                    {
                        "name": {"type": "string"},
                        "shuffle": {"type": "boolean", "description": "true unless the user asks for in-order"},
                    }
                ),
            },
            {
                "name": "now_playing",
                "description": "Find out which song and artist are playing on Spotify.",
                "input_schema": _schema({}),
            },
            {
                "name": "play_music",
                "description": "Search all of Spotify and play a song, artist, album or public playlist "
                "('play Dead Presidents', 'put on some J. Cole', 'play the album 2014 Forest Hills Drive'). "
                "Put the artist in the query when the user names one ('Dead Presidents J. Cole'). kind=any "
                "if unclear. queue=true for 'add ... to the queue' (songs only). shuffle applies to artists, "
                "albums and playlists.",
                "input_schema": _schema(
                    {
                        "query": {"type": "string"},
                        "kind": {"type": "string", "enum": ["any", "track", "artist", "album", "playlist"]},
                        "shuffle": {"type": "boolean"},
                        "queue": {"type": "boolean"},
                    }
                ),
            },
            {
                "name": "play_my_music",
                "description": "Play from the user's own listening: liked = their Liked Songs ('play my likes', "
                "'my saved songs'); top = their most played songs this month ('play my favourites', 'something "
                "I like'); recent = what they've been playing lately.",
                "input_schema": _schema(
                    {
                        "source": {"type": "string", "enum": ["liked", "top", "recent"]},
                        "shuffle": {"type": "boolean", "description": "true unless the user asks for in-order"},
                    }
                ),
            },
            {
                "name": "my_listening",
                "description": "Answer questions about the user's listening: recent = last few songs played "
                "('what was that song earlier'); top_artists / top_tracks = their most played. period: "
                "month (lately), half_year, all_time.",
                "input_schema": _schema(
                    {
                        "kind": {"type": "string", "enum": ["recent", "top_artists", "top_tracks"]},
                        "period": {"type": "string", "enum": ["month", "half_year", "all_time"]},
                    }
                ),
            },
        ]
        if self.music_on_spotify():
            tools.append(
                {
                    "name": "music_volume",
                    "description": "Spotify's own volume, in percent. mode=change adds amount points (a small "
                    "step is 10, 'a lot' is 30; negative is quieter). mode=level sets it (0-100). Use this "
                    "for any music or Spotify volume.",
                    "input_schema": _schema(
                        {"mode": {"type": "string", "enum": ["change", "level"]}, "amount": {"type": "number"}}
                    ),
                }
            )
        if vm_targets:
            tools += [
                {
                    "name": "set_volume",
                    "description": "Change a Voicemeeter volume in decibels. mode=change adds db to the current "
                    "level (a small step is 3, 'a lot' is 10; negative is quieter). mode=level sets it exactly "
                    "(0 is normal, -60 is silent, max +12). pc_audio is all PC sound (games, Discord, browser); "
                    "music is Spotify only; speakers and headphones are the outputs; mic is the microphone "
                    "level friends hear on Discord.",
                    "input_schema": _schema(
                        {
                            "target": {"type": "string", "enum": targets},
                            "mode": {"type": "string", "enum": ["change", "level"]},
                            "db": {"type": "number"},
                        }
                    ),
                },
                {
                    "name": "mute",
                    "description": "Mute or unmute a Voicemeeter channel. mute(mic) stops friends on Discord "
                    "hearing the user; Jarvis still hears them.",
                    "input_schema": _schema(
                        {"target": {"type": "string", "enum": vm_targets}, "on": {"type": "boolean"}}
                    ),
                },
            ]
            if "speakers" in targets and "headphones" in targets:
                tools.append(
                    {
                        "name": "output",
                        "description": "Choose where sound plays: speakers, headphones or both.",
                        "input_schema": _schema({"where": {"type": "string", "enum": list(OUTPUTS)}}),
                    }
                )
        from .apps import parse_apps

        parsed = parse_apps(self.cfg.apps)
        app_names = sorted(parsed)
        if app_names:
            nicknames = "; ".join(f"{', '.join(a.also)} = {a.name}" for a in parsed.values() if a.also)
            hint = f" Other names the user may say: {nicknames}." if nicknames else ""
            tools += [
                {
                    "name": "open_app",
                    "description": "Open an app. Only these apps are allowed." + hint,
                    "input_schema": _schema({"name": {"type": "string", "enum": app_names}}),
                },
                {
                    "name": "close_app",
                    "description": "Close an app. Jarvis asks the user to confirm first." + hint,
                    "input_schema": _schema({"name": {"type": "string", "enum": app_names}}),
                },
            ]
        tools.append(
            {
                "name": "assistant",
                "description": "Control Jarvis itself: sleep (ignore commands until woken), wake, quiet "
                "(chimes only), smart (normal: speak only when there's news), talkative (speak every reply, "
                "e.g. 'talk to me').",
                "input_schema": _schema({"action": {"type": "string", "enum": list(ASSISTANT_ACTIONS)}}),
            }
        )
        tools.append(
            {
                "name": "voice",
                "description": "Change or ask about Jarvis's own speaking voice. set: switch to a voice or engine by "
                "name (kokoro, piper, elevenlabs, cartesia, or a voice name like george, daniel, lewis, alan). "
                "next: try the next voice. which: say which voice is in use.",
                "input_schema": _schema(
                    {"action": {"type": "string", "enum": list(VOICE_ACTIONS)}, "name": {"type": "string"}}
                ),
            }
        )
        from .pc import ACTIONS as PC_ACTIONS

        tools += [
            {
                "name": "like_song",
                "description": "Save the song that's playing: with an empty playlist it goes to Liked Songs "
                "('like this song'); with a playlist name it is added to that playlist of the user's.",
                "input_schema": _schema({"playlist": {"type": "string"}}),
            },
            {
                "name": "sleep_timer",
                "description": "Stop the music after a while ('stop the music in 30 minutes'): set with minutes, "
                "cancel, or status to say how long is left.",
                "input_schema": _schema(
                    {"action": {"type": "string", "enum": ["set", "cancel", "status"]}, "minutes": {"type": "number"}}
                ),
            },
        ]
        tools += [
            {
                "name": "remember",
                "description": "Jarvis's memory. remember: keep a short fact the user asked to be remembered "
                "('remember that my wifi is Hive', text = 'the wifi is Hive'); forget: drop one ('forget my wifi'); "
                "list: say what is remembered. Only when the user says remember, forget or asks what you remember.",
                "input_schema": _schema(
                    {"action": {"type": "string", "enum": ["remember", "forget", "list"]}, "text": {"type": "string"}}
                ),
            },
            {
                "name": "habit",
                "description": "From the user's own history: play_usual starts the playlist they usually play at this "
                "time of day ('play my usual'); launch_last starts the game they launched last "
                "('launch what I played last').",
                "input_schema": _schema({"action": {"type": "string", "enum": ["play_usual", "launch_last"]}}),
            },
        ]
        tools.append(
            {
                "name": "check",
                "description": "Look without acting, to answer a question or to decide what to do next: spotify = "
                "whether Spotify has a song, artist, album or playlist and which one is the closest match "
                "('is this on Spotify?'); steam_game = whether a game is installed; app = whether an app is in "
                "your list. Nothing is played or opened. You get the result back before you say or do anything more.",
                "input_schema": _schema(
                    {"subject": {"type": "string", "enum": ["spotify", "steam_game", "app"]},
                     "query": {"type": "string", "description": "the song, artist, game or app to look for"}}
                ),
            }
        )
        if self.cfg.history.enabled:
            tools.append(
                {
                    "name": "recall",
                    "description": "Look through what the user asked Jarvis before, to answer 'what was that game "
                    "I asked about yesterday?' or 'what did I ask you last week?'. topic: a few words to match "
                    "(empty for anything); days: how far back to look. You get the notes back to answer from.",
                    "input_schema": _schema({"topic": {"type": "string"}, "days": {"type": "number"}}),
                }
            )
            tools.append(
                {
                    "name": "clear_history",
                    "description": "Wipe the notes Jarvis keeps of the user's past questions ('forget what I've "
                    "asked you'). The user is asked to confirm. Not for 'forget' a single remembered fact: "
                    "that is the remember tool.",
                    "input_schema": _schema({}),
                }
            )
        if self.cfg.web.enabled:
            tools.append(
                {
                    "name": "look_up",
                    "description": "Search the web and say the answer: for questions that need current or specific "
                    "facts you can't be sure of (release dates, news, scores, 'who sings this', what something is, "
                    "prices, game patch notes). Pass the question in full words. Not for the time, a sum, or "
                    "anything you already know well, which you answer yourself without a tool.",
                    "input_schema": _schema({"question": {"type": "string"}}),
                }
            )
        tools.append(
            {
                "name": "music_source",
                "description": "Choose which player the music card and the play/pause/skip/volume commands act on: "
                "spotify, youtube (what plays in the browser), or auto (whatever started most recently).",
                "input_schema": _schema({"source": {"type": "string", "enum": ["auto", "spotify", "youtube"]}}),
            }
        )
        tools.append(
            {
                "name": "steam_info",
                "description": "Steam questions: downloads = what is downloading or updating and how far along; "
                "playtime = hours played in a game ('how long have I played Helldivers'), or the most played "
                "games when name is empty.",
                "input_schema": _schema(
                    {"action": {"type": "string", "enum": ["downloads", "playtime"]}, "name": {"type": "string"}}
                ),
            }
        )

        tools.append(
            {
                "name": "pc",
                "description": "The PC itself: lock, sleep, shutdown, restart (the user is asked to confirm "
                "those two), switch_window (alt-tab to the previous window), quit_game (close the running "
                "Steam game, confirmed first), gpu_temp and cpu_temp (say the temperature).",
                "input_schema": _schema({"action": {"type": "string", "enum": list(PC_ACTIONS)}}),
            }
        )
        tools.append(
            {
                "name": "reminder",
                "description": "Reminders. add: remember to tell the user something ('remind me to call the bank at "
                "ten', 'remind me tomorrow to return the mic stand'); text is what to remind, without 'remind me "
                "to'; when is the local time as YYYY-MM-DDTHH:MM, a day as YYYY-MM-DD, or empty if no time was "
                "given (work it out from the current date and time; 'tonight' with no hour is 20:00, 'in the "
                "morning' 09:00). list: say what's open. done: tick one off by its words ('I called the bank').",
                "input_schema": _schema(
                    {
                        "action": {"type": "string", "enum": ["add", "list", "done"]},
                        "text": {"type": "string"},
                        "when": {"type": "string"},
                    }
                ),
            }
        )
        if self.cfg.briefing.enabled:
            tools.append(
                {
                    "name": "briefing",
                    "description": "The daily briefing, only when the whole briefing is asked for. read: say it "
                    "('brief me', 'what's my briefing'); open: show the page ('show my briefing'); both: say it and "
                    "show it; weekly: the weekly recap; refresh: build it again from fresh data and update the page ('regenerate my briefing'); it is not read out. One part only "
                    "gets a short answer: game_news ('any news on Helldivers?', 'any game updates?'; game = the "
                    "game's name if one was named), sales ('anything on sale?', wishlist sales), headlines ('what's "
                    "in the news?'). Weather questions use the weather tool, reminders the reminder tool.",
                    "input_schema": _schema(
                        {"action": {"type": "string", "enum": ["read", "open", "both", "weekly", "refresh",
                                                               "game_news", "sales", "headlines"]},
                         "game": {"type": "string", "description": "game name for game_news, else empty"}}
                    ),
                }
            )
            if self.cfg.briefing.location != "off":
                tools.append(
                    {
                        "name": "weather",
                        "description": "Answer a weather question in a sentence, for this PC's location. when: now "
                        "(default, 'what's the weather', 'is it cold out'), today, tonight, tomorrow, week. focus: "
                        "rain ('will it rain tonight?', 'do I need an umbrella'), temperature, wind, else general.",
                        "input_schema": _schema(
                            {"when": {"type": "string", "enum": ["now", "today", "tonight", "tomorrow", "week"]},
                             "focus": {"type": "string", "enum": ["general", "rain", "temperature", "wind"]}}
                        ),
                    }
                )
        if self.cfg.discord.enabled:
            tools.append(
                {
                    "name": "discord",
                    "description": "The Discord app on this PC. mute / unmute / deafen / undeafen: the user's own "
                    "microphone and headset in Discord (not the Voicemeeter mic); leave: leave the voice call; "
                    "join: join a watched voice channel by name; friends_in_call: 'are my friends in a call?' (only friends are named, "
                    "the others counted; answer in your own words only if asked more); who: EVERYONE in calls (name empty = my call "
                    "or all, 'anyone' = all calls, or a server or channel name such as Afterlife); with: who a named person "
                    "is in a call with (a follow-up such as 'who is she with?'); "
                    "messages: read out the latest Discord messages; friend_volume: set one person's volume in "
                    "percent (0 to 200, 100 is normal) by name. friend_add: add a person seen in a call, "
                    "or everyone in a named call, to the Discord friends list the call alert counts (name = person or "
                    "call); friend_remove: take one off; friends: say who is on the list. watch_server / unwatch_server: "
                    "start or stop monitoring a Discord server's voice channels for the call alert (name = the server, "
                    "as heard; it is matched loosely); servers: say which servers are monitored; watch_limit: the most voice channels to "
                    "watch, amount = a number, 0 for no limit. nickname_set: 'call that person Metal Wolf' (name = who: leave it empty "
                    "or say 'that person' for the person just mentioned, otherwise their name; nickname = what to call them; it is saved "
                    "by Discord id and used from then on); nickname_clear: stop using a nickname; nicknames: say who has one.",
                    "input_schema": _schema(
                        {
                            "action": {"type": "string", "enum": ["mute", "unmute", "deafen", "undeafen", "leave",
                                                                  "join", "who", "messages", "friend_volume",
                                                                  "friend_add", "friend_remove", "friends",
                                                                  "watch_server", "unwatch_server", "servers", "watch_limit", "friends_in_call", "with",
                                                                  "nickname_set", "nickname_clear", "nicknames"]},
                            "name": {"type": "string", "description": "channel name (join) or person (friend_volume)"},
                            "amount": {"type": "number", "description": "percent, for friend_volume"},
                            "nickname": {"type": "string", "description": "what to call the person, for nickname_set"},
                        }
                    ),
                }
            )
        tools.append(
            {
                "name": "feature_idea",
                "description": "Save an idea for a new Jarvis feature to the user's to-do list ('feature idea: "
                "show the weather on the tile', 'add a feature: ...'). Pass the idea in the user's own words, "
                "without the 'feature idea' lead-in.",
                "input_schema": _schema({"idea": {"type": "string"}}),
            }
        )
        if self.cfg.tile.enabled:
            tools.append(
                {
                    "name": "tile",
                    "description": "Jarvis's desktop tile (also called the widget): show or hide it, make it one "
                    "size larger or smaller, or switch it to a form: full, compact, banner_top, banner_bottom, side_left, side_right (docked down the edge of the screen), "
                    "pill, mini_pill.",
                    "input_schema": _schema({"action": {"type": "string", "enum": list(TILE_ACTIONS)}}),
                }
            )
        return tools
