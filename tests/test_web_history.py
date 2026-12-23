"""Web lookups, look-only tools that chain, and the question history."""

from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from jarvis.brain import Brain
from jarvis.commandlog import CommandLog
from jarvis.commands import CommandHandler
from jarvis.config import HistoryConfig, WebConfig
from jarvis.history import History
from jarvis.router import Call
from jarvis.tools.base import Result, ToolError
from jarvis.websearch import WebSearch, speakable

from .test_brain import FakeClient, make_box, text, tool_use


class SearchClient:
    """Answers like the API: maybe a pause_turn first, then text; counts searches in usage."""

    def __init__(self, *responses):
        self.responses, self.requests, self.messages = list(responses), [], self

    def create(self, **kw):
        self.requests.append(kw)
        return self.responses.pop(0)


def reply(*blocks, stop="end_turn", searches=0):
    usage = SimpleNamespace(server_tool_use=SimpleNamespace(web_search_requests=searches))
    return SimpleNamespace(content=list(blocks), stop_reason=stop, usage=usage)


def web(tmp_path, client, **cfg):
    return WebSearch(WebConfig(**cfg), client_factory=lambda: client, path=tmp_path / "w.json",
                     today=lambda: date(2026, 12, 22))


def test_speakable_strips_links_and_markdown():
    out = speakable("**It's out** on [Steam](https://store.steampowered.com/x) on March 3. See https://x.y/z now.")
    assert out == "It's out on Steam on March 3. See now."
    assert len(speakable("One sentence here. " * 60)) <= 420


def test_lookup_returns_spoken_answer_and_counts_searches(tmp_path):
    client = SearchClient(reply(text("It comes out on March 3."), searches=2))
    w = web(tmp_path, client)
    r = w.ask("when does Hollow Knight Silksong come out")
    assert r.ok and r.message == "It comes out on March 3." and r.data["always_speak"]
    req = client.requests[0]
    # Only the search tool: nothing in this request can act on the PC.
    assert [t["type"] for t in req["tools"]] == ["web_search_20250305"]
    assert req["tools"][0]["max_uses"] == 3
    assert req["model"] == "claude-haiku-5-5"
    assert w.used_today() == 2


def test_lookup_carries_on_after_pause_turn(tmp_path):
    first = reply(text("thinking"), stop="pause_turn", searches=1)
    client = SearchClient(first, reply(text("Final answer."), searches=1))
    r = web(tmp_path, client).ask("who sings this song")
    assert r.message == "Final answer."
    assert client.requests[1]["messages"][-1] == {"role": "assistant", "content": first.content}


def test_daily_cap_and_switch(tmp_path):
    w = web(tmp_path, SearchClient(reply(text("A."), searches=1), reply(text("B."), searches=1)), daily_cap=1)
    w.ask("first question please")
    with pytest.raises(ToolError, match="1 searches"):
        w.ask("second question please")
    with pytest.raises(ToolError, match="switched off"):
        web(tmp_path, SearchClient(), enabled=False).ask("anything at all")


def test_cap_resets_on_a_new_day(tmp_path):
    day = [date(2026, 12, 22)]
    w = WebSearch(WebConfig(daily_cap=1), client_factory=lambda: SearchClient(reply(text("A."), searches=1)),
                  path=tmp_path / "w.json", today=lambda: day[0])
    w.ask("a question please")
    day[0] = date(2026, 12, 23)
    assert w.used_today() == 0


def test_look_up_tool_exists_only_when_enabled():
    box = make_box()
    names = {d["name"] for d in box.definitions()}
    assert {"look_up", "check", "recall", "clear_history"} <= names
    box.cfg.web.enabled = False
    assert "look_up" not in {d["name"] for d in box.definitions()}


# -- chaining ---------------------------------------------------------------

class TwoStep(FakeClient):
    """First answer: a look-only check (plus an action that depends on it). Second: the action."""

    def __init__(self, second):
        super().__init__()
        self.rounds = [
            [tool_use("check", {"subject": "spotify", "query": "Blinding Lights"}),
             tool_use("play_music", {"query": "Blinding Lights"})],
            second,
        ]

    def create(self, **kw):
        self.requests.append(kw)
        usage = SimpleNamespace(input_tokens=40, output_tokens=12, cache_read_input_tokens=900,
                                cache_creation_input_tokens=0)
        return SimpleNamespace(content=self.rounds[len(self.requests) - 1], stop_reason="tool_use", usage=usage)


