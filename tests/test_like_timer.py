import pytest

from jarvis.router import fast_path
from jarvis.tools.base import ToolError
from jarvis.tools.sleeptimer import SleepTimer

from .fakes import FakeSpotifyAPI
from .test_spotify import make

PLAYING = {"is_playing": True, "item": {"type": "track", "name": "Song A", "uri": "spotify:track:abc", "artists": []}}


def test_like_current_saves_to_library():
    api = FakeSpotifyAPI()
    api.current = PLAYING
    sp, _ = make(api)
    assert sp.like_current().message == "Liked Song A."
    assert ("PUT", "/v1/me/library", {"uris": "spotify:track:abc"}, None) in api.calls


def test_add_current_to_playlist():
    api = FakeSpotifyAPI()
    api.current = PLAYING
    sp, _ = make(api)
    assert sp.add_current_to_playlist("gym hits").message == "Added Song A to Gym Hits."
    assert ("POST", "/v1/playlists/gym123/items", {}, {"uris": ["spotify:track:abc"]}) in api.calls


def test_like_with_nothing_playing():
    api = FakeSpotifyAPI()
    sp, _ = make(api)
    with pytest.raises(ToolError, match="No song"):
        sp.like_current()


class FakeTimer:
    def __init__(self, seconds, fn):
        self.seconds, self.fn, self.cancelled = seconds, fn, False

    def cancel(self):
        self.cancelled = True


def timer():
    paused, made, now = [], [], [0.0]

    def start(seconds, fn):
        t = FakeTimer(seconds, fn)
        made.append(t)
        return t

    return SleepTimer(lambda: paused.append(1), clock=lambda: now[0], start=start), paused, made, now


def test_sleep_timer_set_status_fire_cancel():
    t, paused, made, now = timer()
    assert "30 minutes" in t("set", 30).message
    now[0] = 600
    assert "20 minutes" in t("status").message
    made[0].fn()
    assert paused == [1] and "No sleep timer" in t("status").message
    t("set", 5)
    t("set", 10)
    assert made[1].cancelled and not made[2].cancelled
    assert "cancelled" in t("cancel").message and made[2].cancelled


def test_sleep_timer_rejects_silly_times():
    t, *_ = timer()
    for bad in (0, -5, 13 * 60):
        with pytest.raises(ToolError):
            t("set", bad)


@pytest.mark.parametrize("text,args", [
    ("stop the music in 30 minutes", {"action": "set", "minutes": 30.0}),
    ("pause the music in an hour", {"action": "set", "minutes": 60.0}),
    ("sleep timer for 45 minutes", {"action": "set", "minutes": 45.0}),
    ("stop the music in half an hour", {"action": "set", "minutes": 30.0}),
    ("cancel the sleep timer", {"action": "cancel", "minutes": 0}),
])
def test_timer_fast_path(text, args):
    c = fast_path(text)
    assert c and c.name == "sleep_timer" and c.args == args


def test_like_fast_path():
    c = fast_path("like this song")
    assert c and c.name == "like_song" and c.args == {"playlist": ""}


def test_timer_wording():
    t, *_ = timer()
    assert t("set", 60).message == "The music will stop in 1 hour."
    assert t("set", 1).message == "The music will stop in 1 minute."


def test_replaced_timer_firing_late_does_nothing():
    t, paused, made, _ = timer()
    t("set", 5)
    t("set", 10)
    made[0].fn()  # the old one fires anyway
    assert paused == []
    made[1].fn()
    assert paused == [1]


def test_timer_remaining_and_liked_lookup():
    t, _, made, now = timer()
    assert t.remaining_s() is None
    t("set", 10)
    now[0] = 120
    assert t.remaining_s() == 480


def test_is_liked_is_remembered_and_like_updates_it():
    api = FakeSpotifyAPI()
    api.current = PLAYING
    sp, _ = make(api)
    assert sp.is_liked("spotify:track:abc") is None  # the fake API doesn't know the endpoint
    sp.like_current()
    assert sp.is_liked("spotify:track:abc") is True
    assert sp.player()["uri"] == "spotify:track:abc"


def test_liked_lookup_backs_off_after_a_failure():
    api = FakeSpotifyAPI()
    sp, _ = make(api)
    assert sp.is_liked("spotify:track:a") is None
    n = len(api.calls)
    assert sp.is_liked("spotify:track:b") is None
    assert len(api.calls) == n  # no second request while backing off
