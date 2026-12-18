import base64
import hashlib

import pytest

from jarvis.tools.base import ToolError
from jarvis.tools.spotify import Spotify, pkce_pair, playlist_id

from .fakes import FakeSpotifyAPI, MemoryStore

PC = {"id": "pc1", "name": "DESKTOP", "type": "Computer", "is_active": False, "is_restricted": False}


def make(api: FakeSpotifyAPI, store=None, **kw):
    store = store or MemoryStore(spotify_client_id="cid", spotify_refresh_token="r1")

    def opener(uri):
        api.launched = True
        kw.setdefault("_opened", []).append(uri)

    sp = Spotify(
        playlists={"discover weekly": "https://open.spotify.com/playlist/37i9dQZEVXcABC?si=x", "empty": ""},
        store=store,
        http=api.client(),
        opener=opener,
        sleep=lambda s: None,
        device_wait_s=2,
    )
    return sp, store


def test_pkce_challenge_is_s256_of_verifier():
    verifier, challenge = pkce_pair()
    assert 43 <= len(verifier) <= 128
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    assert challenge == expected


def test_playlist_id_accepts_links_uris_and_ids():
    assert playlist_id("https://open.spotify.com/playlist/37i9dQZEVXcABC?si=123") == "37i9dQZEVXcABC"
    assert playlist_id("spotify:playlist:abc") == "abc"
    assert playlist_id("abc") == "abc"


def test_authorize_url_uses_pkce_and_loopback_redirect():
    sp, _ = make(FakeSpotifyAPI())
    url = sp.authorize_url("chal", "st")
    assert "code_challenge_method=S256" in url and "code_challenge=chal" in url
    assert "redirect_uri=http%3A%2F%2F127.0.0.1%3A8888%2Fcallback" in url
    assert "client_secret" not in url


def test_exchange_code_stores_refresh_token_not_secret():
    api = FakeSpotifyAPI()
    store = MemoryStore(spotify_client_id="cid")
    sp, _ = make(api, store)
    sp.exchange_code("code1", "verifier1")
    assert api.token_forms[0]["code_verifier"] == "verifier1"
    assert "client_secret" not in api.token_forms[0]
    assert store.values["spotify_refresh_token"] == "r2"


def test_not_connected_says_how_to_fix():
    sp, _ = make(FakeSpotifyAPI(), MemoryStore(spotify_client_id="cid"))
    with pytest.raises(ToolError, match="spotify login"):
        sp.now_playing()


def test_play_named_playlist_on_active_device():
    api = FakeSpotifyAPI()
    api.devices = [dict(PC, is_active=True)]
    sp, store = make(api)
    r = sp.play_playlist("gym hits", shuffle=True)
    assert r.ok and r.message == "Playing Gym Hits, shuffled" and not r.news
    shuffle = [c for c in api.calls if c[1] == "/v1/me/player/shuffle"][0]
    assert shuffle[2] == {"state": "true", "device_id": "pc1"}
    play = [c for c in api.calls if c[1] == "/v1/me/player/play"][0]
    assert play[3] == {"context_uri": "spotify:playlist:gym123"}
    assert store.values["spotify_refresh_token"] == "r2"  # rotated token saved


def test_config_playlist_plays_by_id_without_reading_it():
    api = FakeSpotifyAPI()
    api.devices = [dict(PC, is_active=True)]
    sp, _ = make(api)
    sp.play_playlist("discover weekly")
    play = [c for c in api.calls if c[1] == "/v1/me/player/play"][0]
    assert play[3] == {"context_uri": "spotify:playlist:37i9dQZEVXcABC"}
    assert not any(c[1] == "/v1/me/playlists" for c in api.calls)


def test_config_playlist_without_id_explains():
    sp, _ = make(FakeSpotifyAPI())
    with pytest.raises(ToolError, match="no playlist ID"):
        sp.play_playlist("empty")


def test_inactive_pc_gets_playback_transferred():
    api = FakeSpotifyAPI()
    api.devices = [PC]
    sp, _ = make(api)
    sp.play_playlist("chill evening", shuffle=False)
    transfer = [c for c in api.calls if c[0] == "PUT" and c[1] == "/v1/me/player"][0]
    assert transfer[3] == {"device_ids": ["pc1"], "play": False}


def test_no_device_starts_spotify_then_plays():
    api = FakeSpotifyAPI()
    api.devices_after_launch = [PC]
    sp, _ = make(api)
    r = sp.play_playlist("gym hits")
    assert api.launched
    assert r.news and "wasn't open" in r.message
    assert any(c[1] == "/v1/me/player/play" for c in api.calls)


def test_spotify_never_appearing_is_reported():
    api = FakeSpotifyAPI()
    sp, _ = make(api)
    with pytest.raises(ToolError, match="didn't show up"):
        sp.play_playlist("gym hits")


def test_expired_access_token_is_refreshed_once():
    api = FakeSpotifyAPI()
    api.current = {"is_playing": True, "item": {"name": "Song", "artists": [{"name": "A"}, {"name": "B"}]}}
    sp, _ = make(api)
    sp.now_playing()
    api.reject_token = 1
    r = sp.now_playing()
    assert r.message == "Song by A, B" and r.news
    assert len(api.token_forms) == 2


def test_nothing_playing_and_is_playing():
    api = FakeSpotifyAPI()
    sp, _ = make(api)
    assert sp.now_playing().message == "Nothing's playing on Spotify."
    assert sp.is_playing() is False
    api.current = {"is_playing": True, "item": {"name": "x", "artists": []}}
    assert sp.is_playing() is True


def test_unknown_playlist():
    sp, _ = make(FakeSpotifyAPI())
    with pytest.raises(ToolError, match="couldn't find a playlist"):
        sp.play_playlist("polka classics")


def test_change_volume_works_during_an_ad_and_clamps():
    api = FakeSpotifyAPI()
    api.current = {"is_playing": True, "item": None, "device": {"volume_percent": 95}}
    api.devices = [PC]
    sp, _ = make(api)
    assert sp.change_volume(10).message == "Spotify volume 100%"
    put = [c for c in api.calls if c[0] == "PUT" and c[1].endswith("/me/player/volume")][-1]
    assert put[2]["volume_percent"] == "100"


def test_change_volume_says_why_it_cant():
    api = FakeSpotifyAPI()
    api.current = None
    sp, _ = make(api)
    with pytest.raises(ToolError, match="isn't playing"):
        sp.change_volume(-10)
    api.current = {"is_playing": True, "item": None, "device": {"volume_percent": None}}
    with pytest.raises(ToolError, match="doesn't let me"):
        sp.change_volume(-10)
