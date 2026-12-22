import pytest

from jarvis.musicsource import MusicSources
from jarvis.router import fast_path
from jarvis.tools.base import ToolError


class Spot:
    def __init__(self):
        self.song = None

    def __call__(self):
        return self.song


class Browser:
    def __init__(self):
        self.song = None
        self.sent = []
        self.vol = None

    def snapshot(self):
        return self.song

    def control(self, action):
        self.sent.append(action)

    def set_volume(self, p):
        self.vol = p
        return p


def song(title, playing, **kw):
    label = kw.pop("label", "SPOTIFY")
    extra = {"source": "browser"} if label != "SPOTIFY" else {}
    return {"title": title, "artist": "A", "is_playing": playing, "source_label": label, **extra, **kw}


def setup():
    t = [0.0]
    sp, br = Spot(), Browser()
    m = MusicSources(sp, br, clock=lambda: t[0])
    return m, sp, br, t


def test_shows_the_source_that_started_most_recently():
    m, sp, br, t = setup()
    sp.song = song("S", True)
    assert m.update()["source"] == "spotify"
    t[0] = 10
    br.song = song("Y", True, label="YOUTUBE")
    assert m.update()["source"] == "browser"
    t[0] = 20
    sp.song = song("S", False)  # Spotify paused, YouTube keeps playing
    assert m.update()["source"] == "browser"


def test_a_paused_source_stays_shown_until_another_starts():
    m, sp, br, t = setup()
    sp.song = song("S", True)
    m.update()
    sp.song = song("S", False)
    br.song = song("Y", False, label="YOUTUBE")  # present but paused: Spotify (last shown) stays
    t[0] = 5
    assert m.update()["source"] == "spotify"
    br.song = song("Y", True, label="YOUTUBE")
    t[0] = 6
    assert m.update()["source"] == "browser"


def test_a_pick_holds_until_a_source_starts_again():
    m, sp, br, t = setup()
    sp.song = song("S", True)
    br.song = song("Y", False, label="YOUTUBE")
    m.update()
    m.set_pick("browser")
    t[0] = 3
    card = m.update()
    assert card["source"] == "browser" and card["pick"] == "browser"
    sp.song = song("S", False)
    t[0] = 4
    assert m.update()["source"] == "browser"  # still held
    sp.song = song("S2", True)  # Spotify starts again: back to automatic
    t[0] = 5
    card = m.update()
    assert card["source"] == "spotify" and card["pick"] == "auto"


def test_a_closed_source_drops_out_and_sources_list_for_the_menu():
    m, sp, br, t = setup()
    sp.song = song("S", True)
    br.song = song("Y", False, label="YOUTUBE")
    card = m.update()
    assert [s["id"] for s in card["sources"]] == ["spotify", "browser"]
    m.set_pick("browser")
    br.song = None
    t[0] = 5
    card = m.update()
    assert card["source"] == "spotify" and [s["id"] for s in card["sources"]] == ["spotify"]
    sp.song = None
    t[0] = 6
    assert m.update() is None


def test_commands_go_to_the_shown_source():
    m, sp, br, t = setup()
    sent = []
    sp.song = song("S", True)
    m.update()
    m.control("pause", sent.append)
    assert sent == ["pause"] and br.sent == []
    t[0] = 10
    br.song = song("Y", True, label="YOUTUBE")
    m.update()
    m.control("next", sent.append)
    m.set_volume(40, lambda p: sent.append(("vol", p)))
    assert br.sent == ["next"] and br.vol == 40 and sent == ["pause"]


def test_bad_pick():
    m, *_ = setup()
    with pytest.raises(ToolError):
        m.set_pick("radio")


@pytest.mark.parametrize("text,src", [("switch to youtube", "youtube"), ("show spotify", "spotify"),
                                      ("use the browser", "browser"), ("show auto", "auto")])
def test_fast_path(text, src):
    c = fast_path(text)
    assert c and c.name == "music_source" and c.args == {"source": src}


def test_toolbox_media_and_volume_follow_the_shown_source():
    from jarvis.config import DEFAULT_CONFIG_PATH, load_config
    from jarvis.tools import Toolbox
    from jarvis.tools.media import Media

    keys = []
    sp, br = Spot(), Browser()
    br.volume = lambda fresh=False: 50
    cfg = load_config(DEFAULT_CONFIG_PATH)
    box = Toolbox(cfg, media=Media(send=keys.append), browser=br, music=MusicSources(sp, br))
    br.song = song("Y", True, label="YOUTUBE")
    assert box.run("media", {"action": "next"}).ok
    assert br.sent == ["next"] and keys == []
    assert box.run("music_volume", {"mode": "change", "amount": 10}).message == "Browser volume 60%"
    assert box.run("now_playing").message == "Y by A on YOUTUBE"
    assert box.run("music_source", {"source": "spotify"}).ok and box.music.pick == "spotify"
    br.song = None  # the tab closes: Spotify (or nothing) again
    box.run("media", {"action": "next"})
    assert keys  # the media key went to Windows as before


def test_pick_survives_its_own_source_resuming_and_fast_check_skips_spotify():
    m, sp, br, t = setup()
    sp.song = song("S", False)
    br.song = song("Y", False, label="YOUTUBE")
    m.update()
    m.set_pick("browser")
    br.song = song("Y", True, label="YOUTUBE")  # the picked source itself starts: pick stays
    t[0] = 2
    assert m.update()["pick"] == "browser"
    # no browser media at all: a command never waits on Spotify
    calls = []
    m2 = MusicSources(lambda: calls.append(1), Browser(), clock=lambda: 100.0)
    assert m2.shown_fast() == "spotify" and calls == []
