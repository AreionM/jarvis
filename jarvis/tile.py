"""Connects the voice loop to the desktop tile (tile/, see tile/PROTOCOL.md).

Starts the link (jarvis/tilebus.py), answers the tile's requests, sends it
what happens, polls Spotify / Steam / CPU only while the tile wants them, and
starts the tile program with the port and token on its stdin. The stdin pipe
stays open: the tile quits when Jarvis does.
"""

from __future__ import annotations

import base64
import json
import logging
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from . import commandlog, tilesettings
from .config import DEFAULT_CONFIG_PATH, LOG_DIR, PROJECT_ROOT, Config
from .tilebus import RequestError, TileBus, history_page
from .tools.base import ToolError

log = logging.getLogger(__name__)

TILE_EXE = PROJECT_ROOT / "tile" / "src-tauri" / "target" / "release" / "jarvis-tile.exe"
# Where the installer puts the ready-built tile (docs/packaging.md).
BUNDLED_TILE_EXE = PROJECT_ROOT / "tile" / "jarvis-tile.exe"

MEDIA_ACTIONS = {"play", "pause", "next", "previous"}
NOW_PLAYING_S = (5.0, 15.0)  # poll while playing, while paused
READOUT_S = 2.0
STEAM_S = 10.0
ART_MAX_BYTES = 200_000
# Tools built from a config section, rebuilt when a setting in it changes live.
REBUILD = {"apps": ("apps",), "games": ("steam",), "steam": ("steam",), "spotify": ("spotify",), "pc": ("pc",)}


def default_tile_exe() -> Path:
    """The tile built in this folder if there is one, else the one the installer put here."""
    return TILE_EXE if TILE_EXE.exists() or not BUNDLED_TILE_EXE.exists() else BUNDLED_TILE_EXE


