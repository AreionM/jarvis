"""Spotify Web API: play saved playlists and say what's playing.

Sign-in uses PKCE, so only the app's Client ID is needed (no client secret).
The refresh token is kept in Windows Credential Manager, never in a cache file.
Play/pause/skip don't need any of this: they use media keys (tools/media.py).
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import logging
import random
import secrets
import threading
import time
import urllib.parse
import webbrowser
from collections.abc import Callable
from typing import Any, Protocol

import httpx

from ..fuzzy import best_match, normalize
from .base import Result, ToolError
from .steam import default_opener

log = logging.getLogger(__name__)

AUTH_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
API = "https://api.spotify.com/v1"
SCOPES = (
    "user-modify-playback-state user-read-playback-state playlist-read-private "
    "user-library-read user-top-read user-read-recently-played "
    "user-library-modify playlist-modify-private playlist-modify-public"
)
RELOGIN = "Spotify needs a new sign-in for that. Run: uv run jarvis tool spotify login"
# Spotify's names for time ranges, by what you'd say.
PERIODS = {"month": "short_term", "half_year": "medium_term", "all_time": "long_term"}
MAX_URIS = 100
NOT_CONNECTED = "Spotify isn't connected yet. Run: uv run jarvis tool spotify login"


class SecretStore(Protocol):
    def get(self, name: str) -> str | None: ...
    def put(self, name: str, value: str) -> None: ...
    def delete(self, name: str) -> None: ...


class KeyringStore:
    """Credential Manager, through jarvis.creds."""

    def get(self, name: str) -> str | None:
        from keyring.errors import KeyringError

        from .. import creds

        try:
            return creds.get(name)
        except KeyringError as e:
            raise ToolError("I can't read Windows Credential Manager.") from e

    def put(self, name: str, value: str) -> None:
        from .. import creds

        creds.put(name, value)

    def delete(self, name: str) -> None:
        from .. import creds

        creds.delete(name)


def pkce_pair() -> tuple[str, str]:
    """(code_verifier, code_challenge) as in RFC 7636, S256."""
    verifier = secrets.token_urlsafe(64)[:96]
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def playlist_id(value: str) -> str:
    """Accept a bare ID, a spotify:playlist: URI or a share link."""
    value = value.strip()
    if value.startswith("spotify:playlist:"):
        return value.rsplit(":", 1)[1]
    if "open.spotify.com" in value:
        path = urllib.parse.urlparse(value).path
        parts = [p for p in path.split("/") if p]
        if "playlist" in parts and parts.index("playlist") + 1 < len(parts):
            return parts[parts.index("playlist") + 1]
    return value


class Spotify:
    def __init__(
        self,
        redirect_uri: str = "http://127.0.0.1:8888/callback",
        playlists: dict[str, str] | None = None,
        store: SecretStore | None = None,
        http: httpx.Client | None = None,
        opener: Callable[[str], None] = default_opener,
        sleep: Callable[[float], None] = time.sleep,
        device_wait_s: float = 15.0,
    ):
        self.redirect_uri = redirect_uri
        self.config_playlists = {k: playlist_id(v) for k, v in (playlists or {}).items()}
        self.store = store or KeyringStore()
        self.http = http or httpx.Client(timeout=6.0)
        self._open = opener
        self._sleep = sleep
        self._liked: dict[str, bool] = {}
        self._liked_off_until = 0.0
        self.device_wait_s = device_wait_s
        self._access_token: str | None = None
        self._expires_at = 0.0
        self._my_playlists: dict[str, str] | None = None
        self._my_playlists_at = 0.0

    # -- sign-in ------------------------------------------------------------

    def _client_id(self) -> str:
        cid = self.store.get("spotify_client_id")
        if not cid:
            raise ToolError("The Spotify Client ID isn't set. Run: uv run jarvis keys")
        return cid

    def authorize_url(self, challenge: str, state: str) -> str:
        query = {
            "client_id": self._client_id(),
            "response_type": "code",
            "redirect_uri": self.redirect_uri,
            "code_challenge_method": "S256",
            "code_challenge": challenge,
            "scope": SCOPES,
            "state": state,
        }
        return f"{AUTH_URL}?{urllib.parse.urlencode(query)}"

    def exchange_code(self, code: str, verifier: str) -> None:
        r = self._token_request(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self.redirect_uri,
                "client_id": self._client_id(),
                "code_verifier": verifier,
            }
        )
        self._save_tokens(r)

    def login(self, open_browser: Callable[[str], Any] = webbrowser.open, timeout_s: float = 180) -> None:
        """Opens the Spotify sign-in page and waits for it to redirect back to 127.0.0.1."""
        verifier, challenge = pkce_pair()
        state = secrets.token_urlsafe(16)
        url = self.authorize_url(challenge, state)
        code = _wait_for_redirect(self.redirect_uri, state, url, open_browser, timeout_s)
        self.exchange_code(code, verifier)

    def logout(self) -> None:
        self.store.delete("spotify_refresh_token")
        self._access_token = None

    def is_connected(self) -> bool:
        return bool(self.store.get("spotify_refresh_token"))

    def _token_request(self, form: dict[str, str]) -> dict:
        try:
            r = self.http.post(TOKEN_URL, data=form)
        except httpx.HTTPError as e:
            raise ToolError("I can't reach Spotify.") from e
        if r.status_code != 200:
            log.warning("Spotify token error %s: %s", r.status_code, r.text[:200])
            if r.status_code == 400 and "invalid_grant" in r.text:
                self.store.delete("spotify_refresh_token")
                raise ToolError("Spotify signed me out. Run: uv run jarvis tool spotify login")
            raise ToolError("Spotify sign-in failed.")
        return r.json()

    def _save_tokens(self, tokens: dict) -> None:
        self._access_token = tokens["access_token"]
        self._expires_at = time.time() + float(tokens.get("expires_in", 3600)) - 60
        if tokens.get("refresh_token"):  # Spotify may rotate it
            self.store.put("spotify_refresh_token", tokens["refresh_token"])

    _token_lock = threading.Lock()  # the briefing's sampler and a voice command may refresh at once

    def _token(self) -> str:
        if self._access_token and time.time() < self._expires_at:
            return self._access_token
        with self._token_lock:
            if self._access_token and time.time() < self._expires_at:
                return self._access_token  # the other thread just refreshed it
            return self._refresh_token()

    def _refresh_token(self) -> str:
        refresh = self.store.get("spotify_refresh_token")
        if not refresh:
            raise ToolError(NOT_CONNECTED)
        self._save_tokens(
            self._token_request(
                {"grant_type": "refresh_token", "refresh_token": refresh, "client_id": self._client_id()}
            )
        )
        assert self._access_token
        return self._access_token

    # -- API ----------------------------------------------------------------

    def _call(self, method: str, path: str, *, params=None, json=None, retry: bool = True) -> httpx.Response:
        url = path if path.startswith("http") else API + path
        try:
            r = self.http.request(
                method, url, params=params, json=json, headers={"Authorization": f"Bearer {self._token()}"}
            )
        except httpx.HTTPError as e:
            raise ToolError("I can't reach Spotify.") from e
        if r.status_code == 401 and retry:
            self._access_token = None
            return self._call(method, path, params=params, json=json, retry=False)
        if r.status_code == 429 and retry:
            self._sleep(min(float(r.headers.get("Retry-After", "1")), 5))
            return self._call(method, path, params=params, json=json, retry=False)
        return r

    @staticmethod
    def _error_reason(r: httpx.Response) -> str:
        try:
            err = r.json().get("error", {})
            return str(err.get("reason") or err.get("message") or "")
        except Exception:
            return ""

    def _check(self, r: httpx.Response) -> httpx.Response:
        if r.status_code < 300:
            return r
        reason = self._error_reason(r)
        log.warning("Spotify %s %s -> %s %s", r.request.method, r.request.url.path, r.status_code, reason)
        if r.status_code == 404 and "NO_ACTIVE_DEVICE" in reason:
            raise _NoDevice()
        if r.status_code == 403 and "PREMIUM" in reason.upper():
            raise ToolError("Spotify says this needs Premium.")
        if r.status_code in (401, 403) and "scope" in reason.lower():
            # Signed in before the library/history permissions were added.
            raise ToolError(RELOGIN)
        raise ToolError("Spotify didn't accept that.")

    def devices(self) -> list[dict]:
        return self._check(self._call("GET", "/me/player/devices")).json().get("devices", [])

    def now_playing(self) -> Result:
        r = self._call("GET", "/me/player/currently-playing")
        if r.status_code == 204 or not r.content:
            return Result.done("Nothing's playing on Spotify.", news=True, playing=False)
        item = self._check(r).json().get("item") or {}
        if not item:
            return Result.done("Nothing's playing on Spotify.", news=True, playing=False)
        artists = ", ".join(a["name"] for a in item.get("artists", [])) or item.get("show", {}).get("name", "")
        title = item.get("name", "something")
        msg = f"{title} by {artists}" if artists else title
        return Result.done(msg, news=True, playing=bool(r.json().get("is_playing")), title=title, artists=artists)

    def _current_track(self) -> dict:
        r = self._call("GET", "/me/player/currently-playing")
        item = (self._check(r).json().get("item") or {}) if r.status_code != 204 and r.content else {}
        if item.get("type", "track") != "track" or not item.get("uri"):
            raise ToolError("No song is playing right now.")
        return item

    def is_liked(self, uri: str) -> bool | None:
        """Is this song in Liked Songs? Remembered per song; None when Spotify won't say."""
        if uri in self._liked:
            return self._liked[uri]
        if time.monotonic() < self._liked_off_until:
            return None
        try:
            r = self._call("GET", "/me/library/contains", params={"uris": uri})
            if r.status_code >= 300:  # not offered, or no permission yet: stop asking for 10 minutes
                self._liked_off_until = time.monotonic() + 600
                return None
            if len(self._liked) > 500:
                self._liked.clear()
            self._liked[uri] = bool(r.json()[0])
        except (ToolError, ValueError, IndexError, KeyError, TypeError):
            self._liked_off_until = time.monotonic() + 600
            return None
        return self._liked[uri]

    def like_current(self) -> Result:
        """Save the playing song to Liked Songs."""
        item = self._current_track()
        self._check(self._call("PUT", "/me/library", params={"uris": item["uri"]}))
        self._liked[item["uri"]] = True
        return Result.done(f"Liked {item.get('name', 'the song')}.", news=True)

    def add_current_to_playlist(self, name: str) -> Result:
        """Add the playing song to one of your playlists."""
        item = self._current_track()
        label, pid = self.resolve_playlist(name)
        self._check(self._call("POST", f"/playlists/{pid}/items", json={"uris": [item["uri"]]}))
        return Result.done(f"Added {item.get('name', 'the song')} to {label}.", news=True)

    def player(self) -> dict | None:
        """What the tile shows: song, art, progress and volume. None when nothing is playing."""
        r = self._call("GET", "/me/player")
        if r.status_code == 204 or not r.content:
            return None
        data = self._check(r).json()
        item = data.get("item") or {}
        if not item:
            return None
        album = item.get("album") or {}
        images = album.get("images") or []
        art = min(images, key=lambda i: abs((i.get("width") or 300) - 300)).get("url") if images else None
        return {
            "title": item.get("name", ""),
            "artist": ", ".join(a["name"] for a in item.get("artists", [])),
            "album": album.get("name", ""),
            "art_url": art,
            "progress_ms": data.get("progress_ms") or 0,
            "duration_ms": item.get("duration_ms") or 0,
            "is_playing": bool(data.get("is_playing")),
            "volume_pct": (data.get("device") or {}).get("volume_percent"),
            "uri": item.get("uri") if item.get("type", "track") == "track" else None,
        }

    def set_volume(self, percent: int) -> Result:
        percent = max(0, min(100, int(percent)))
        self._check(self._call("PUT", "/me/player/volume", params={"volume_percent": percent}))
        return Result.done(f"Spotify volume {percent}%", percent=percent)

    def change_volume(self, delta_pct: int) -> Result:
        """Spotify's own volume up or down by delta_pct points, from where it is now."""
        r = self._call("GET", "/me/player")
        if r.status_code == 204 or not r.content:
            raise ToolError("Spotify isn't playing on a device I can reach.")
        now = (self._check(r).json().get("device") or {}).get("volume_percent")
        if now is None:
            raise ToolError("This Spotify device doesn't let me change its volume.")
        return self.set_volume(int(now) + int(delta_pct))

    def is_playing(self) -> bool | None:
        """True/False if Spotify reports a state, None if it can't tell."""
        if not self.is_connected():
            return None
        r = self._call("GET", "/me/player")
        if r.status_code == 204 or not r.content:
            return False
        if r.status_code >= 300:
            return None
        return bool(r.json().get("is_playing"))

    def my_playlists(self) -> dict[str, str]:
        """Name -> ID for playlists you own or follow (cached for 10 minutes)."""
        if self._my_playlists is not None and time.time() - self._my_playlists_at < 600:
            return self._my_playlists
        found: dict[str, str] = {}
        url: str | None = "/me/playlists"
        params: dict | None = {"limit": 50}
        while url:
            data = self._check(self._call("GET", url, params=params)).json()
            for p in data.get("items", []):
                if p and p.get("name") and p.get("id"):
                    found.setdefault(p["name"], p["id"])
            url, params = data.get("next"), None
        self._my_playlists, self._my_playlists_at = found, time.time()
        return found

    def resolve_playlist(self, name: str) -> tuple[str, str]:
        """(display name, ID). Names in config.toml win over your Spotify library."""
        match = best_match(name, self.config_playlists)
        if match:
            pid = self.config_playlists[match[0]]
            if not pid:
                raise ToolError(f"{match[0].title()} has no playlist ID in config.toml yet.")
            return match[0], pid
        mine = self.my_playlists()
        match = best_match(name, mine)
        if not match:
            raise ToolError(f"I couldn't find a playlist called {name}.")
        return match[0], mine[match[0]]

    def _pick_device(self, devices: list[dict]) -> dict | None:
        usable = [d for d in devices if not d.get("is_restricted")]
        for d in usable:
            if d.get("is_active"):
                return d
        for d in usable:  # prefer this PC's desktop app over phones and speakers
            if d.get("type") == "Computer":
                return d
        return None

    def _wake_device(self) -> tuple[str, bool]:
        """Returns (device_id, started_app). Launches the desktop app if needed."""
        device = self._pick_device(self.devices())
        started = False
        if device is None:
            log.info("No Spotify device; starting the desktop app")
            self._open("spotify:")
            started = True
            waited = 0.0
            while device is None and waited < self.device_wait_s:
                self._sleep(0.5)
                waited += 0.5
                device = self._pick_device(self.devices())
            if device is None:
                raise ToolError("I started Spotify but it didn't show up. Try again in a moment.")
        if not device.get("is_active"):
            self._check(self._call("PUT", "/me/player", json={"device_ids": [device["id"]], "play": False}))
        return device["id"], started

    def play_playlist(self, name: str, shuffle: bool = True) -> Result:
        title, pid = self.resolve_playlist(name)
        device_id, started = self._wake_device()
        self._start(device_id, shuffle, {"context_uri": f"spotify:playlist:{pid}"})
        if started:
            return Result.done(f"Spotify wasn't open, so I started it. Playing {title}.", news=True, playlist=pid)
        return Result.done(f"Playing {title}" + (", shuffled" if shuffle else ""), playlist=pid)

    # -- search, library and history ---------------------------------------

    def search(self, query: str, kind: str = "any") -> dict:
        """Best match for a spoken query: {"type", "uri", "name", "by"}."""
        types = {"any": "track,artist,album,playlist", "track": "track", "artist": "artist",
                 "album": "album", "playlist": "playlist"}.get(kind)
        if types is None:
            raise ToolError(f"Unknown kind {kind!r}.")
        data = self._check(
            self._call("GET", "/search", params={"q": query, "type": types, "limit": 5, "best_match": "true"})
        ).json()
        items = list((data.get("best_match") or {}).get("items") or [])
        if kind != "any":
            items = [i for i in items if i and i.get("type") == kind]
        if not items:  # no best match: take the top result of the first type that has one
            for t in types.split(","):
                found = [i for i in (data.get(f"{t}s") or {}).get("items") or [] if i]
                if found:
                    items = [found[0]]
                    break
        if not items:
            raise ToolError(f"I couldn't find {query} on Spotify.")
        item = _prefer_exact_title(query, items[0], data, types)
        by = ", ".join(a["name"] for a in item.get("artists", [])[:2])
        if item.get("type") == "playlist":
            by = (item.get("owner") or {}).get("display_name", "")
        return {"type": item["type"], "uri": item["uri"], "name": item.get("name", query), "by": by}

    def _start(self, device_id: str, shuffle: bool, body: dict) -> None:
        self._check(
            self._call("PUT", "/me/player/shuffle", params={"state": str(shuffle).lower(), "device_id": device_id})
        )
        try:
            self._check(self._call("PUT", "/me/player/play", params={"device_id": device_id}, json=body))
        except _NoDevice:
            raise ToolError("Spotify lost its device. Try again.") from None

    def play_music(self, query: str, kind: str = "any", shuffle: bool = False, queue: bool = False) -> Result:
        """Search and play (or queue) a song, artist, album or playlist."""
        hit = self.search(query, kind)
        label = f"{hit['name']} by {hit['by']}" if hit["by"] and hit["type"] in ("track", "album") else hit["name"]
        if queue:
            if hit["type"] != "track":
                raise ToolError("I can only add single songs to the queue.")
            device_id, _ = self._wake_device()
            self._check(self._call("POST", "/me/player/queue", params={"uri": hit["uri"], "device_id": device_id}))
            return Result.done(f"Added {label} to the queue", news=True, uri=hit["uri"])
        device_id, started = self._wake_device()
        if hit["type"] == "track":
            self._start(device_id, False, {"uris": [hit["uri"]]})
        else:
            self._start(device_id, shuffle, {"context_uri": hit["uri"]})
        prefix = "Spotify wasn't open, so I started it. " if started else ""
        # Always said aloud: it tells you what the search picked, in case it misheard.
        return Result.done(f"{prefix}Playing {label}", news=True, uri=hit["uri"], kind=hit["type"])

    def _paged(self, path: str, params: dict | None, limit: int) -> list[dict]:
        out: list[dict] = []
        url: str | None = path
        while url and len(out) < limit:
            data = self._check(self._call("GET", url, params=params)).json()
            out += [i for i in data.get("items", []) if i]
            url, params = data.get("next"), None
        return out[:limit]

    def liked_tracks(self, limit: int = 200) -> list[dict]:
        return [i["track"] for i in self._paged("/me/tracks", {"limit": 50}, limit) if i.get("track")]

    def top(self, what: str, period: str = "month", limit: int = 50) -> list[dict]:
        if what not in ("tracks", "artists"):
            raise ToolError(f"Unknown top list {what!r}.")
        return self._paged(f"/me/top/{what}", {"limit": min(limit, 50), "time_range": PERIODS[period]}, limit)

    def recently_played(self, limit: int = 50) -> list[dict]:
        """Spotify's last plays, newest first: [{played_at, track}] (the briefing's recap keeps them)."""
        data = self._check(self._call("GET", "/me/player/recently-played", params={"limit": min(limit, 50)})).json()
        return [i for i in data.get("items", []) if i and i.get("track")]

    def recent_tracks(self, limit: int = 50) -> list[dict]:
        return [i["track"] for i in self.recently_played(limit)]

    def play_my_music(self, source: str, shuffle: bool = True) -> Result:
        """Play from your own listening: liked songs, top tracks or recently played."""
        if source == "liked":
            tracks, label = self.liked_tracks(), "your liked songs"
        elif source == "top":
            tracks, label = self.top("tracks", "month"), "your top songs this month"
        elif source == "recent":
            tracks, label = self.recent_tracks(), "what you've been listening to"
        else:
            raise ToolError(f"Unknown source {source!r}.")
        uris = list(dict.fromkeys(t["uri"] for t in tracks if t.get("uri")))
        if not uris:
            raise ToolError(f"I couldn't find any of {label}.")
        if shuffle:
            self._shuffle(uris)
        device_id, started = self._wake_device()
        # Shuffle the list ourselves and play it in that order, so the first song is random too.
        self._start(device_id, False, {"uris": uris[:MAX_URIS]})
        prefix = "Spotify wasn't open, so I started it. " if started else ""
        return Result.done(f"{prefix}Playing {label}", news=bool(started), count=len(uris))

    _shuffle = staticmethod(random.shuffle)

    def listening(self, kind: str, period: str = "month") -> Result:
        """A short spoken summary of your listening."""
        if period not in PERIODS:
            raise ToolError(f"Unknown period {period!r}.")
        when = {"month": "lately", "half_year": "over the last six months", "all_time": "of all time"}[period]
        if kind == "recent":
            names = list(dict.fromkeys(_song(t) for t in self.recent_tracks(20)))[:3]
            if not names:
                return Result.done("I don't see anything you've played recently.", news=True)
            return Result.done("Recently you played " + _and(names) + ".", news=True, items=names)
        if kind == "top_artists":
            names = [a["name"] for a in self.top("artists", period, 5)][:5]
            if not names:
                return Result.done("Spotify doesn't have top artists for you yet.", news=True)
            return Result.done(f"Your top artists {when} are " + _and(names) + ".", news=True, items=names)
        if kind == "top_tracks":
            names = [_song(t) for t in self.top("tracks", period, 5)][:3]
            if not names:
                return Result.done("Spotify doesn't have top songs for you yet.", news=True)
            return Result.done(f"Your top songs {when} are " + _and(names) + ".", news=True, items=names)
        raise ToolError(f"Unknown listening question {kind!r}.")


