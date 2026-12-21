"""Which music source the tile and the voice commands act on: Spotify or the browser (YouTube).

Rules (from the tile design): show the source that started playing most recently; a paused source
stays shown until another starts; a pick from the menu holds until any source starts playing again
(then it's automatic again); a source that closes drops out. Spotify-only commands (playlists, likes,
the sleep timer) never go through here.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from .tools.base import ToolError

log = logging.getLogger(__name__)

SOURCES = ("spotify", "browser")
NAMES = {"spotify": "Spotify", "browser": "YouTube"}
CACHE_S = 1.5


class MusicSources:
    def __init__(self, spotify_player: Callable[[], dict | None], browser: Any,
                 clock: Callable[[], float] = time.monotonic):
        self._spotify_player, self.browser, self._clock = spotify_player, browser, clock
        self.pick = "auto"
        self._started: dict[str, float] = {}
        self._was_playing: dict[str, bool] = {}
        self._last_shown: str | None = None
        self._cache: tuple[float, dict | None] | None = None
        self._lock = threading.RLock()  # the tile poll and a voice command may both update

    # -- reading -------------------------------------------------------------

    def _read(self) -> dict[str, dict | None]:
        try:
            sp = self._spotify_player()
        except Exception as e:
            log.debug("Spotify for the music source: %s", e)
            sp = None
        if sp is not None:
            sp = {**sp, "source": "spotify", "source_label": "SPOTIFY", "source_app": "SPOTIFY"}
        return {"spotify": sp, "browser": self.browser.snapshot() if self.browser else None}

    def update(self) -> dict[str, Any] | None:
        """Poll both sources and decide what to show. The card (or None) carries `sources` for the menu."""
        with self._lock:
            return self._update()

    def _update(self) -> dict[str, Any] | None:
        now = self._clock()
        live = self._read()
        for name, song in live.items():
            playing = bool(song and song.get("is_playing"))
            if playing and not self._was_playing.get(name):
                self._started[name] = now
                if self.pick not in ("auto", name):  # a pick holds until a different source starts playing
                    self.pick = "auto"
            self._was_playing[name] = playing
        songs = {n: song for n, song in live.items() if song}
        present = [n for n in SOURCES if n in songs]
        shown = None
        if self.pick != "auto" and self.pick in songs:
            shown = self.pick
        elif present:
            playing_now = [n for n in present if songs[n].get("is_playing")]
            if playing_now:
                shown = max(playing_now, key=lambda n: self._started.get(n, 0.0))
            elif self._last_shown in songs:
                shown = self._last_shown
            else:
                shown = present[0]
        self._last_shown = shown
        sources = [{"id": n, "title": songs[n]["title"], "playing": bool(songs[n].get("is_playing")),
                    "label": songs[n]["source_label"]} for n in present]
        card = {**songs[shown], "sources": sources, "pick": self.pick} if shown else None
        self._cache = (now, card)
        return card

    def current(self) -> dict[str, Any] | None:
        """The shown card, from the last poll when it is fresh."""
        if self._cache is not None and self._clock() - self._cache[0] < CACHE_S:
            return self._cache[1]
        return self.update()

    def shown(self) -> str:
        card = self.current()
        return card["source"] if card else "spotify"

    def shown_fast(self, max_age: float = 20.0) -> str:
        """The shown source for a command, without waiting on Spotify: the last decision if it is recent,
        else a quick look at the browser (no browser media means Spotify, with no Spotify call)."""
        with self._lock:
            if self._cache is not None and self._clock() - self._cache[0] < max_age:
                return self._cache[1]["source"] if self._cache[1] else "spotify"
            if self.browser is None or self.browser.snapshot() is None:
                return "spotify"
            card = self._update()
            return card["source"] if card else "spotify"

    # -- choosing and acting -------------------------------------------------

    def set_pick(self, source: str) -> str:
        if source not in ("auto", *SOURCES):
            raise ToolError(f"I don't know a music source called {source!r}.")
        self.pick = source
        self._cache = None
        return source

    def control(self, action: str, spotify_media: Callable[[str], Any]) -> Any:
        """Pause, skip and so on on the shown source."""
        if self.shown_fast() == "browser" and self.browser is not None:
            self.browser.control(action)
            return None
        return spotify_media(action)

    def set_volume(self, percent: int, spotify_volume: Callable[[int], Any]) -> Any:
        if self.shown() == "browser" and self.browser is not None:
            return self.browser.set_volume(percent)
        return spotify_volume(percent)