class TileLink:
    def __init__(self, cfg: Config, loop: Any, bus: TileBus | None = None,
                 config_path: Path | None = None):
        self.cfg = cfg
        self.loop = loop
        self.bus = bus or TileBus()
        self.config_path = config_path or DEFAULT_CONFIG_PATH
        self.wants = {"now_playing": False, "readout": False, "levels": False}
        loop.levels_on = lambda: self.wants["levels"]  # mic and voice levels only while shown
        self.stop = threading.Event()
        self.proc: subprocess.Popen | None = None
        self._last_song: dict | None = None
        self._last_game: Any = None
        self._gpu_c: float | None = None
        self._gpu_next = 0.0
        self._art_url: str | None = None
        self._art_data: str | None = None
        self._log_lock = threading.Lock()
        # Set by the tray when a watchdog will start Jarvis again (`jarvis run`): quits for a restart.
        self.restart: Any = None
        self._pending_restart: set[str] = set()  # saved settings that wait for a restart
        try:  # what this run started with: a setting put back to it no longer waits for a restart
            self._started_with: dict[str, Any] = tilesettings.get_settings(self.config_path)["values"]
        except Exception:
            self._started_with = {}
        self._register()
        set_tile = getattr(getattr(loop, "toolbox", None), "set_tile", None)
        if set_tile is not None:
            set_tile(self.control)  # "make the tile smaller", "hide the widget"
        from .briefing.page import set_window_host

        set_window_host(self.open_page)  # the briefing opens in a tile window when the tile can

    # -- requests from the tile -------------------------------------------------

    def _register(self) -> None:
        b = self.bus
        b.handle("mute_listening", self._mute)
        b.handle("talk_now", lambda a: self.loop.talk_now())
        b.handle("stop_talking", lambda a: {"stopped": self.loop.stop_talking()})
        b.handle("media", self._media)
        b.handle("volume", self._volume)
        b.handle("typed_command", self._typed)
        b.handle("confirm_answer", self._confirm)
        b.handle("history", self._history)
        b.handle("want_levels", lambda a: self._want("levels", a))
        b.handle("music_source", self._music_source)
        b.handle("want_now_playing", lambda a: self._want("now_playing", a))
        b.handle("want_readout", lambda a: self._want("readout", a))
        b.handle("get_settings", self._get_settings)
        b.handle("restart_jarvis", self._restart)
        b.handle("set_setting", self._set_setting)
        b.handle("teach_alias", self._teach)
        b.handle("open_briefing", self._open_briefing)

    def _open_briefing(self, args: dict) -> dict:
        """The tile's briefing button: show today's page (not read out)."""
        tb = getattr(self.loop, "toolbox", None)
        if tb is None or not self.cfg.briefing.enabled:
            return {"ok": False, "message": "Briefings are off in the settings."}

        def show() -> None:
            try:
                tb.briefing("open")
            except Exception as e:
                log.info("Briefing button: %s", e)
                self.bus.publish("notice", id="briefing", level="quiet", title="Briefing",
                                 text=str(e) or "The briefing couldn't open.", sticky=False)

        # Building today's issue can take a few seconds the first time: don't hold the request.
        threading.Thread(target=show, name="briefing-button", daemon=True).start()
        return {"ok": True, "message": "Opening your briefing."}

    def _history(self, args: dict) -> dict:
        before, limit = args.get("before"), args.get("limit", 50)
        if (before is not None and not isinstance(before, str)) or isinstance(limit, bool) \
                or not isinstance(limit, int):
            raise RequestError("history takes before (a time) and limit (a number)")
        return history_page(self.loop.commands.path, before, limit)

    def _mute(self, args: dict) -> dict:
        on = args.get("on")
        if on is not None and not isinstance(on, bool):
            raise RequestError("on must be true or false")
        if on is None or on != self.loop.listening_muted:
            self.loop.toggle_mute()
        return {"muted": self.loop.listening_muted}

    def _media(self, args: dict) -> Any:
        action = args.get("action")
        if action not in MEDIA_ACTIONS:
            raise RequestError("Unknown media action")
        return self._tool("media", {"action": action})

    def _volume(self, args: dict) -> dict:
        if args.get("target", "spotify") != "spotify":
            raise RequestError("Only the music volume can be set from the tile")
        try:
            percent = int(args["percent"])
        except (KeyError, TypeError, ValueError):
            raise RequestError("Volume must be a number from 0 to 100") from None
        box = self.loop.toolbox
        try:  # the shown source: Spotify's volume, or the browser's in the Windows mixer
            got = box.music.set_volume(percent, lambda p: box.spotify.set_volume(p).data.get("percent", p))
        except ToolError as e:
            raise RequestError(str(e)) from None
        return {"percent": got if isinstance(got, int) else percent}

    def _music_source(self, args: dict) -> dict:
        pick = {"youtube": "browser"}.get(str(args.get("source")), str(args.get("source")))
        try:
            self.loop.toolbox.music.set_pick(pick)
        except ToolError as e:
            raise RequestError(str(e)) from None
        self._last_song = None  # publish the new card at the next poll
        return {"source": pick}

    def _typed(self, args: dict) -> dict:
        text = str(args.get("text", "")).strip()
        if not text:
            raise RequestError("Type a command first")
        if len(text) > 300:
            raise RequestError("That's too long for one command")

        def run() -> None:
            try:
                self.loop.run_typed(text)
            except Exception:
                log.exception("Typed command failed")

        threading.Thread(target=run, name="tile-typed", daemon=True).start()
        return {"accepted": True}

    def _confirm(self, args: dict) -> dict:
        yes = args.get("yes")
        if not isinstance(yes, bool):
            raise RequestError("yes must be true or false")
        if self.loop.state != "confirm":
            raise RequestError("Nothing is waiting for an answer")
        self.loop.tile_answer = yes
        return {"ok": True}

    def _get_settings(self, args: dict) -> dict:
        data = tilesettings.get_settings(self.config_path)
        mics = tilesettings.list_input_devices()
        current = data["values"].get("audio.input_device") or ""
        choices = [{"value": "", "label": "Computer's default"}] + [{"value": n, "label": n} for n in mics]
        if current and not any(current.lower() in n.lower() for n in mics):
            choices.append({"value": current, "label": f"{current} (not found now)"})
        for d in data["schema"]:
            if d["key"] == "audio.input_device":
                d["choices"] = choices
        link = getattr(self.loop, "discord", None)
        servers = link.server_names() if link is not None else []
        if servers:  # pick from the servers you're in; saved names no longer found stay pickable
            chosen = [str(x) for x in data["values"].get("discord.watch_servers") or []]
            for d in data["schema"]:
                if d["key"] == "discord.watch_servers":
                    d["item_choices"] = servers + [c for c in chosen if c not in servers]
        if link is not None and link.people:  # tick the friends from the people Jarvis has come across
            chosen = [str(x) for x in data["values"].get("discord.friends") or []]
            from .discordlink import clean_name

            names = link.people_names()
            by_clean = {clean_name(n).lower(): n for n in names}
            merged: list[str] = []  # "♰ Freya ♰" and "Freya" are one person: show and tick them once
            for c in chosen:
                c = by_clean.get(clean_name(c).lower(), c)
                if c not in merged:
                    merged.append(c)
            data["values"]["discord.friends"] = merged
            for d in data["schema"]:
                if d["key"] == "discord.friends":
                    d["item_choices"] = names + [c for c in merged if c not in names]
        if link is not None and "discord.nicknames" in data["values"]:  # show names, not Discord ids
            data["values"]["discord.nicknames"] = link.nick_view(dict(data["values"]["discord.nicknames"] or {}))
        data["pending_restart"] = sorted(self._pending_restart)
        data["can_restart"] = self.restart is not None
        return data

    def _restart(self, args: dict) -> dict:
        if self.restart is None:
            raise RequestError("Jarvis can't restart itself when it was started this way. "
                               "Quit it from the tray icon and start it again")
        # Answer first: the link closes as Jarvis quits.
        threading.Timer(0.3, self.restart).start()
        return {"ok": True}

    def _set_setting(self, args: dict) -> dict:
        key = args.get("key", "")
        if key in PROGRAM_KEYS:
            current = tilesettings.get_settings(self.config_path)["values"].get(key)
            _check_programs(key, args.get("value"), current)
        value = args.get("value")
        link = getattr(self.loop, "discord", None)
        if key == "discord.nicknames" and link is not None and isinstance(value, dict):
            value = link.nick_store(value)  # a typed name is saved under the person's id when known
        result = tilesettings.set_setting(args.get("key", ""), value, self.config_path)
        item = tilesettings.SCHEMA_BY_KEY.get(key)
        if item is not None and item.restart:
            now = tilesettings.get_settings(self.config_path)["values"].get(key)
            if key in self._started_with and now == self._started_with[key]:
                self._pending_restart.discard(key)
            elif result.get("restart"):
                self._pending_restart.add(key)
        if not result.get("restart"):
            self._apply_live(key)
        self.bus.publish("settings", values=tilesettings.get_settings(self.config_path)["values"],
                         pending_restart=sorted(self._pending_restart))
        return result

    def _apply_live(self, key: str) -> None:
        """Settings that don't need a restart take effect now: the running config is updated in
        place, and tools built from the changed section are rebuilt on next use."""
        try:
            section = tilesettings.apply_live(self.cfg, self.config_path, key)
        except Exception:
            log.exception("Couldn't apply %s live; it applies after a restart", key)
            return
        toolbox = getattr(self.loop, "toolbox", None)
        forget = getattr(toolbox, "forget", None)
        if section and forget is not None:
            forget(*REBUILD.get(section, ()))
        if key in ("discord.watch_servers", "discord.watch_channels", "discord.watch_limit"):
            link = getattr(self.loop, "discord", None)
            if link is not None:  # re-read the channels in the background: it talks to Discord
                threading.Thread(target=link.reload_watch, name="discord-reload", daemon=True).start()
        if key == "replies.mode" and toolbox is not None:
            toolbox.assistant.mode = self.cfg.replies.mode
        if key == "replies.speed":
            engines = getattr(getattr(self.loop, "speaker", None), "_engines", None)
            if isinstance(engines, dict):
                engines.clear()  # voices are built with the speed; rebuilt on the next reply

    def _teach(self, args: dict) -> dict:
        return tilesettings.teach_alias(str(args.get("heard", "")), str(args.get("meant", "")), self.config_path)

    def _want(self, what: str, args: dict) -> dict:
        on = args.get("on")
        if not isinstance(on, bool):
            raise RequestError("on must be true or false")
        self.wants[what] = on
        if what == "now_playing" and self.wants[what]:
            self._last_song = None  # send the current song at once
        return {what: self.wants[what]}

    def _tool(self, name: str, args: dict) -> Any:
        try:
            result = self.loop.toolbox.run(name, args)
        except ToolError as e:
            raise RequestError(str(e)) from None
        if not result.ok:
            raise RequestError(result.message)
        return {"message": result.message}

    # -- events to the tile -----------------------------------------------------

    def on_state(self, state: str, **extra: Any) -> None:
        line = {"listening": 'Say "hey Jarvis"', "muted": "Listening is off", "asleep": 'Say "wake up" to start again',
                "error": "Microphone not found. Retrying",
                "followup": 'Go ahead, no need to say "Jarvis"'}.get(state)
        self.bus.publish("state", state=state, **({"line": line} if line else {}), **extra)

    def on_event(self, kind: str, **data: Any) -> None:
        self.bus.publish(kind, **data)

    def toggle(self) -> None:
        if self.cfg.tile.enabled and (self.proc is None or self.proc.poll() is not None):
            self.launch()  # quit or crashed: the hotkey brings it back
            return
        self.bus.publish("tile", action="toggle")

    def control(self, action: str) -> None:
        """The `tile` tool: show/hide, one size step (done by the tile page), or a named form."""
        if self.bus.connected:
            self._send_control(action)
            return
        if action == "hide":
            return  # no tile connected: nothing showing
        if self.proc is None or self.proc.poll() is not None:
            # Quit or crashed: bring it back first (it opens shown, where it was).
            if not self.cfg.tile.enabled or not self.launch():
                raise ToolError("The tile isn't running.")
            if action == "show":
                return
        # Starting or reconnecting: `tile` events aren't kept for late joiners, so wait for it.
        threading.Thread(target=self._control_when_up, args=(action,), daemon=True).start()

    def _control_when_up(self, action: str, timeout_s: float = 8.0, settle_s: float = 1.0) -> None:
        deadline = time.monotonic() + timeout_s
        while not self.bus.connected:
            if time.monotonic() > deadline or self.stop.wait(0.1):
                return
        # Give the page a moment to learn its current form, so a step starts from the right one.
        if not self.stop.wait(settle_s):
            self._send_control(action)

    def _send_control(self, action: str) -> None:
        if action in ("show", "hide"):
            self.bus.publish("tile", action=action)
        elif action in ("larger", "smaller"):
            self.bus.publish("tile", action="show")
            self.bus.publish("tile", action="step", dir=1 if action == "larger" else -1)
        else:
            self.bus.publish("tile", action="layout", layout=action)

    def open_page(self, url: str, screen: str) -> bool:
        """Show a page (the briefing) in a window of the tile's own (WebView2, no browser needed).
        False when no connected tile can do that; the caller then uses a browser. The tile doesn't
        answer, so a window that fails to open on the tile's side isn't noticed here."""
        if not self.bus.can("open_page"):
            return False
        self.bus.publish("tile", action="open_page", url=url, screen=screen, title="Jarvis briefing")
        return True

    # -- pollers ----------------------------------------------------------------

    def _poll(self) -> None:
        next_song = next_readout = next_steam = 0.0
        import time

        while not self.stop.wait(0.5):
            now = time.monotonic()
            if not self.bus.connected:
                continue
            if self.wants["now_playing"] and now >= next_song:
                playing = self._now_playing()
                next_song = now + NOW_PLAYING_S[0 if playing else 1]
            if self.wants["readout"] and now >= next_readout:
                self._readout()
                next_readout = now + READOUT_S
            if now >= next_steam:
                self._steam()
                next_steam = now + STEAM_S

    def _now_playing(self) -> bool:
        try:
            song = self.loop.toolbox.music.update()
        except Exception as e:
            log.debug("Now playing for the tile: %s", e)
            song = None
        song = self._with_extras(song)
        if _song_key(song) != _song_key(self._last_song):
            self._last_song = song
            out = dict(song) if song else {"none": True}
            if song and song.get("art_url"):
                out["art_url"] = self._art(song["art_url"])
            self.bus.publish("now_playing", **out)
        return bool(song and song.get("is_playing"))

    def _with_extras(self, song: dict | None) -> dict | None:
        """The card plus a liked mark (Spotify songs) and minutes left on the sleep timer."""
        if not song:
            return song
        song = dict(song)
        box = self.loop.toolbox
        uri = song.pop("uri", None)
        if uri and song.get("source", "spotify") == "spotify":
            try:
                song["liked"] = box.spotify.is_liked(uri)
            except Exception:
                song["liked"] = None
        try:
            left = box.sleep_timer.remaining_s()
        except Exception:
            left = None
        song["sleep_min"] = None if left is None else max(1, round(left / 60))
        return song

    def _art(self, url: str) -> str | None:
        """Album art as a data: URL, so the tile never loads anything from the internet."""
        if url.startswith("data:image/") and len(url) <= ART_MAX_BYTES * 2:  # a browser tab's thumbnail, already inline
            return url
        if url == self._art_url:
            return self._art_data
        data = None
        if url.startswith("https://i.scdn.co/"):
            try:
                r = self.loop.toolbox.spotify.http.get(url, timeout=5)
                if r.status_code == 200 and len(r.content) <= ART_MAX_BYTES:
                    kind = r.headers.get("content-type", "image/jpeg").split(";")[0]
                    if kind in ("image/jpeg", "image/png", "image/webp"):
                        data = f"data:{kind};base64," + base64.b64encode(r.content).decode()
            except Exception as e:
                log.debug("Album art: %s", e)
        self._art_url, self._art_data = url, data
        return data

    def _readout(self) -> None:
        try:
            import psutil

            cpu = psutil.cpu_percent(interval=None)
        except Exception:
            cpu = None
        self.bus.publish("readout", cpu_pct=cpu, gpu_c=self._gpu_temp())

    def _gpu_temp(self) -> float | None:
        """GPU temperature from LibreHardwareMonitor or HWiNFO, looked up every 10 s (None when neither runs)."""
        import time

        now = time.monotonic()
        if now < self._gpu_next:
            return self._gpu_c
        self._gpu_next = now + 10.0
        try:
            self._gpu_c = self.loop.toolbox.pc("gpu_temp").data.get("temp_c")
        except Exception:
            self._gpu_c = None
        return self._gpu_c

    def _steam(self) -> None:
        try:
            game = self.loop.toolbox.steam.running()
        except Exception:
            game = None
        name = game.name if game else None
        try:
            busy = self.loop.toolbox.steam.download_progress()
        except Exception:
            busy = []
        download = {"name": busy[0][0], "pct": busy[0][1]} if busy else None
        if (name, download) != self._last_game:
            self._last_game = (name, download)
            self.bus.publish("steam", game=name, app_id=game.app_id if game else None, download=download)

    # -- lifecycle --------------------------------------------------------------

    def start(self) -> TileLink:
        if self.cfg.tile.log:
            self.bus.on_traffic = self._log_traffic
        self.bus.start()
        threading.Thread(target=self._poll, name="tile-poll", daemon=True).start()
        if self.cfg.tile.enabled:
            self.launch()
        return self

    def _log_traffic(self, direction: str, msg: dict) -> None:
        entry: dict[str, Any] = {
            k: (v[:60] + "...") if isinstance(v, str) and v.startswith("data:") else v for k, v in msg.items()}
        args = entry.get("args")
        if entry.get("name") == "set_setting" and isinstance(args, dict):
            entry["args"] = {"key": args.get("key")}  # values can be long
        if entry.get("tool") == "discord" and "result" in entry:  # what friends wrote stays out of every log
            entry["result"] = "(private)"
        if entry.get("kind") == "notice" and str(entry.get("id", "")).startswith("discord-ask"):
            entry["text"] = "(private)"
        if entry.get("kind") == "tile" and entry.get("action") == "open_page":
            entry["url"] = "(page address left out: it holds the page's token)"
        line = json.dumps({"ts": commandlog.now(), "dir": direction, **entry}, ensure_ascii=False)
        with self._log_lock, (LOG_DIR / "tile.jsonl").open("a", encoding="utf-8") as f:
            f.write(line + "\n")

    def launch(self) -> bool:
        exe = Path(self.cfg.tile.exe) if self.cfg.tile.exe else default_tile_exe()
        if not exe.exists():
            log.info("No tile program at %s (build it in tile/ with npm run tauri build)", exe)
            return False
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        try:
            self.proc = subprocess.Popen([str(exe)], stdin=subprocess.PIPE, creationflags=flags)
            assert self.proc.stdin is not None
            self.proc.stdin.write(self.bus.launch_line().encode())
            self.proc.stdin.flush()  # kept open: the tile quits when this pipe closes
        except OSError as e:
            log.warning("Couldn't start the tile: %s", e)
            return False
        return True

    def close(self) -> None:
        self.stop.set()
        set_tile = getattr(getattr(self.loop, "toolbox", None), "set_tile", None)
        if set_tile is not None:
            set_tile(None)
        from .briefing.page import set_window_host

        set_window_host(None)
        if self.proc and self.proc.stdin:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
        self.bus.close()


