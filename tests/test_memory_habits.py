import json
from datetime import datetime

import pytest

from jarvis.habits import Habits, period
from jarvis.memory import MAX_FACTS, Memory
from jarvis.router import fast_path
from jarvis.tools.base import ToolError


def mem(tmp_path):
    return Memory(tmp_path / "memory.json")


def test_remember_list_forget_and_persist(tmp_path):
    m = mem(tmp_path)
    assert m.remember("my wifi is Hive.").message == "OK, I'll remember that."
    assert m.remember("my wifi is hive").message == "I already know that."
    m.remember("Aaron's sister is called Sam")
    assert "wifi is Hive" in m.describe().message
    assert mem(tmp_path).facts() == ["my wifi is Hive", "Aaron's sister is called Sam"]  # saved to disk
    m.remember("the garage code is 1234")
    assert "Forgot: my wifi is Hive" in m.forget("forget my wifi".replace("forget ", "")).message
    m.remember("the router is in the loft")
    assert "Forgot: the router" in m.forget("my router").message
    with pytest.raises(ToolError):
        m.forget("quantum physics")


def test_limits_and_relevance(tmp_path):
    m = mem(tmp_path)
    with pytest.raises(ToolError):
        m.remember("x" * 300)
    for i in range(MAX_FACTS):
        m.remember(f"fact number {i} about topic{i}")
    with pytest.raises(ToolError, match="full"):
        m.remember("one more")
    assert m.relevant("tell me about topic7") == ["fact number 7 about topic7"]
    assert m.relevant("skip") == []  # nothing private goes along with an unrelated command
    assert m.relevant("zzz nothing") == []


def log(tmp_path, rows):
    p = tmp_path / "commands.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n")
    return p


def entry(ts, tool, name, ok=True):
    return {"ts": ts, "tools": [{"tool": tool, "args": {"name": name}, "ok": ok}]}


def test_usual_playlist_prefers_this_time_of_day(tmp_path):
    p = log(tmp_path, [
        entry("2026-12-18T09:00:00-06:00", "play_playlist", "Morning Mix"),
        entry("2026-12-19T21:00:00-06:00", "play_playlist", "Chill"),
        entry("2026-12-20T22:00:00-06:00", "play_playlist", "Chill"),
        entry("2026-12-20T09:30:00-06:00", "play_playlist", "Morning Mix"),
        entry("2026-12-20T21:00:00-06:00", "play_playlist", "Failed One", ok=False),
    ])
    assert Habits(p, now=lambda: datetime(2026, 12, 21, 9, 0)).usual_playlist() == "morning mix"
    assert Habits(p, now=lambda: datetime(2026, 12, 21, 21, 0)).usual_playlist() == "chill"
    with pytest.raises(ToolError):
        Habits(tmp_path / "none.jsonl").usual_playlist()
    assert period(3) == "night" and period(13) == "afternoon"


def test_last_game(tmp_path):
    p = log(tmp_path, [entry("2026-12-18T09:00:00-06:00", "launch_game", "Helldivers 2"),
                       entry("2026-12-19T09:00:00-06:00", "launch_game", "Deep Rock Galactic")])
    assert Habits(p).last_game() == "Deep Rock Galactic"
    with pytest.raises(ToolError):
        Habits(tmp_path / "none.jsonl").last_game()


@pytest.mark.parametrize("text,name,args", [
    ("play my usual", "habit", {"action": "play_usual"}),
    ("launch what I played last", "habit", {"action": "launch_last"}),
    ("what do you remember", "remember", {"action": "list", "text": ""}),
    ("remember that my wifi is Hive", "remember", {"action": "remember", "text": "my wifi is hive"}),
    ("forget my wifi", "remember", {"action": "forget", "text": "my wifi"}),
])
def test_fast_paths(text, name, args):
    c = fast_path(text)
    assert c and c.name == name and c.args == args


def test_forget_it_is_not_a_command():
    assert fast_path("forget it") is None and fast_path("forget about it") is None
    assert fast_path("forget this song") is None and fast_path("forget the playlist") is None
