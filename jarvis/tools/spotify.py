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
import secrets
import time
import urllib.parse
import webbrowser
from typing import Any, Callable, Protocol

import httpx

from ..fuzzy import best_match
from .base import Result, ToolError
from .steam import default_opener

log = logging.getLogger(__name__)

AUTH_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
API = "https://api.spotify.com/v1"
SCOPES = "user-modify-playback-state user-read-playback-state playlist-read-private"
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

    def _token(self) -> str:
        if self._access_token and time.time() < self._expires_at:
            return self._access_token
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
        self._check(
            self._call("PUT", "/me/player/shuffle", params={"state": str(shuffle).lower(), "device_id": device_id})
        )
        body = {"context_uri": f"spotify:playlist:{pid}"}
        try:
            self._check(self._call("PUT", "/me/player/play", params={"device_id": device_id}, json=body))
        except _NoDevice:
            raise ToolError("Spotify lost its device. Try again.") from None
        if started:
            return Result.done(f"Spotify wasn't open, so I started it. Playing {title}.", news=True, playlist=pid)
        return Result.done(f"Playing {title}" + (", shuffled" if shuffle else ""), playlist=pid)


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
            if q.get("state", [""])[0] != state:
                result["error"] = "state mismatch"
            elif "error" in q:
                result["error"] = q["error"][0]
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
