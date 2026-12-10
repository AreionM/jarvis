"""Second chance when Claude can't be reached: simple "launch X" / "open X"
commands resolved locally against the installed games and the [apps] list.
The fast path (volume, media, mute, output) never needed the internet anyway.
"""

from __future__ import annotations

import re

from .router import Call, clean
from .tools import Toolbox, ToolError

_LAUNCH = re.compile(r"^(?:launch|start|play|run|load|boot(?: up)?|fire up|open(?: up)?|let's play) (?P<name>.+)$")
_CLOSE = re.compile(r"^(?:close|quit|exit|kill|shut down) (?P<name>.+)$")
_PLAYLIST = re.compile(r"^(?:play|put on|shuffle) (?:my )?(?P<name>.+?) playlist$")


def local_intent(text: str, toolbox: Toolbox) -> Call | None:
    t = clean(text)
    m = _PLAYLIST.match(t)
    if m:
        return Call("play_playlist", {"name": m["name"], "shuffle": True})
    m = _CLOSE.match(t)
    if m and toolbox.cfg.apps:
        try:
            app = toolbox.apps.find(m["name"])
            return Call("close_app", {"name": app.name})
        except ToolError:
            pass
    m = _LAUNCH.match(t)
    if m:
        name = re.sub(r"^(?:the game |game )", "", m["name"])
        if toolbox.cfg.apps:
            try:
                return Call("open_app", {"name": toolbox.apps.find(name).name})
            except ToolError:
                pass
        try:
            return Call("launch_game", {"name": toolbox.steam.find(name).name})
        except ToolError:
            pass
        except Exception:
            return None
    return None
