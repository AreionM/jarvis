"""Feature ideas by voice: "Jarvis, feature idea: show the weather on the tile".

Each idea becomes a task in a Todoist project ("Jarvis ideas", created on first use).
The Todoist token lives in Windows Credential Manager (`jarvis keys`), nowhere else.
"""

from __future__ import annotations

import datetime as dt

import httpx

from .. import creds
from .base import Result, ToolError

API = "https://api.todoist.com/api/v1"
KEY = "todoist_api_token"
PROJECT = "Jarvis ideas"


class Ideas:
    def __init__(self, http: httpx.Client | None = None, project: str = PROJECT, today=dt.date.today):
        self.http = http or httpx.Client(timeout=6.0)
        self.project = project
        self._today = today
        self._project_id: str | None = None

    def _call(self, method: str, path: str, **kw) -> httpx.Response:
        token = creds.get(KEY)
        if not token:
            raise ToolError("I need your Todoist key. Run jarvis keys.")
        try:
            r = self.http.request(method, API + path, headers={"Authorization": f"Bearer {token}"}, **kw)
        except httpx.HTTPError:
            raise ToolError("I can't reach Todoist.") from None
        if r.status_code in (401, 403):
            raise ToolError("Todoist didn't accept the key. Run jarvis keys.")
        if r.status_code >= 400:
            raise ToolError("Todoist said no.")
        return r

    def _find_project(self) -> str | None:
        cursor = None
        while True:
            r = self._call("GET", "/projects", params={"cursor": cursor} if cursor else None).json()
            for p in r.get("results", []):
                if str(p.get("name", "")).strip().lower() == self.project.lower():
                    return str(p["id"])
            cursor = r.get("next_cursor")
            if not cursor:
                return None

    def _project(self) -> str:
        if self._project_id is None:
            self._project_id = self._find_project()
        if self._project_id is None:
            self._project_id = str(self._call("POST", "/projects", json={"name": self.project}).json()["id"])
        return self._project_id

    def add(self, idea: str) -> Result:
        idea = " ".join(idea.split())
        if not idea:
            raise ToolError("What's the idea?")
        pid = self._project()
        self._call(
            "POST", "/tasks",
            json={"content": idea, "project_id": pid, "description": f"Added by voice on {self._today().isoformat()}"},
        )
        return Result.done("Added to your Jarvis ideas.", news=True, idea=idea)
