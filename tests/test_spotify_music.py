"""Search, liked songs, top lists and history (no real Spotify needed)."""

import pytest

from jarvis.tools.base import ToolError
from jarvis.tools.spotify import SCOPES, Spotify

from .fakes import FakeSpotifyAPI, MemoryStore, artist, track

ACTIVE = {"id": "pc1", "name": "DESKTOP", "type": "Computer", "is_active": True, "is_restricted": False}


def make(api: FakeSpotifyAPI) -> Spotify:
    api.devices = api.devices or [ACTIVE]
    sp = Spotify(
        playlists={},
        store=MemoryStore(spotify_client_id="cid", spotify_refresh_token="r1"),
        http=api.client(),
        opener=lambda uri: setattr(api, "launched", True),
        sleep=lambda s: None,
        device_wait_s=2,
    )
    sp._shuffle = lambda items: items.reverse()  # predictable "shuffle"
    return sp


def calls(api, path):
    return [c for c in api.calls if c[1] == "/v1" + path]


def test_scopes_cover_library_and_history():
    for scope in ("user-library-read", "user-top-read", "user-read-recently-played", "playlist-read-private"):
        assert scope in SCOPES.split()


def test_search_prefers_spotifys_best_match():
    api = FakeSpotifyAPI()
    api.search_results = {
        "best_match": {"items": [artist("J. Cole")]},
        "tracks": {"items": [track("Cole World", "Someone Else")]},
        "artists": {"items": [artist("J. Cole")]},
    }
    hit = make(api).search("j cole")
    assert hit == {"type": "artist", "uri": "spotify:artist:j.cole", "name": "J. Cole", "by": ""}
    params = calls(api, "/search")[0][2]
    assert params["q"] == "j cole" and params["best_match"] == "true"
    assert params["type"] == "track,artist,album,playlist"
    assert int(params["limit"]) <= 10  # Spotify's cap since February 2026


def test_search_falls_back_to_first_result_of_the_asked_kind():
    api = FakeSpotifyAPI()
    api.search_results = {"best_match": {"items": [artist("Drake")]}, "tracks": {"items": [None, track("Nice for What", "Drake")]}}
    hit = make(api).search("nice for what", "track")
    assert hit["type"] == "track" and hit["name"] == "Nice for What" and hit["by"] == "Drake"
    assert calls(api, "/search")[0][2]["type"] == "track"


def test_search_nothing_found_is_spoken():
    api = FakeSpotifyAPI()
    api.search_results = {"tracks": {"items": []}}
    with pytest.raises(ToolError, match="couldn't find zzz on Spotify"):
        make(api).search("zzz")


def test_search_rejects_unknown_kind():
    with pytest.raises(ToolError):
        make(FakeSpotifyAPI()).search("x", "podcast")


def test_play_a_song_plays_just_that_track_and_says_what_it_picked():
    api = FakeSpotifyAPI()
    api.search_results = {"best_match": {"items": [track("No Role Modelz", "J. Cole", "spotify:track:nrm")]}}
    r = make(api).play_music("no role models")
    assert r.ok and r.news and r.message == "Playing No Role Modelz by J. Cole"
    assert calls(api, "/me/player/play")[0][3] == {"uris": ["spotify:track:nrm"]}
    assert calls(api, "/me/player/shuffle")[0][2]["state"] == "false"


def test_play_an_artist_uses_their_context_with_shuffle():
    api = FakeSpotifyAPI()
    api.search_results = {"best_match": {"items": [artist("Kendrick Lamar")]}}
    r = make(api).play_music("kendrick", "artist", shuffle=True)
    assert r.message == "Playing Kendrick Lamar"
    assert calls(api, "/me/player/play")[0][3] == {"context_uri": "spotify:artist:kendricklamar"}
    assert calls(api, "/me/player/shuffle")[0][2]["state"] == "true"


def test_queue_a_song():
    api = FakeSpotifyAPI()
    api.search_results = {"best_match": {"items": [track("Middle Child", "J. Cole", "spotify:track:mc")]}}
    r = make(api).play_music("middle child", queue=True)
    assert r.message == "Added Middle Child by J. Cole to the queue"
    assert calls(api, "/me/player/queue")[0][2] == {"uri": "spotify:track:mc", "device_id": "pc1"}
    assert not calls(api, "/me/player/play")


def test_queue_only_takes_songs():
    api = FakeSpotifyAPI()
    api.search_results = {"best_match": {"items": [artist("J. Cole")]}}
    with pytest.raises(ToolError, match="single songs"):
        make(api).play_music("j cole", queue=True)