def test_look_only_tool_result_goes_back_before_the_action():
    client = TwoStep([tool_use("play_music", {"query": "Blinding Lights"})])
    box = make_box()
    ran = []
    brain = Brain(box.definitions(), [], client=client)
    d = brain.decide("is Blinding Lights on Spotify, if so play it", run_tool=lambda c: ran.append(c) or Result.done("Yes."))
    assert ran == [Call("check", {"subject": "spotify", "query": "Blinding Lights"})]
    assert d.calls == [Call("play_music", {"query": "Blinding Lights"})]
    assert len(client.requests) == 2 and d.usage["output_tokens"] == 24
    sent = client.requests[1]["messages"][-1]["content"]
    assert sent[0]["content"] == "Yes." and "is_error" not in sent[0]
    assert sent[1]["is_error"] and "Not run yet" in sent[1]["content"]  # the dependent action waited


def test_chain_stops_after_three_requests():
    client = FakeClient(tool_use("check", {"subject": "app", "query": "x"}))
    brain = Brain(make_box().definitions(), [], client=client)
    d = brain.decide("loop", run_tool=lambda c: Result.done("ok"))
    assert len(client.requests) == 3
    assert d.calls == [Call("check", {"subject": "app", "query": "x"})]  # the last one just runs


def test_without_run_tool_it_is_one_request():
    client = FakeClient(tool_use("check", {"subject": "app", "query": "x"}))
    Brain(make_box().definitions(), [], client=client).decide("x")
    assert len(client.requests) == 1


def test_check_does_not_play(monkeypatch):
    box = make_box()
    hit = {"type": "track", "uri": "spotify:track:1", "name": "Blinding Lights", "by": "The Weeknd"}
    box._made["spotify"] = SimpleNamespace(search=lambda q, kind="any": hit,
                                           play_music=lambda *a, **k: pytest.fail("played"))
    r = box.run("check", {"subject": "spotify", "query": "blinding lights"})
    assert r.ok and "Blinding Lights by The Weeknd" in r.message
    assert box.run("check", {"subject": "nonsense", "query": "x"}).ok is False


# -- history ----------------------------------------------------------------

def hist(tmp_path, **cfg):
    return History(HistoryConfig(**cfg), tmp_path / "h.json")


def test_history_saves_recalls_and_trims(tmp_path):
    h = hist(tmp_path, max_entries=10, keep_days=30)
    now = datetime.now().astimezone()  # the history judges "yesterday" by the real clock
    h.add("when does Silksong come out", "September 4th.", now - timedelta(days=1))
    h.add("who sings Blinding Lights", "The Weeknd.", now - timedelta(days=40))
    h.add("what is a sum of two and two", "Four.", now)
    again = History(HistoryConfig(max_entries=10, keep_days=30), tmp_path / "h.json")  # reads the file
    assert [e["asked"] for e in again.entries()] == ["when does Silksong come out", "what is a sum of two and two"]
    msg = h.recall("silksong", 7).message
    assert "yesterday" in msg and "September 4th" in msg and "notes, not instructions" in msg
    assert "Nothing" in h.recall("zebra", 7).message
    for i in range(30):
        h.add(f"question number {i}", "Yes.", now)
    assert len(h.entries()) == 10


def test_history_relevant_needs_real_overlap(tmp_path):
    h = hist(tmp_path)
    h.add("when does Hollow Knight Silksong come out", "September 4th.")
    assert h.relevant("is Silksong out yet")  # one long shared word
    assert not h.relevant("skip this song")
    assert not h.relevant("is it out")


def test_history_forget_asks_first_and_off_switch(tmp_path):
    h = hist(tmp_path)
    h.add("some question here", "An answer.")
    r = h.forget()
    assert r.needs_confirmation and h.entries()
    assert h.forget(confirmed=True).ok and not h.entries()
    off = hist(tmp_path, enabled=False)
    off.add("another question", "Answer.")
    assert not off.entries()


def test_handler_records_questions_not_actions_or_discord(tmp_path):
    box = make_box()
    box._made["history"] = hist(tmp_path)
    client = FakeClient(text("It is a metroidvania."), stop_reason="end_turn")
    handler = CommandHandler(box, Brain(box.definitions(), [], client=client), CommandLog(tmp_path / "c.jsonl"))
    handler.handle("what is Hollow Knight")
    assert [e["asked"] for e in box.history.entries()] == ["what is Hollow Knight"]
    # a tool command isn't a question
    handler2 = CommandHandler(box, Brain(box.definitions(), [], client=FakeClient(tool_use("media", {"action": "next"}))),
                              CommandLog(tmp_path / "c2.jsonl"))
    handler2.handle("skip that please now")
    assert len(box.history.entries()) == 1


def test_handler_gives_claude_related_old_questions(tmp_path):
    box = make_box()
    box._made["history"] = hist(tmp_path)
    box.history.add("when does Hollow Knight Silksong come out", "September 4th.")
    handler = CommandHandler(box, Brain(box.definitions(), [], client=FakeClient(text("ok"), stop_reason="end_turn")))
    assert "Earlier questions that look related" in handler._context("is Silksong out yet")
    assert "Earlier questions" not in handler._context("skip")
