"""Connects the voice loop to the desktop tile (tile/, see tile/PROTOCOL.md).

Starts the link (jarvis/tilebus.py), answers the tile's requests, sends it
what happens, polls Spotify / Steam / CPU only while the tile wants them, and
starts the tile program with the port and token on its stdin. The stdin pipe
stays open: the tile quits when Jarvis does.
"""

from __future__ import annotations

import base64
import logging
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from . import tilesettings
from .config import DEFAULT_CONFIG_PATH, PROJECT_ROOT, Config
from .tilebus import RequestError, TileBus, history_page

log = logging.getLogger(__name__)

TILE_EXE = PROJECT_ROOT / "tile" / "src-tauri" / "target" / "release" / "jarvis-tile.exe"
MEDIA_ACTIONS = {"play", "pause", "next", "previous"}
NOW_PLAYING_S = (5.0, 15.0)  # poll while playing, while paused
READOUT_S = 2.0
STEAM_S = 10.0
ART_MAX_BYTES = 200_000


class TileLink:
    def __init__(self, cfg: Config, loop: Any, bus: TileBus | None = None,
                 config_path: Path | None = None):
        self.cfg = cfg
        self.loop = loop
        self.bus = bus or TileBus()
        self.config_path = config_path or DEFAULT_CONFIG_PATH
        self.wants = {"now_playing": False, "readout": False, "levels": False}
        self.stop = threading.Event()
        self.proc: subprocess.Popen | None = None
        self._last_song: dict | None = None
        self._last_game: str | None = None
        self._art_url: str | None = None
        self._art_data: str | None = None
        self._register()

    # -- requests from the tile -------------------------------------------------

    def _register(self) -> None:
        b = self.bus
        b.handle("mute_listening", self._mute)
        b.handle("talk_now", lambda a: self.loop.talk_now())
        b.handle("media", self._media)
        b.handle("volume", self._volume)
        b.handle("typed_command", self._typed)
        b.handle("confirm_answer", self._confirm)
        b.handle("history", lambda a: history_page(self.loop.commands.path, a.get("before"), a.get("limit", 50)))
        b.handle("want_levels", lambda a: self._want("levels", a))
        b.handle("want_now_playing", lambda a: self._want("now_playing", a))
        b.handle("want_readout", lambda a: self._want("readout", a))
        b.handle("get_settings", lambda a: tilesettings.get_settings(self.config_path))
        b.handle("set_setting", self._set_setting)
        b.handle("teach_alias", self._teach)

    def _mute(self, args: dict) -> dict:
        on = args.get("on")
        if on is None or bool(on) != self.loop.listening_muted:
            self.loop.toggle_mute()
        return {"muted": self.loop.listening_muted}

    def _media(self, args: dict) -> Any:
        action = args.get("action")
        if action not in MEDIA_ACTIONS:
            raise RequestError("Unknown media action")
        return self._tool("media", {"action": action})

    def _volume(self, args: dict) -> dict:
        if args.get("target", "spotify") != "spotify":
            raise RequestError("Only Spotify's volume can be set from the tile")
        try:
            percent = int(args["percent"])
        except (KeyError, TypeError, ValueError):
            raise RequestError("Volume must be a number from 0 to 100") from None
        result = self.loop.toolbox.spotify.set_volume(percent)
        return {"percent": result.data.get("percent", percent)}

    def _typed(self, args: dict) -> dict:
        text = str(args.get("text", "")).strip()
        if not text:
            raise RequestError("Type a command first")
        if len(text) > 300:
            raise RequestError("That's too long for one command")

        def run() -> None:
            try:
                outcome = self.loop.handler.process(text)
                self.loop._tell_tile(outcome, outcome.seconds)
                self.loop.handler.log(outcome, typed=True)
                self.loop.respond(outcome)
            except Exception:
                log.exception("Typed command failed")

        threading.Thread(target=run, name="tile-typed", daemon=True).start()
        return {"accepted": True}

    def _confirm(self, args: dict) -> dict:
        if self.loop.state != "confirm":
            raise RequestError("Nothing is waiting for an answer")
        self.loop.tile_answer = bool(args.get("yes"))
        return {"ok": True}

    def _set_setting(self, args: dict) -> dict:
        result = tilesettings.set_setting(args.get("key", ""), args.get("value"), self.config_path)
        self.bus.publish("settings", values=tilesettings.get_settings(self.config_path)["values"])
        return result

    def _teach(self, args: dict) -> dict:
        return tilesettings.teach_alias(str(args.get("heard", "")), str(args.get("meant", "")), self.config_path)

    def _want(self, what: str, args: dict) -> dict:
        self.wants[what] = bool(args.get("on"))
        if what == "now_playing" and self.wants[what]:
            self._last_song = None  # send the current song at once
        return {what: self.wants[what]}

    def _tool(self, name: str, args: dict) -> Any:
        result = self.loop.toolbox.run(name, args)
        if not result.ok:
            raise RequestError(result.message)
        return {"message": result.message}

    # -- events to the tile -----------------------------------------------------

    def on_state(self, state: str) -> None:
        line = {"listening": 'Say "hey Jarvis"', "muted": "Listening is off", "asleep": 'Say "wake up" to start again',
                "error": "Microphone not found. Retrying"}.get(state)
        self.bus.publish("state", state=state, **({"line": line} if line else {}))

    def on_event(self, kind: str, **data: Any) -> None:
        self.bus.publish(kind, **data)

    def toggle(self) -> None:
        self.bus.publish("tile", action="toggle")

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
            song = self.loop.toolbox.spotify.player()
        except Exception as e:
            log.debug("Now playing for the tile: %s", e)
            song = None
        if song != self._last_song:
            self._last_song = song
            out = dict(song) if song else {"none": True}
            if song and song.get("art_url"):
                out["art_url"] = self._art(song["art_url"])
            self.bus.publish("now_playing", **out)
        return bool(song and song.get("is_playing"))

    def _art(self, url: str) -> str | None:
        """Album art as a data: URL, so the tile never loads anything from the internet."""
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
        # GPU temperature needs AMD's ADLX library; not wired yet (docs/tile-design.md).
        self.bus.publish("readout", cpu_pct=cpu, gpu_c=None)

    def _steam(self) -> None:
        try:
            game = self.loop.toolbox.steam.running()
        except Exception:
            game = None
        name = game.name if game else None
        if name != self._last_game:
            self._last_game = name
            self.bus.publish("steam", game=name, app_id=game.app_id if game else None)

    # -- lifecycle --------------------------------------------------------------

    def start(self) -> TileLink:
        self.bus.start()
        threading.Thread(target=self._poll, name="tile-poll", daemon=True).start()
        if self.cfg.tile.enabled:
            self.launch()
        return self

    def launch(self) -> bool:
        exe = Path(self.cfg.tile.exe) if self.cfg.tile.exe else TILE_EXE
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
        if self.proc and self.proc.stdin:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
        self.bus.close()
