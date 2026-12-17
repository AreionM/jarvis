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


# "open/launch/close <name>" where the name is exactly an app, nickname or installed game.
_OPEN_VERB = re.compile(r"^(?:launch|start|run|load|boot(?: up)?|fire up|open(?: up)?|let's play|play) (?P<name>.+)$")
EXACT = 0.98  # fuzzy.best_match score for "same name, maybe with spaces or punctuation different"


def exact_intent(text: str, toolbox: Toolbox) -> Call | None:
    """Instant version for names that match exactly, so no Claude round trip is needed.
    Anything even slightly unsure returns None and goes to Claude (or local_intent offline)."""
    from .fuzzy import best_match

    t = clean(text)
    m = _CLOSE.match(t)
    if m:
        if toolbox.cfg.apps:
            app = _exact_app(m["name"], toolbox)
            if app:
                return Call("close_app", {"name": app})
        return None
    m = _OPEN_VERB.match(t)
    if not m:
        return None
    name = re.sub(r"^(?:the game |game )", "", m["name"])
    if toolbox.cfg.apps:
        app = _exact_app(name, toolbox)
        if app:
            return Call("open_app", {"name": app})
    if t.startswith("play "):
        return None  # "play X" is usually music; only the explicit launch verbs open games
    try:
        steam = toolbox.steam
        wanted = steam.aliases.get(name.strip().lower(), name)
        match = best_match(wanted, {g.name: g for g in steam.games()})
    except Exception:
        return None
    if match and match[1] >= EXACT:
        return Call("launch_game", {"name": match[0]})
    return None


def _exact_app(name: str, toolbox: Toolbox) -> str | None:
    from .fuzzy import best_match

    spoken: dict[str, str] = {}
    for app in toolbox.apps.apps.values():
        spoken[app.name] = app.name
        for nick in app.also:
            spoken.setdefault(nick, app.name)
    match = best_match(name, spoken)
    return spoken[match[0]] if match and match[1] >= EXACT else None