def _prefer_exact_title(query: str, picked: dict, data: dict, types: str) -> dict:
    """Spotify's pick unless another top result is named exactly as said.

    "dead presidents j cole" ranks Jay-Z's "Dead Presidents II" first; J. Cole's
    "Dead Presidents" is in the results too, and its title (plus artist) is what was said.
    """
    q = normalize(query)

    def said(item: dict) -> int:
        """2 = title and an artist both said, 1 = title is the whole query, 0 = neither."""
        name = normalize(item.get("name", ""))
        if not name or f" {name} " not in f" {q} ":
            return 0
        rest = f" {q} ".replace(f" {name} ", " ", 1).strip()
        if not rest:
            return 1
        artists = [normalize(a.get("name", "")) for a in item.get("artists", [])]
        return 2 if any(a and (rest == a or rest.replace(" ", "") == a.replace(" ", "")) for a in artists) else 0

    if said(picked):
        return picked
    candidates = [i for t in types.split(",") for i in ((data.get(f"{t}s") or {}).get("items") or [])[:5] if i]
    best = max(candidates, key=said, default=None)
    return best if best is not None and said(best) else picked


def _song(track: dict) -> str:
    artist = ", ".join(a["name"] for a in track.get("artists", [])[:1])
    return f"{track.get('name', 'something')} by {artist}" if artist else track.get("name", "something")


