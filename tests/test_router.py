import pytest

from jarvis.evalset import CASES, judge, run_eval
from jarvis.router import Call, clean, fast_path, strip_wake


def test_clean_strips_wake_word_and_politeness():
    assert clean("Hey Jarvis, skip this song please.") == "skip this song"
    assert clean("Jarvis: turn it UP!") == "turn it up"


@pytest.mark.parametrize(
    "text, call",
    [
        ("Skip.", Call("media", {"action": "next"})),
        ("next track", Call("media", {"action": "next"})),
        ("go back", Call("media", {"action": "previous"})),
        ("pause", Call("media", {"action": "pause"})),
        ("stop the music", Call("media", {"action": "pause"})),
        ("resume", Call("media", {"action": "play"})),
        ("turn it down", Call("set_volume", {"target": "pc_audio", "mode": "change", "db": -3.0})),
        ("music up a lot", Call("set_volume", {"target": "music", "mode": "change", "db": 10.0})),
        ("turn up the game a little", Call("set_volume", {"target": "pc_audio", "mode": "change", "db": 1.5})),
        ("make the music quieter", Call("set_volume", {"target": "music", "mode": "change", "db": -3.0})),
        ("louder", Call("set_volume", {"target": "pc_audio", "mode": "change", "db": 3.0})),
        ("mute me", Call("mute", {"target": "mic", "on": True})),
        ("unmute the music", Call("mute", {"target": "music", "on": False})),
        ("headphones", Call("output", {"where": "headphones"})),
        ("put it on the speakers", Call("output", {"where": "speakers"})),
        ("switch to both", Call("output", {"where": "both"})),
        ("what's playing", Call("now_playing", {})),
        ("play my liked songs", Call("play_my_music", {"source": "liked", "shuffle": True})),
        ("shuffle my likes", Call("play_my_music", {"source": "liked", "shuffle": True})),
        ("go to sleep", Call("assistant", {"action": "sleep"})),
        ("wake up", Call("assistant", {"action": "wake"})),
        ("quiet mode", Call("assistant", {"action": "quiet"})),
        ("talk to me", Call("assistant", {"action": "talkative"})),
    ],
)
def test_fast_path(text, call):
    assert fast_path(text) == call


@pytest.mark.parametrize(
    "text",
    ["launch helldivers", "play discover weekly", "play j cole", "play songs like my liked songs", "skip this and turn it up", "stop listening to my mic",
     "mute discord for a bit", "", "um"],
)
def test_anything_more_goes_to_claude(text):
    assert fast_path(text) is None


def test_eval_set_shape():
    assert len(CASES) == 20
    assert sum(c.loose for c in CASES) == 10


def test_every_fast_path_eval_case_passes():
    passed, total = run_eval(None, out=lambda *_: None)
    assert total >= 8 and passed == total


def test_judge():
    case = CASES[0]
    assert judge(case, [Call("media", {"action": "next"})])
    assert not judge(case, [Call("media", {"action": "pause"})])
    assert not judge(case, [])


@pytest.mark.parametrize("heard, left", [
    ("Jarvis, play music.", "play music."),
    ("Hey Jarvis.", ""),
    ("Jarvis", ""),
    ("okay jarvis pause the music", "pause the music"),
    ("Jarvis. Hey Jarvis, pause", "pause"),
    ("  hey, Jarvis! skip", "skip"),
    ("Play Jarvis mix", "Play Jarvis mix"),  # only a leading wake word goes
    ("Jarvises", "Jarvises"),
    ("turn it down", "turn it down"),
])
def test_strip_wake(heard, left):
    assert strip_wake(heard) == left


@pytest.mark.parametrize("text, call", [
    ("Just play my Spotify.", Call("media", {"action": "play"})),
    ("Just pause the music.", Call("media", {"action": "pause"})),
    ("can you skip this song", Call("media", {"action": "next"})),
    ("go ahead and mute my mic for me", Call("mute", {"target": "mic", "on": True})),
    ("start the music", Call("media", {"action": "play"})),
])
def test_casual_phrasings_take_the_fast_path(text, call):
    assert fast_path(text) == call


def test_play_something_specific_is_not_plain_resume():
    assert fast_path("play some Daft Punk") is None
    assert fast_path("just play Discover Weekly") is None


def test_start_spotify_is_not_the_play_key():
    assert fast_path("start spotify") is None
    assert fast_path("can you start spotify") is None


@pytest.mark.parametrize(
    "text, action",
    [
        ("show the tile", "show"),
        ("bring up the widget", "show"),
        ("hide the tile", "hide"),
        ("close the widget", "hide"),
        ("make the tile bigger", "larger"),
        ("make the widget a bit smaller", "smaller"),
        ("shrink the tile", "smaller"),
        ("tile larger", "larger"),
        ("make the tile compact", "compact"),
        ("switch the tile to a pill", "pill"),
        ("tile to mini pill", "mini_pill"),
        ("set the widget to full size", "full"),
        ("put the tile as a banner at the bottom", "banner_bottom"),
        ("tile to banner", "banner_top"),
        ("compact tile", "compact"),
        ("banner mode", "banner_top"),
        ("dock the tile on the left", "side_left"),
        ("move the widget to the right side", "side_right"),
        ("tile to the left", "side_left"),
        ("dock right", "side_right"),
        ("switch to mini pill mode", "mini_pill"),
        ("Hey Jarvis, make the tile a pill please.", "pill"),
    ],
)
def test_tile_commands(text, action):
    assert fast_path(text) == Call("tile", {"action": action})


@pytest.mark.parametrize("text", ["close discord", "make it bigger", "show me my playlists", "hide", "show the overlay"])
def test_tile_words_are_needed(text):
    call = fast_path(text)
    assert call is None or call.name != "tile"


def test_steam_downloads_fast_path():
    for t in ("what's downloading", "is anything downloading", "how's my download going"):
        c = fast_path(t)
        assert c and c.name == "steam_info" and c.args["action"] == "downloads", t
