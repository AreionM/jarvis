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


@pytest.fixture(autouse=True)
def default_state_files_in_tmp(monkeypatch, tmp_path):
    """Objects built with their default file (ducking, question history) get one in the test's
    own folder instead of state/."""
    from jarvis import commandlog, ducking, history

    monkeypatch.setattr(ducking.Ducker.__init__, "__defaults__", (tmp_path / "duck.json",))
    monkeypatch.setattr(commandlog.CommandLog.__init__, "__defaults__", (tmp_path / "commands.jsonl",))
    monkeypatch.setattr(history.History.__init__, "__defaults__", (None, tmp_path / "history.json"))


@pytest.fixture(autouse=True)
def no_writes_to_real_state(request):
    """A test must not create or change files in the repo's own state/ or the command log in
    logs/ (on the PC that is the user's real memory, history, voice choice and command log).
    Use tmp_path."""
    from jarvis.config import PROJECT_ROOT

    def snapshot() -> dict:
        files = list((PROJECT_ROOT / "state").rglob("*")) + [PROJECT_ROOT / "logs" / "commands.jsonl"]
        return {str(p): (p.stat().st_mtime_ns, p.stat().st_size) for p in files if p.is_file()}

    before = snapshot()
    yield
    after = snapshot()
    changed = sorted(k for k in after if before.get(k) != after[k])
    assert not changed, f"{request.node.nodeid} wrote to the real state folder: {changed}"