def _and(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


class _NoDevice(ToolError):
    def __init__(self) -> None:
        super().__init__("Spotify has no active device.")


def _wait_for_redirect(
    redirect_uri: str, state: str, url: str, open_browser: Callable[[str], Any], timeout_s: float
) -> str:
    parsed = urllib.parse.urlparse(redirect_uri)
    result: dict[str, str] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if urllib.parse.urlparse(self.path).path != parsed.path:
                self.send_response(404)
                self.end_headers()
                return
            if "error" in q:  # Spotify's own reason (e.g. access_denied) beats a state check
                result["error"] = q["error"][0]
            elif q.get("state", [""])[0] != state:
                result["error"] = "state mismatch"
            else:
                result["code"] = q.get("code", [""])[0]
            ok = "code" in result
            self.send_response(200 if ok else 400)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            msg = "Jarvis is connected to Spotify. You can close this tab." if ok else "Sign-in failed."
            self.wfile.write(f"<html><body><p>{msg}</p></body></html>".encode())

        def log_message(self, *args) -> None:
            pass

    server = http.server.HTTPServer((parsed.hostname or "127.0.0.1", parsed.port or 80), Handler)
    server.timeout = 1.0
    print(f"Opening Spotify sign-in. If no browser opens, visit:\n{url}\n")
    open_browser(url)
    deadline = time.time() + timeout_s
    try:
        while not result and time.time() < deadline:
            server.handle_request()
    finally:
        server.server_close()
    if "code" not in result:
        raise ToolError(f"Spotify sign-in didn't finish ({result.get('error', 'timed out')}).")
    return result["code"]
