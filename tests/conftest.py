"""Safety net: no test may open anything on the real PC (games, apps, browser)."""

import os
import webbrowser

import pytest


@pytest.fixture(autouse=True)
def _no_real_side_effects(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError(f"A test tried to open something for real: {args}")

    if hasattr(os, "startfile"):
        monkeypatch.setattr(os, "startfile", refuse)
    monkeypatch.setattr(webbrowser, "open", refuse)


@pytest.fixture(autouse=True)
def no_real_browser_media(monkeypatch):
    """Tests must never read the media sessions or mixer of the PC they run on."""
    from jarvis.tools import browsermedia

    real_init = browsermedia.BrowserMedia.__init__

    def init(self, label="YouTube", sessions=None, volume_sessions=None, **kw):
        real_init(self, label, sessions or (lambda: []), volume_sessions or (lambda: []), **kw)

    monkeypatch.setattr(browsermedia.BrowserMedia, "__init__", init)
