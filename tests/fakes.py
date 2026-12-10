"""Stand-ins for Credential Manager, Voicemeeter and the Spotify API."""

from __future__ import annotations

import json

import httpx


class MemoryStore:
    def __init__(self, **values: str):
        self.values = dict(values)

    def get(self, name):
        return self.values.get(name)

    def put(self, name, value):
        self.values[name] = value

    def delete(self, name):
        self.values.pop(name, None)


class FakeMixer:
    def __init__(self):
        self.values: dict[str, float] = {}
        self.log: list[tuple[str, float]] = []

    def get(self, param):
        return self.values.get(param, 0.0)

    def set(self, param, value):
        self.values[param] = value
        self.log.append((param, value))


class FakeSpotifyAPI:
    """Just enough of accounts.spotify.com and api.spotify.com for the tests."""

    def __init__(self):
        self.devices: list[dict] = []
        self.calls: list[tuple[str, str, dict, object]] = []
        self.token_forms: list[dict] = []
        self.current: dict | None = None
        self.playlists = [{"name": "Gym Hits", "id": "gym123"}, {"name": "Chill Evening", "id": "chill456"}]
        self.reject_token = 0  # number of 401s to return before accepting
        self.devices_after_launch: list[dict] | None = None
        self.launched = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        if url.host == "accounts.spotify.com":
            form = dict(httpx.QueryParams(request.content.decode()))
            self.token_forms.append(form)
            return httpx.Response(
                200, json={"access_token": f"tok{len(self.token_forms)}", "expires_in": 3600, "refresh_token": "r2"}
            )
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, url.path, dict(url.params), body))
        if self.reject_token > 0:
            self.reject_token -= 1
            return httpx.Response(401, json={"error": {"status": 401, "message": "expired"}})
        path = url.path.removeprefix("/v1")
        if path == "/me/player/devices":
            if self.launched and self.devices_after_launch is not None:
                self.devices = self.devices_after_launch
            return httpx.Response(200, json={"devices": self.devices})
        if path == "/me/player/currently-playing":
            if self.current is None:
                return httpx.Response(204)
            return httpx.Response(200, json=self.current)
        if path == "/me/player" and request.method == "GET":
            if self.current is None:
                return httpx.Response(204)
            return httpx.Response(200, json=self.current)
        if path == "/me/playlists":
            return httpx.Response(200, json={"items": self.playlists, "next": None})
        if path in ("/me/player", "/me/player/shuffle", "/me/player/play"):
            if not self.devices:
                return httpx.Response(404, json={"error": {"status": 404, "reason": "NO_ACTIVE_DEVICE"}})
            return httpx.Response(204)
        return httpx.Response(404, json={"error": {"status": 404, "message": "not faked"}})

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))
