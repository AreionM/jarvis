"""Feature ideas by voice: saved as Todoist tasks in the 'Jarvis ideas' project."""

from __future__ import annotations

import datetime as dt
import json

import httpx
import pytest

from jarvis import creds
from jarvis.router import Call, fast_path
from jarvis.tools.base import ToolError
from jarvis.tools.ideas import Ideas


class Todoist:
    def __init__(self, projects=None, status=200, pages=False):
        self.projects = projects if projects is not None else []
        self.status, self.pages, self.seen = status, pages, []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content) if req.content else None
        self.seen.append((req.method, req.url.path, dict(req.url.params), body, req.headers.get("authorization")))
        if self.status != 200:
            return httpx.Response(self.status, json={})
        if req.method == "GET":
            if self.pages and not req.url.params.get("cursor"):
                return httpx.Response(200, json={"results": [{"id": "1", "name": "Inbox"}], "next_cursor": "c2"})
            return httpx.Response(200, json={"results": self.projects, "next_cursor": None})
        if req.url.path.endswith("/projects"):
            return httpx.Response(200, json={"id": "new", "name": body["name"]})
        return httpx.Response(200, json={"id": "t1"})


@pytest.fixture(autouse=True)
def token(monkeypatch):
    monkeypatch.setattr(creds, "get", lambda name: "secret-token" if name == "todoist_api_token" else None)


def ideas(api):
    return Ideas(httpx.Client(transport=httpx.MockTransport(api)), today=lambda: dt.date(2026, 12, 21))


def test_adds_a_task_to_the_existing_project():
    api = Todoist([{"id": "42", "name": "jarvis ideas"}])
    r = ideas(api).add("  show the   weather on the tile ")
    assert r.ok and r.news and r.message == "Added to your Jarvis ideas."
    method, path, _, body, auth = api.seen[-1]
    assert (method, path, auth) == ("POST", "/api/v1/tasks", "Bearer secret-token")
    assert body == {"content": "show the weather on the tile", "project_id": "42",
                    "description": "Added by voice on 2026-12-21"}
    assert not any(c[0] == "POST" and c[1].endswith("/projects") for c in api.seen)


def test_creates_the_project_when_missing_and_looks_through_pages():
    api = Todoist(pages=True)
    ideas(api).add("dark mode")
    created = [c for c in api.seen if c[0] == "POST" and c[1].endswith("/projects")]
    assert created and created[0][3] == {"name": "Jarvis ideas"}
    assert api.seen[-1][3]["project_id"] == "new"
    assert any(c[2].get("cursor") == "c2" for c in api.seen)


def test_project_is_looked_up_once():
    api = Todoist([{"id": "42", "name": "Jarvis ideas"}])
    i = ideas(api)
    i.add("one")
    i.add("two")
    assert sum(1 for c in api.seen if c[0] == "GET") == 1


def test_problems_are_spoken_sentences(monkeypatch):
    with pytest.raises(ToolError, match="didn't accept"):
        ideas(Todoist(status=401)).add("x")
    with pytest.raises(ToolError, match="said no"):
        ideas(Todoist(status=500)).add("x")
    with pytest.raises(ToolError, match="What's the idea"):
        ideas(Todoist()).add("   ")

    def down(req):
        raise httpx.ConnectError("offline")

    with pytest.raises(ToolError, match="can't reach"):
        ideas(down).add("x")
    monkeypatch.setattr(creds, "get", lambda name: None)
    with pytest.raises(ToolError, match="Todoist key"):
        ideas(Todoist()).add("x")


def test_token_is_a_known_optional_key():
    assert "todoist_api_token" in creds.OPTIONAL


@pytest.mark.parametrize("said, idea", [
    ("Jarvis, feature idea: show the weather on the tile.", "show the weather on the tile"),
    ("add a feature, a battery readout", "a battery readout"),
    ("Add a new feature idea to Jarvis remember my favourite game", "remember my favourite game"),
    ("feature request make the voice faster", "make the voice faster"),
    ("Hey Jarvis, idea for Jarvis: read me the news", "read me the news"),
])
def test_fast_path(said, idea):
    assert fast_path(said) == Call("feature_idea", {"idea": idea})


def test_fast_path_leaves_other_commands_alone():
    assert fast_path("add a playlist") is None
    assert fast_path("feature idea") is None
    assert fast_path("add feature idea") is None
    assert fast_path("add a feature request") is None