def _song_key(song: dict | None) -> tuple | None:
    """What changes the card: progress alone doesn't (the tile moves the bar itself)."""
    if not song:
        return None
    return (song.get("title"), song.get("artist"), song.get("is_playing"), song.get("volume_pct"),
            song.get("art_url"), song.get("liked"), song.get("sleep_min"), song.get("source"), song.get("source_app"), song.get("pick"),
            tuple((s["id"], s["title"], s["playing"]) for s in song.get("sources", ())))


# Settings that choose what Jarvis runs: from the tile, only real programs on this PC.
PROGRAM_KEYS = {"apps.programs", "steam.path"}
PROGRAM_SUFFIXES = (".exe", ".lnk")


def _program_ok(command: str) -> bool:
    import os
    import shlex

    command = os.path.expandvars(command.strip())
    if command.startswith("steam://"):
        return True
    try:
        first = shlex.split(command, posix=False)[0].strip('"')
    except (ValueError, IndexError):
        return False
    path = Path(first)
    if not path.is_absolute():  # a bare name like notepad.exe is found on the PATH
        return first.lower().endswith(".exe") and os.sep not in first and "/" not in first
    return path.suffix.lower() in PROGRAM_SUFFIXES and path.is_file()


def _check_programs(key: str, value: Any, current: Any = None) -> None:
    """Only new or changed entries are checked; what's already in config.toml stays."""
    if key == "steam.path":
        if value and not Path(str(value)).is_dir():
            raise RequestError("That Steam folder doesn't exist")
        return
    if not isinstance(value, dict):
        return  # the settings code gives the plain-words error
    before = current if isinstance(current, dict) else {}
    for name, program in value.items():
        if before.get(name) == program:
            continue
        command = program.get("open", "") if isinstance(program, dict) else program
        if not isinstance(command, str) or not _program_ok(command):
            raise RequestError(f"{name}: pick a program (.exe or shortcut) that exists on this PC")
