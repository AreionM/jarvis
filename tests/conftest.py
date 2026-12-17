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