def test_play_music_starts_spotify_when_closed():
    api = FakeSpotifyAPI()
    api.devices = []
    api.devices_after_launch = [dict(ACTIVE, is_active=False)]
    api.search_results = {"best_match": {"items": [track("Love Yourz", "J. Cole")]}}
    sp = make(api)
    api.devices = []
    r = sp.play_music("love yours")
    assert api.launched and r.message.startswith("Spotify wasn't open, so I started it. Playing Love Yourz")


def test_play_liked_songs_reads_every_page_and_shuffles_itself():
    api = FakeSpotifyAPI()
    api.liked = [track(f"Song {i}", "A", f"spotify:track:{i}") for i in range(120)]
    r = make(api).play_my_music("liked", shuffle=True)
    assert r.ok and r.message == "Playing your liked songs" and not r.news
    assert len(calls(api, "/me/tracks")) == 3
    body = calls(api, "/me/player/play")[0][3]
    assert len(body["uris"]) == 100  # Spotify's cap on one play request
    assert body["uris"][0] == "spotify:track:119"  # our reversed "shuffle" applied
    assert calls(api, "/me/player/shuffle")[0][2]["state"] == "false"


def test_play_top_and_recent_drop_duplicates():
    api = FakeSpotifyAPI()
    api.recent = [track("A", "X", "spotify:track:a"), track("A", "X", "spotify:track:a"), track("B", "Y", "spotify:track:b")]
    api.top_tracks = [track("C", "Z", "spotify:track:c")]
    sp = make(api)
    sp.play_my_music("recent", shuffle=False)
    assert calls(api, "/me/player/play")[-1][3] == {"uris": ["spotify:track:a", "spotify:track:b"]}
    r = sp.play_my_music("top", shuffle=False)
    assert r.message == "Playing your top songs this month"
    assert calls(api, "/me/top/tracks")[0][2]["time_range"] == "short_term"


def test_play_my_music_with_nothing_there():
    with pytest.raises(ToolError, match="couldn't find any of your liked songs"):
        make(FakeSpotifyAPI()).play_my_music("liked")


def test_listening_summaries():
    api = FakeSpotifyAPI()
    api.recent = [track("Wet Dreamz", "J. Cole"), track("Wet Dreamz", "J. Cole"), track("HUMBLE.", "Kendrick Lamar")]
    api.top_artists = [artist("J. Cole"), artist("Kendrick Lamar"), artist("Drake")]
    api.top_tracks = [track("Crooked Smile", "J. Cole")]
    sp = make(api)
    assert sp.listening("recent").message == "Recently you played Wet Dreamz by J. Cole and HUMBLE. by Kendrick Lamar."
    r = sp.listening("top_artists", "all_time")
    assert r.news and r.message == "Your top artists of all time are J. Cole, Kendrick Lamar and Drake."
    assert calls(api, "/me/top/artists")[0][2]["time_range"] == "long_term"
    assert sp.listening("top_tracks", "half_year").message == (
        "Your top songs over the last six months are Crooked Smile by J. Cole."
    )


def test_listening_with_no_history():
    sp = make(FakeSpotifyAPI())
    assert "don't see anything" in sp.listening("recent").message
    with pytest.raises(ToolError):
        sp.listening("top_artists", "decade")


def test_old_sign_in_without_new_permissions_says_to_log_in_again():
    api = FakeSpotifyAPI()
    api.missing_scope = True
    with pytest.raises(ToolError, match="spotify login"):
        make(api).play_my_music("liked")


def test_exact_title_and_artist_beats_spotifys_pick():
    api = FakeSpotifyAPI()
    jay = track("Dead Presidents II", "JAY-Z", "spotify:track:dp2")
    cole = track("Dead Presidents", "J. Cole", "spotify:track:dp")
    api.search_results = {"best_match": {"items": [jay]}, "tracks": {"items": [jay, cole]}}
    hit = make(api).search("dead presidents j cole", "track")
    assert hit["uri"] == "spotify:track:dp" and hit["by"] == "J. Cole"


def test_exact_title_alone_beats_spotifys_pick():
    api = FakeSpotifyAPI()
    api.search_results = {
        "best_match": {"items": [track("Middle Child (Remix)", "X")]},
        "tracks": {"items": [track("Middle Child (Remix)", "X"), track("MIDDLE CHILD", "J. Cole", "spotify:track:mc")]},
    }
    assert make(api).search("middle child")["uri"] == "spotify:track:mc"


def test_spotifys_pick_kept_when_nothing_matches_exactly():
    api = FakeSpotifyAPI()
    api.search_results = {"best_match": {"items": [artist("J. Cole")]}, "tracks": {"items": [track("Cole World", "Y")]}}
    assert make(api).search("jay cole")["name"] == "J. Cole"
