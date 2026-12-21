import pytest

from jarvis.tools.base import ToolError
from jarvis.tools.browsermedia import BrowserMedia, card, is_browser, pick_session

SPOTIFY = {"app": "Spotify.exe", "title": "Song", "status": 4}
TAB = {"app": "chrome.exe", "title": "Lofi beats", "artist": "Chill Channel", "status": 4,
       "position_ms": 5000.0, "duration_ms": 200000.0}
OPERA = {"app": "OperaSoftware.OperaGXWebBrowser.1716221046", "title": "Show", "status": 5}


def test_browser_detection():
    assert is_browser("OperaSoftware.OperaGXWebBrowser.123") and is_browser("MSEdge") and is_browser("Brave")
    assert not is_browser("Spotify.exe") and not is_browser("")


def test_pick_prefers_the_playing_tab_and_ignores_other_apps():
    assert pick_session([SPOTIFY, OPERA, TAB]) is TAB
    assert pick_session([SPOTIFY, OPERA]) is OPERA
    assert pick_session([SPOTIFY]) is None
    assert pick_session([{"app": "chrome.exe", "title": "", "status": 4}]) is None


def test_card_shape():
    c = card(TAB, "YouTube")
    assert c["title"] == "Lofi beats" and c["artist"] == "Chill Channel" and c["is_playing"]
    assert c["progress_ms"] == 5000 and c["duration_ms"] == 200000
    assert c["source"] == "browser" and c["source_label"] == "YOUTUBE" and c["source_app"] == "CHROME"


class Vol:
    def __init__(self, v):
        self.v, self.SimpleAudioVolume = v, self

    def GetMasterVolume(self):
        return self.v

    def SetMasterVolume(self, v, ctx):
        self.v = v


def test_snapshot_and_volume(monkeypatch):
    monkeypatch.setattr("sys.platform", "win32")
    vols = [Vol(0.4), Vol(0.6)]
    b = BrowserMedia(sessions=lambda: [SPOTIFY, TAB], volume_sessions=lambda: vols)
    snap = b.snapshot()
    assert snap["title"] == "Lofi beats" and snap["volume_pct"] == 60
    assert b.set_volume(150) == 100 and all(v.v == 1.0 for v in vols)
    quiet = BrowserMedia(sessions=lambda: [], volume_sessions=lambda: [])
    assert quiet.snapshot() is None
    with pytest.raises(ToolError):
        quiet.set_volume(50)


def test_snapshot_never_raises(monkeypatch):
    monkeypatch.setattr("sys.platform", "win32")

    def boom():
        raise RuntimeError("winrt down")

    assert BrowserMedia(sessions=boom).snapshot() is None


def test_card_carries_the_thumbnail():
    assert card({**TAB, "art": "data:image/png;base64,AAAA"}, "YouTube")["art_url"] == "data:image/png;base64,AAAA"
    assert card(TAB, "YouTube")["art_url"] is None


from jarvis.tools.browsermedia import page_title, reconcile  # noqa: E402


def test_page_title_reads_youtube_windows_only():
    assert page_title("My Viewer Sent Me A Hitman Contract - YouTube - Opera") == "My Viewer Sent Me A Hitman Contract"
    assert page_title("lofi beats - YouTube Music - Google Chrome") == "lofi beats"
    assert page_title("Inbox - Gmail - Opera") is None
    assert page_title("(17) A video - YouTube - Opera") == "A video"


def test_reconcile_trusts_the_window_when_the_media_controls_are_stale():
    stale = {**TAB, "title": "The Quest to land on the Moon (KSP)", "artist": "DougDougDoug", "art": "data:x"}
    fixed = reconcile(stale, ["Hitman Contract - YouTube - Opera", "Other - Gmail - Opera"])
    assert fixed["title"] == "Hitman Contract" and fixed["artist"] == "" and fixed["art"] is None
    # the controls already match a window: leave them
    assert reconcile(stale, ["The Quest to land on the Moon (KSP) - YouTube - Opera"]) is stale
    # a paused session is left alone
    assert reconcile({**stale, "status": 5}, ["Hitman Contract - YouTube - Opera"])["title"] == stale["title"]
    # no YouTube window, or several different ones: can't tell, leave them
    assert reconcile(stale, ["Inbox - Gmail - Opera"]) is stale
    assert reconcile(stale, ["A - YouTube - Opera", "B - YouTube - Opera"]) is stale
