"""Jarvis's link to the Discord app on this PC (v1.7).

Over Discord's local connection (`discordrpc.py`) it:
- keeps the last messages Discord popped up (in memory only, never written to a file or the log),
  notices "wanna game tonight?" style asks and turns them into reminders and briefing lines;
- watches the voice channels of the servers you pick and tells you, quietly on the tile, when
  `call_alert_friends` (default 1) or more friends are in one you aren't in, naming who is there;
- runs voice commands: mute or deafen yourself, leave or join a call, who is in the call, one
  person's volume.

It acts only as you, through the Discord app you registered. It never touches your account's own
API or sends messages, so there is nothing a self-bot rule could apply to.

Messages are kept in memory only, but what you ask Jarvis to do with them can reach files on this
PC (all git-ignored): an ask becomes a reminder in state/reminders.json, and asks and messages
appear in the day's briefing issue under state/briefing. Reading messages aloud is kept out of
logs/commands.jsonl and out of Claude's recent-exchange memory.

Not proven on a real Discord yet. Two things are unknown until it runs: whether Discord lets an
unapproved app see voice channels you haven't joined (the call alert depends on it), and the exact
shape of the notification event. Everything here reads those defensively. `jarvis discord status`
shows what was actually seen.
"""

from __future__ import annotations

import logging
import queue
import re
import threading
import unicodedata
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from . import creds, fuzzy
from .briefing.store import read_json, write_json
from .config import DiscordConfig
from .discordrpc import RpcClient, RpcError, Transport, open_pipe
from .tools.base import ToolError

log = logging.getLogger(__name__)

TOKEN_URL = "https://discord.com/api/oauth2/token"
SCOPES = ["rpc", "rpc.voice.read", "rpc.voice.write", "rpc.notifications.read", "identify"]
MAX_MESSAGES = 50
KEEP_HOURS = 24
RETRY_S = 30.0
VOICE_TYPES = (2, 13)  # voice and stage channels

_ACTION = re.compile(r"\b(game|games|gaming|play|playing|hop on|jump on|join|call|vc|voice|stream|queue|lobby|match|squad)\b", re.I)
_INVITE = re.compile(r"\b(tonight|later|today|this evening|tomorrow|wanna|want to|down to|you up|u up|are you in|you in|"
                     r"come on|get on|hop on|jump on|anyone|who'?s)\b", re.I)


def looks_like_ask(text: str) -> bool:
    """A message inviting you to play or join a call: "wanna game tonight?", "you up for a few rounds?"."""
    t = " ".join(text.split())
    if len(t) < 6 or len(t) > 280:
        return False
    return (bool(_ACTION.search(t) and _INVITE.search(t))
            or bool(re.search(r"\b(wanna|want to) (game|play)\b|\b(you|u) up for\b", t, re.I)))


@dataclass
class Room:
    name: str
    guild: str = ""
    members: dict[str, str] = field(default_factory=dict)  # user id -> display name
    real: dict[str, str] = field(default_factory=dict)  # user id -> their Discord name (members may hold a nickname)


@dataclass
class DiscordSetup:
    """What `jarvis discord status` and the tool say about the setup."""

    ready: bool
    missing: list[str]


def setup_state(get: Callable[[str], str | None] = creds.get) -> DiscordSetup:
    missing = [label for key, label in (("discord_client_id", "the Application ID"),
                                        ("discord_client_secret", "the Client Secret"),
                                        ("discord_refresh_token", "the sign-in (`jarvis discord login`)")) if not get(key)]
    return DiscordSetup(not missing, missing)


# -- OAuth ------------------------------------------------------------------------------------------


def _token_call(http: httpx.Client, data: dict[str, str]) -> dict[str, Any]:
    try:
        r = http.post(TOKEN_URL, data=data, headers={"Content-Type": "application/x-www-form-urlencoded"})
    except httpx.HTTPError as e:
        raise RpcError("I can't reach Discord's sign-in server.") from e
    if r.status_code != 200:
        raise RpcError(f"Discord's sign-in server said no ({r.status_code}).", code=r.status_code)
    body = r.json()
    if not isinstance(body, dict) or not body.get("access_token"):
        raise RpcError("Discord's sign-in server gave an unexpected answer.")
    return body


def exchange_code(http: httpx.Client, client_id: str, secret: str, code: str, redirect_uri: str) -> dict[str, Any]:
    return _token_call(http, {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
                              "client_id": client_id, "client_secret": secret})


def refresh_token(http: httpx.Client, client_id: str, secret: str, token: str) -> dict[str, Any]:
    return _token_call(http, {"grant_type": "refresh_token", "refresh_token": token,
                              "client_id": client_id, "client_secret": secret})


def login(cfg: DiscordConfig, *, connect: Callable[[], Transport] = open_pipe, http: httpx.Client | None = None,
          get: Callable[[str], str | None] = creds.get, put: Callable[[str, str], None] = creds.put,
          timeout: float = 120.0) -> str:
    """The one-time sign-in: Discord shows a "Jarvis wants access" box in the app; you press Authorize.
    Returns the Discord user's name. The refresh token goes to Credential Manager."""
    client_id, secret = get("discord_client_id"), get("discord_client_secret")
    if not client_id or not secret:
        raise ToolError("Save the Discord Application ID and Client Secret first, with `jarvis keys`.")
    own = http is None
    http = http or httpx.Client(timeout=15.0)
    rpc = RpcClient(connect())
    try:
        rpc.connect(client_id)
        code = rpc.request("AUTHORIZE", {"client_id": client_id, "scopes": SCOPES}, timeout=timeout).get("code")
        if not code:
            raise ToolError("Discord didn't give a code.")
        tokens = exchange_code(http, client_id, secret, str(code), cfg.redirect_uri)
        who = rpc.request("AUTHENTICATE", {"access_token": tokens["access_token"]})
        if tokens.get("refresh_token"):
            put("discord_refresh_token", str(tokens["refresh_token"]))
        return str((who.get("user") or {}).get("username", "your account"))
    finally:
        rpc.close()
        if own:
            http.close()


# -- the link ---------------------------------------------------------------------------------------


class DiscordLink:
    def __init__(self, cfg: DiscordConfig, *, notify: Callable[..., None] | None = None, reminders: Any = None,
                 connect: Callable[[], Transport] = open_pipe, http: httpx.Client | None = None,
                 get: Callable[[str], str | None] = creds.get, put: Callable[[str, str], None] = creds.put,
                 now: Callable[[], datetime] = datetime.now, retry_s: float = RETRY_S,
                 people_path: Path | None = None):
        self.cfg = cfg
        # People Jarvis has come across (in watched calls, and DM notifications that arrive while it runs):
        # {user id: {"name", "last", "count"}}. Only these four things, no message text. For the
        # settings page's "pick your friends" list.
        self._people_path = people_path
        loaded = read_json(people_path, {}) if people_path else {}
        self.people: dict[str, dict[str, Any]] = {k: v for k, v in loaded.items()
                                                 if isinstance(v, dict) and v.get("name")} if isinstance(loaded, dict) else {}
        self._people_dirty = False
        self.last_person: tuple[str, str] | None = None  # the person just mentioned: (user id, Discord name)
        self._seen_in: dict[str, set[str]] = {}  # room -> who was there at the last look
        self.guilds: list[dict[str, str]] = []  # servers you're in, from Discord
        self.save_servers: Callable[[list[str]], None] | None = None  # writes [discord] watch_servers
        self.save_setting: Callable[[str, Any], None] | None = None  # writes any [discord] setting, live
        self.notify = notify or (lambda kind, **data: None)
        self.reminders = reminders
        self._connect, self._http, self._get, self._put = connect, http, get, put
        self._now = now
        self.retry_s = retry_s
        self.stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()
        self.rpc: RpcClient | None = None
        self.me_id = ""
        self.me_name = ""
        self.current = ""  # channel id of the call I'm in
        self.prev_current = ""
        self.rooms: dict[str, Room] = {}
        self.watched: dict[str, str] = {}  # channel id -> name
        self.messages: deque[dict[str, Any]] = deque(maxlen=MAX_MESSAGES)
        self.asks: list[dict[str, Any]] = []
        self.sessions: list[dict[str, Any]] = []  # call alerts for the briefing
        self._above: dict[str, bool] = {}
        self._announced: dict[str, tuple[set[str], datetime]] = {}  # call -> (friends told about, when)
        self._last_alert: dict[str, datetime] = {}
        self._refresh = threading.Event()
        self._events: queue.SimpleQueue[tuple[str, dict[str, Any]]] = queue.SimpleQueue()
        self._subscribed: set[str] = set()
        self._first_read = True
        self._ask_times: dict[str, datetime] = {}  # per author, so a chatty friend isn't a reminder each line
        self._ask_stamps: list[datetime] = []
        self._ask_n = 0
        self.last_error = ""
        self.subscribe_errors: list[str] = []  # Discord's answer when it refuses to watch a channel
        self.saw_voice_events = False  # tells you (in `status`) whether unjoined channels report at all

    # -- lifecycle ----------------------------------------------------------------------------------

    @property
    def connected(self) -> bool:
        return self.rpc is not None and not self.rpc.closed.is_set() and bool(self.me_id)

    def start(self) -> None:
        if self._thread:
            return
        self._thread = threading.Thread(target=self._run, name="discord-link", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self.stop.set()
        self._refresh.set()
        rpc = self.rpc
        if rpc:
            rpc.close()

    def _run(self) -> None:
        while not self.stop.is_set():
            try:
                self._session()
            except RpcError as e:
                self.last_error = str(e)
                log.info("Discord link: %s", e)
                if e.code in (400, 401):  # the sign-in was refused: only `jarvis discord login` fixes it
                    self.last_error = "Not set up: the sign-in expired (run `jarvis discord login`)"
                    self.stop.wait(3600)
            except Exception:
                self.last_error = "Something broke in the Discord link."
                log.exception("Discord link failed")
            self.me_id = self.current = ""
            self.rpc = None
            self.stop.wait(self.retry_s)  # Discord not running, or closed: look again in a bit

    def _session(self) -> None:
        state = setup_state(self._get)
        if not state.ready:
            self.last_error = "Not set up: " + ", ".join(state.missing)
            self.stop.wait(300)  # nothing to do until the link is set up; check rarely
            return
        client_id, secret = self._get("discord_client_id") or "", self._get("discord_client_secret") or ""
        transport = self._connect()  # first: with Discord closed we must not spend the sign-in token
        rpc = RpcClient(transport, on_event=self._on_event)
        self.rpc = rpc
        try:
            http = self._http or httpx.Client(timeout=15.0)
            try:
                tokens = refresh_token(http, client_id, secret, self._get("discord_refresh_token") or "")
            finally:
                if http is not self._http:
                    http.close()
            if tokens.get("refresh_token"):
                self._put("discord_refresh_token", str(tokens["refresh_token"]))
            rpc.connect(client_id)
            user = rpc.request("AUTHENTICATE", {"access_token": tokens["access_token"]}).get("user") or {}
            self.me_id, self.me_name = str(user.get("id", "")), str(user.get("username", ""))
            self.last_error = ""
            log.info("Discord link: connected")
            self._first_read = True
            self._subscribed.clear()
            self._setup_subscriptions(rpc)
            threading.Thread(target=self._worker, args=(rpc,), name="discord-voice", daemon=True).start()
            self._refresh.set()
            while not rpc.closed.wait(1.0) and not self.stop.is_set():
                pass
            self.last_error = self.last_error or "Discord closed."
        finally:
            rpc.close()

    def _setup_subscriptions(self, rpc: RpcClient) -> None:
        for evt in ("VOICE_CHANNEL_SELECT", "NOTIFICATION_CREATE"):
            if evt == "NOTIFICATION_CREATE" and not self.cfg.read_messages:
                continue
            try:
                rpc.subscribe(evt)
            except RpcError as e:
                log.info("Discord link: can't subscribe to %s (%s)", evt, e)
        self.guilds = self._read_guilds(rpc)
        self.watched = self._resolve_watched(rpc)
        for cid in self.watched:
            self._subscribe_channel(rpc, cid)

    def _read_guilds(self, rpc: RpcClient) -> list[dict[str, str]]:
        try:
            raw = rpc.request("GET_GUILDS").get("guilds") or []
        except RpcError as e:
            log.info("Discord link: can't list servers (%s)", e)
            return self.guilds  # keep what we knew
        return [{"id": str(g["id"]), "name": str(g.get("name", ""))} for g in raw if isinstance(g, dict) and g.get("id")]

    def server_names(self) -> list[str]:
        """Names of the servers you're in (as of connecting), for the settings picker and voice."""
        return [g["name"] for g in self.guilds if g["name"]]

    def reload_watch(self) -> None:
        """[discord] watch_servers or watch_channels changed: watch the new set now, no restart."""
        rpc = self.rpc
        if rpc is None or not self.connected:
            return
        new = self._resolve_watched(rpc)
        with self._lock:
            old = self.watched
        for cid in set(old) - set(new):
            for evt in ("VOICE_STATE_CREATE", "VOICE_STATE_UPDATE", "VOICE_STATE_DELETE"):
                try:
                    rpc.request("UNSUBSCRIBE", {"channel_id": cid}, evt=evt)
                except RpcError:
                    pass
            self._subscribed.discard(cid)
            self._above.pop(cid, None)
            self._announced.pop(cid, None)
        with self._lock:
            self.watched = new
        for cid in new:
            self._subscribe_channel(rpc, cid)
        self._first_read = True  # calls already running in the newly watched servers stay quiet
        self._refresh.set()

    def _resolve_watched(self, rpc: RpcClient) -> dict[str, str]:
        found: dict[str, str] = {}
        for cid in self.cfg.watch_channels:
            found[str(cid)] = str(cid)
        wanted = [s.lower().strip() for s in self.cfg.watch_servers if s.strip()]
        if wanted:
            guilds = self.guilds
            per_server: list[list[tuple[str, str]]] = []
            for g in guilds:
                if str(g.get("name", "")).lower().strip() in wanted:
                    try:
                        chans = rpc.request("GET_CHANNELS", {"guild_id": g["id"]}).get("channels") or []
                    except RpcError as e:
                        log.info("Discord link: can't list channels of a server (%s)", e)
                        continue
                    per_server.append([(str(c["id"]), str(c.get("name", c["id"]))) for c in chans if c.get("type") in VOICE_TYPES])
            # Take turns between servers, so one with many channels can't use up all 10.
            for i in range(max((len(x) for x in per_server), default=0)):
                for chans_ in per_server:
                    if i < len(chans_):
                        found.setdefault(*chans_[i])
        limit = self.cfg.watch_limit  # 0 = no limit
        if limit and len(found) > limit:
            log.info("Discord link: watching the first %d of %d voice channels ([discord] watch_limit)", limit, len(found))
            return dict(list(found.items())[:limit])
        return found

    def _subscribe_channel(self, rpc: RpcClient, cid: str) -> None:
        if cid in self._subscribed:
            return
        self._subscribed.add(cid)
        for evt in ("VOICE_STATE_CREATE", "VOICE_STATE_UPDATE", "VOICE_STATE_DELETE"):
            try:
                rpc.subscribe(evt, {"channel_id": cid})
            except RpcError as e:
                log.info("Discord link: can't watch a voice channel (%s)", e)
                first = not self.subscribe_errors
                self.subscribe_errors.append(f"{e.code}: {e}")
                del self.subscribe_errors[:-5]
                if first:  # the channels that worked stay watched; say so once
                    self.notify("notice", id="discord-limit", level="quiet", title="Discord",
                                text=f"Discord wouldn't let me watch every channel ({e}). The ones that worked stay watched.",
                                sticky=False)
                return

    # -- events -------------------------------------------------------------------------------------

    def _on_event(self, evt: str, data: dict[str, Any]) -> None:
        """Runs on the connection's reader thread: only queues, so a slow notice or file write can
        never keep Discord's pings waiting. The worker below handles it."""
        self._events.put((evt, data))

    def _handle_event(self, evt: str, data: dict[str, Any]) -> None:
        if evt == "NOTIFICATION_CREATE":
            self.on_notification(data)
        elif evt == "VOICE_CHANNEL_SELECT":
            self.saw_voice_events = True
            self._refresh.set()
        elif evt.startswith("VOICE_STATE_"):
            self.saw_voice_events = True
            self._refresh.set()  # the event doesn't say which channel; the worker re-reads them

    def _worker(self, rpc: RpcClient) -> None:
        """Handles queued events, and re-reads who is where whenever something changed (one pass
        covers a burst of events). The only thread besides tools that makes requests."""
        while not rpc.closed.is_set() and not self.stop.is_set():
            try:
                evt, data = self._events.get(timeout=0.5)
                self._handle_event(evt, data)
                continue
            except queue.Empty:
                pass
            if not self._refresh.is_set():
                continue
            self._refresh.clear()
            try:
                self.read_rooms(rpc)
            except RpcError as e:
                log.info("Discord link: can't read the voice channels (%s)", e)

    def read_rooms(self, rpc: RpcClient | None = None) -> None:
        rpc = rpc or self.rpc
        if rpc is None:
            raise RpcError("Discord isn't connected.")
        rooms: dict[str, Room] = {}
        try:
            sel = rpc.request("GET_SELECTED_VOICE_CHANNEL")
        except RpcError:
            sel = {}
        cur = str(sel.get("id") or "")
        if cur:
            rooms[cur] = _room(sel, nick=self._nick)
            if cur not in self.watched:
                self._subscribe_channel(rpc, cur)
        for cid, name in self.watched.items():
            if cid == cur:
                continue
            try:
                rooms[cid] = _room(rpc.request("GET_CHANNEL", {"channel_id": cid}), fallback=name, nick=self._nick)
            except RpcError as e:
                log.info("Discord link: can't read a watched channel (%s)", e)
        now = self._now()
        for cid, room in rooms.items():
            for uid, who in room.members.items():
                if uid not in self._seen_in.get(cid, set()):  # just arrived (or first look)
                    self._see(uid, room.real.get(uid, who), now)
            self._seen_in[cid] = set(room.members)
        for gone in set(self._seen_in) - set(rooms):
            del self._seen_in[gone]
        self.save_people()
        with self._lock:
            self.prev_current, self.current = self.current, cur
            self.rooms = rooms
        self.check_alerts()

    def _nick(self, uid: str, real: str) -> str:
        """What the user calls this person: a nickname saved under their id (or their Discord name), else their name."""
        nn = self.cfg.nicknames
        if not nn:
            return real
        hit = nn.get(uid)
        if not hit:
            key = clean_name(real).lower()
            hit = next((v for k, v in nn.items() if clean_name(k).lower() == key), None)
        return str(hit).strip() or real if hit else real

    def nick_view(self, nicknames: dict[str, str]) -> dict[str, str]:
        """Nicknames as the settings page shows them: the person's name instead of their Discord id."""
        with self._lock:
            names = {uid: clean_name(str(p.get("name", uid))) for uid, p in self.people.items()}
        return {names.get(k, k): v for k, v in nicknames.items()}

    def nick_store(self, view: dict[str, str]) -> dict[str, str]:
        """The reverse: a name typed on the settings page is saved under the person's id when Jarvis knows them."""
        with self._lock:
            by_name = {clean_name(str(p.get("name", ""))).lower(): uid for uid, p in self.people.items()}
        return {by_name.get(clean_name(k).lower(), k): v for k, v in view.items()}

    def _is_friend(self, uid: str, name: str) -> bool:
        """Discord won't give an unapproved app the friends list (relationships.read needs Discord's
        approval), so "friends" is a list kept in [discord] friends. With no list, everyone counts."""
        if not self.cfg.friends:
            return True
        wanted = {clean_name(str(x)).lower() for x in self.cfg.friends} | {str(x).strip() for x in self.cfg.friends}
        return uid in wanted or clean_name(name).lower() in wanted

    def _see(self, uid: str, name: str, now: datetime) -> None:
        """Note that this person was seen (in a call, or sent a notification)."""
        if not uid or uid == self.me_id or not name:
            return
        with self._lock:
            p = self.people.setdefault(uid, {"name": name, "last": "", "count": 0})
            p["name"], p["last"], p["count"] = name, now.isoformat(timespec="minutes"), int(p.get("count", 0)) + 1
            if len(self.people) > 500:  # keep the 500 most seen
                keep = sorted(self.people.items(), key=lambda kv: (kv[1].get("count", 0), kv[1].get("last", "")), reverse=True)[:500]
                self.people = dict(keep)
            self._people_dirty = True

    def people_names(self, limit: int = 60) -> list[str]:
        """Names of people Jarvis has come across, the most often seen first (ties: most recent first)."""
        with self._lock:
            ranked = sorted(self.people.values(), key=lambda v: (v.get("count", 0), v.get("last", "")), reverse=True)
        names: list[str] = []
        seen: set[str] = set()
        for v in ranked:  # one entry per person, even if an old save holds the decorated spelling
            name = clean_name(str(v["name"]))
            if name.lower() not in seen:
                seen.add(name.lower())
                names.append(name)
        return names[:limit]

    def save_people(self) -> None:
        if self._people_path and self._people_dirty:
            with self._lock:
                data, self._people_dirty = dict(self.people), False
            write_json(self._people_path, data)

    def _others(self, room: Room, friends_only: bool = False) -> list[str]:
        return [n for uid, n in room.members.items()
                if uid != self.me_id and (not friends_only or self._is_friend(uid, room.real.get(uid, n)))]

    def _call_text(self, room: Room, friends: list[str], rest: list[str]) -> str:
        """ "2 friends in Book: A, B, plus 3 others: C, D, E": friends first."""
        noun = "friend" if len(friends) == 1 else "friends"
        text = f"{len(friends)} {noun} in {room.name}: {', '.join(friends[:4])}" + (f" and {len(friends) - 4} more" if len(friends) > 4 else "")
        if rest and self.cfg.friends:  # without a friends list everyone is already listed
            text += f", plus {len(rest)} {'other' if len(rest) == 1 else 'others'}: {', '.join(rest[:3])}" + ("…" if len(rest) > 3 else "")
        return text

    def check_alerts(self) -> None:
        """One alert when enough friends are in a watched call I'm not in. If more friends join the same
        call, the notice is quietly updated (same id), at most every 30 seconds, rather than a new alert."""
        now = self._now()
        notices: list[dict[str, Any]] = []
        with self._lock:
            first, self._first_read = self._first_read, False
            for cid, room in self.rooms.items():
                everyone = self._others(room)
                friends = self._others(room, friends_only=True)
                rest = [n for n in everyone if n not in friends]
                mine = cid == self.current
                ready = len(friends) >= self.cfg.call_alert_friends and not mine
                was = self._above.get(cid, False)
                self._above[cid] = ready
                open_session = next((x for x in reversed(self.sessions) if x["cid"] == cid and not x["to"]), None)
                if open_session and not everyone:
                    open_session["to"] = now.isoformat(timespec="minutes")
                if not self.cfg.call_alert or not ready:
                    self._announced.pop(cid, None)
                    continue
                notice = {"id": f"discord-call-{cid}", "level": "quiet", "title": "Discord call",
                          "text": self._call_text(room, friends, rest), "sticky": False}
                if was and cid in self._announced:
                    # Already announced: update the notice when someone new joins, not too often.
                    known, at = self._announced[cid]
                    if set(friends) - known and now - at >= timedelta(seconds=30):
                        self._announced[cid] = (known | set(friends), now)
                        if open_session:
                            open_session["friends"] = friends[:8]
                        notices.append(notice)
                    continue
                # Not for a call that was already full when Jarvis started, nor one I just left.
                if was or first or cid == self.prev_current:
                    continue
                last = self._last_alert.get(cid)
                if last and now - last < timedelta(minutes=self.cfg.call_alert_cooldown_min):
                    continue
                self._last_alert[cid] = now
                self._announced[cid] = (set(friends), now)
                self.sessions.append({"cid": cid, "channel": room.name, "friends": friends[:8],
                                      "from": now.isoformat(timespec="minutes"), "to": ""})
                del self.sessions[:-20]
                notices.append(notice)
        for n in notices:  # outside the lock: the tile may take a moment
            self.notify("notice", **n)

    def on_notification(self, data: dict[str, Any]) -> None:
        msg: dict[str, Any] = data["message"] if isinstance(data.get("message"), dict) else {}
        author: dict[str, Any] = msg["author"] if isinstance(msg.get("author"), dict) else {}
        who = clean_name(str(author.get("global_name") or author.get("username") or data.get("title") or "someone"))
        text = " ".join(str(data.get("body") or msg.get("content") or "").split())
        if not text:
            return
        real, text = who[:60], text[:300]
        at = self._now()
        uid = str(author.get("id") or "")
        who = self._nick(uid, real)[:60]
        # Bots, webhooks and announcement posts aren't people: keep them out of the people list (and drop
        # one that got in earlier), and never turn what they say into a reminder.
        automated = bool(author.get("bot") or author.get("system") or msg.get("webhook_id"))
        if automated:
            with self._lock:
                if self.people.pop(str(author.get("id") or ""), None) is not None:
                    self._people_dirty = True
        else:
            self._see(uid, real, at)
            if uid:
                self.last_person = (uid, real)
        self.save_people()
        ask = looks_like_ask(text) and not automated
        item = {"who": who, "text": text, "when": at.isoformat(timespec="minutes"), "channel": str(data.get("channel_id") or ""), "ask": ask,
                "uid": "" if automated else uid, "real": real}
        with self._lock:
            self.messages.append(item)
            # One ask per person per half hour, and at most 5 an hour: a busy server mustn't fill the reminders.
            self._ask_stamps = [t for t in self._ask_stamps if at - t < timedelta(hours=1)]
            last = self._ask_times.get(who)
            if ask and not (last and at - last < timedelta(minutes=30)) and len(self._ask_stamps) < 5:
                self._ask_times[who] = at
                self._ask_stamps.append(at)
                self.asks.append(item)
                del self.asks[:-20]
                self._ask_n += 1
                n = self._ask_n
            else:
                ask, n = False, 0
        if ask:
            self.notify("notice", id=f"discord-ask-{n}", level="quiet", title=f"{who} on Discord", text=text, sticky=False)
            if self.cfg.asks_to_reminders and self.reminders is not None:
                try:
                    self.reminders.add(f"Answer {who} on Discord: {text}"[:150], "", source="discord")
                except Exception:
                    log.info("Discord link: couldn't add a reminder")

    # -- what the rest of Jarvis asks ---------------------------------------------------------------

    def _recent(self, items: list[dict[str, Any]] | deque[dict[str, Any]], key: str = "when") -> list[dict[str, Any]]:
        cutoff = (self._now() - timedelta(hours=KEEP_HOURS)).isoformat(timespec="minutes")
        with self._lock:
            return [i for i in items if i.get(key, "") >= cutoff]

    def briefing_section(self, now: datetime | None = None) -> dict[str, Any] | None:
        """The briefing's Discord part: {"connected", "asks", "voice", "mentions"}; None when not set up."""
        if not self.cfg.enabled:
            return None
        asks = self._recent(self.asks)[-5:]
        ask_keys = {(a["who"], a["text"]) for a in asks}
        mentions = [m for m in self._recent(self.messages) if (m["who"], m["text"]) not in ask_keys][-5:]
        row = lambda m: {k: m[k] for k in ("who", "text", "when", "channel")}  # noqa: E731
        return {"connected": self.connected, "asks": [row(a) for a in asks],
                "voice": self._recent(self.sessions, "from")[-5:], "mentions": [row(m) for m in mentions]}

    def _need(self) -> RpcClient:
        if not self.connected or self.rpc is None:
            if not self.cfg.enabled:
                raise ToolError("The Discord link is off.")
            raise ToolError("Discord isn't connected. " + ("Is the app open?" if not self.last_error.startswith("Not set up")
                                                           else "It still needs setting up."))
        return self.rpc

    def _members(self) -> dict[str, tuple[str, str]]:
        """Everyone seen in a call: user id -> (name, channel id)."""
        with self._lock:
            return {uid: (n, cid) for cid, r in self.rooms.items() for uid, n in r.members.items()}

    def command(self, action: str, name: str = "", amount: float | None = None, nickname: str = "") -> tuple[str, bool]:
        """Run a voice command. Returns (what to say, is it news)."""
        if action == "messages":
            return self._read_messages(), True
        if action in ("nickname_set", "nickname_clear", "nicknames"):  # needs no live link
            return self._nickname_command(action, name, nickname)
        rpc = self._need()
        try:
            return self._command(rpc, action, name, amount, nickname)
        except RpcError as e:
            if e.code == 5003:
                return "You're already in a call. Leave it first.", True
            raise ToolError(f"Discord said: {e}") from e

    def _command(self, rpc: RpcClient, action: str, name: str, amount: float | None, nickname: str = "") -> tuple[str, bool]:
        if action in ("mute", "unmute"):
            rpc.request("SET_VOICE_SETTINGS", {"mute": action == "mute"})
            return ("Muted in Discord." if action == "mute" else "Unmuted in Discord."), False
        if action in ("deafen", "undeafen"):
            rpc.request("SET_VOICE_SETTINGS", {"deaf": action == "deafen"})
            return ("Deafened." if action == "deafen" else "Undeafened."), False
        if action == "leave":
            if not self.current:
                return "You're not in a call.", True
            rpc.request("SELECT_VOICE_CHANNEL", {"channel_id": None})
            return "Left the call.", False
        if action == "join":
            cid = self._find_channel(name)
            rpc.request("SELECT_VOICE_CHANNEL", {"channel_id": cid})
            return f"Joining {self.watched.get(cid) or name}.", False
        if action == "who":
            return self._who(name), True
        if action == "friends_in_call":
            return self._friends_in_calls(), True
        if action == "with":
            return self._who_with(name), True
        if action in ("friend_add", "friend_remove", "friends"):
            return self._friends_command(action, name)
        if action in ("watch_server", "unwatch_server", "servers"):
            return self._servers_command(action, name)
        if action == "watch_limit":
            if amount is None or not 0 <= amount <= 500:
                raise ToolError("Give a number from 0 to 500. 0 means no limit.")
            if self.save_setting is None:
                raise ToolError("I can't save that here.")
            self.save_setting("discord.watch_limit", int(amount))
            self.reload_watch()
            return ("No limit on watched channels now." if not amount else f"Watching at most {int(amount)} channels."), True
        if action == "friend_volume":
            if amount is None or not 0 <= amount <= 200:
                raise ToolError("Give a volume from 0 to 200 percent.")
            uid, who = self._find_member(name)
            rpc.request("SET_USER_VOICE_SETTINGS", {"user_id": uid, "volume": int(amount)})
            return f"{who} at {int(amount)} percent.", False
        raise ToolError("I don't know that Discord action.")

    def _find_channel(self, name: str) -> str:
        names = {n: c for c, n in self.watched.items()}
        hit = fuzzy.best_match(name, names) if name.strip() else None
        if not hit:
            raise ToolError("I only know the voice channels you set me to watch." if self.watched else
                            "No voice channels are set up. Add servers under [discord] watch_servers.")
        return names[hit[0]]

    def _find_member(self, name: str) -> tuple[str, str]:
        people = {n: uid for uid, (n, _c) in self._members().items() if uid != self.me_id}
        with self._lock:
            for r in self.rooms.values():  # their Discord name works as well as the nickname
                people.update({real: uid for uid, real in r.real.items() if uid != self.me_id})
        pron = _is_pronoun(name)
        if pron and self.last_person and self.last_person[0] in people.values():
            uid = self.last_person[0]
            return uid, next(n for n, u in people.items() if u == uid)
        hit = fuzzy.best_match(name, people) if name.strip() and not pron else None
        if not hit:
            raise ToolError(f"I don't see {name or 'them'} in a call.")
        return people[hit[0]], hit[0]

    def _friends_command(self, action: str, name: str) -> tuple[str, bool]:
        names = [str(x) for x in self.cfg.friends]
        if action == "friends":
            return (f"Your Discord friends list has {_join(names)}." if names else
                    "No friends list yet, so the call alert counts everyone. Say add everyone in a call as friends."), True
        if self.save_setting is None:
            raise ToolError("I can't save that here.")
        if action == "friend_remove":
            hit = fuzzy.best_match(name, names) if name.strip() else None
            if not hit:
                raise ToolError(f"{name or 'That person'} isn't on your friends list.")
            self.save_setting("discord.friends", [n for n in names if n != hit[0]])
            return f"Removed {hit[0]}.", False
        # friend_add: a call's name adds everyone in it; otherwise one person seen in a call or before
        with self._lock:
            rooms = list(self.rooms.values())
        room_hit = fuzzy.best_match(name, [r.name for r in rooms]) if name.strip() else None
        if room_hit:
            room = next(r for r in rooms if r.name == room_hit[0])
            added = [room.real.get(uid, n) for uid, n in room.members.items() if uid != self.me_id]
        else:
            seen = {n: u for r in rooms for u, n in r.real.items() if u != self.me_id}
            seen.update({n: u for r in rooms for u, n in r.members.items() if u != self.me_id})
            seen.update({v["name"]: k for k, v in self.people.items() if k != self.me_id})
            pron = _is_pronoun(name)
            hit = fuzzy.best_match(name, seen) if name.strip() and not pron else None
            if pron and self.last_person:
                added = [self.last_person[1]]
            elif not hit:
                raise ToolError(f"I don't see {name or 'them'} in a call. Name a person or a call I can see.")
            else:  # always the Discord name, even if they were asked for by nickname
                uid = seen[hit[0]]
                added = [next((r.real[uid] for r in rooms if uid in r.real), None) or clean_name(str(self.people.get(uid, {}).get("name", hit[0])))]
        have = {n.lower() for n in names}
        new = [n for n in added if n.lower() not in have]
        if not new:
            return "They're already on your friends list.", False
        self.save_setting("discord.friends", names + new)
        return f"Added {', '.join(new[:5])}" + (f" and {len(new) - 5} more" if len(new) > 5 else "") + " as friends.", True

    def _servers_command(self, action: str, name: str) -> tuple[str, bool]:
        """Start or stop monitoring a server by (roughly) its name, and say which one was meant."""
        watching = list(self.cfg.watch_servers)
        if action == "servers":
            if not watching:
                return "I'm not monitoring any servers.", True
            return f"I'm monitoring {_join(watching)}.", True
        if not name.strip():
            raise ToolError("Which server?")
        if action == "watch_server":
            hit = fuzzy.best_match(name, self.server_names(), min_score=0.6)
            if not hit:
                mine = self.server_names()
                raise ToolError(f"I can't find a server like {name}." + (f" You're in {_join(mine[:6])}." if mine else ""))
            if hit[0] in watching:
                return f"I'm already monitoring {hit[0]}.", True
            new = watching + [hit[0]]
            said = f"Now monitoring {hit[0]}."
        else:
            hit = fuzzy.best_match(name, watching, min_score=0.6)
            if not hit:
                raise ToolError(f"I'm not monitoring a server like {name}.")
            new = [w for w in watching if w != hit[0]]
            said = f"Stopped monitoring {hit[0]}."
        if self.save_servers is None:
            raise ToolError("I can't save that here.")
        self.save_servers(new)  # writes config.toml and updates the live setting
        self.reload_watch()
        return said, True

    def _target(self, name: str) -> tuple[str, str]:
        """Who a nickname command means: "that person" is the one just mentioned; otherwise a name or nickname
        of someone in a call, a message, or the people Jarvis has seen. Returns (user id, Discord name)."""
        if _is_pronoun(name):
            if self.last_person:
                return self.last_person
            raise ToolError("Who do you mean? Say their name, or ask who's in a call or read your messages first.")
        labels: dict[str, str] = {}
        real: dict[str, str] = {}
        with self._lock:
            for uid, p in self.people.items():
                real[uid] = clean_name(str(p.get("name", uid)))
            for r in self.rooms.values():
                for uid, n in r.real.items():
                    real.setdefault(uid, n)
        for uid, n in real.items():
            labels[n] = uid
            nick = self._nick(uid, n)
            if nick != n:
                labels[nick] = uid
        for k, v in self.cfg.nicknames.items():  # a nickname set by hand under a name
            if k in real:
                labels[v] = k
        hit = fuzzy.best_match(name, labels) if name.strip() else None
        if not hit:
            raise ToolError(f"I don't know who {name or 'that'} is. Say their name as it shows in Discord.")
        uid = labels[hit[0]]
        return uid, real.get(uid, hit[0])

    def _nickname_command(self, action: str, name: str, nickname: str) -> tuple[str, bool]:
        if action == "nicknames":
            with self._lock:
                names = {uid: clean_name(str(p.get("name", uid))) for uid, p in self.people.items()}
            pairs = [f"{v} for {names.get(k, k)}" for k, v in self.cfg.nicknames.items()]
            return (f"You call {_join(pairs)}." if pairs else "You haven't given anyone a nickname yet."), True
        if self.save_setting is None:
            raise ToolError("I can't save that here.")
        uid, real = self._target(name)
        key = clean_name(real).lower()
        keep = {k: v for k, v in self.cfg.nicknames.items() if k != uid and clean_name(k).lower() != key}
        if action == "nickname_clear":
            if len(keep) == len(self.cfg.nicknames):
                return f"I wasn't using a nickname for {real}.", True
            self.save_setting("discord.nicknames", keep)
            return f"Okay, back to calling them {real}.", True
        nick = " ".join(nickname.split())[:40]
        if not nick:
            raise ToolError("What should I call them?")
        keep[uid] = nick
        self.save_setting("discord.nicknames", keep)
        self.last_person = (uid, real)
        return f"Okay, I'll call {real} {nick}.", True

    def _guild_name(self, room: Room) -> str:
        return next((g["name"] for g in self.guilds if g["id"] == room.guild), "")

    @staticmethod
    def _are(names: list[str], place: str) -> str:
        return f"{_join(names)} {'is' if len(names) == 1 else 'are'} in {place}"

    def _friends_in_calls(self) -> str:
        """ "Yes, Freya is in Book with two others." Friends only; the others are just counted."""
        if not self.cfg.friends:
            return ("You haven't told me who your friends are yet. Pick them in settings, or say add everyone "
                    "in a call as friends.")
        with self._lock:
            rooms = list(self.rooms.values())
        parts: list[str] = []
        for r in rooms:
            fr = self._others(r, friends_only=True)
            if not fr:
                continue
            rest = len(self._others(r)) - len(fr)
            if len(fr) == 1 and not parts:  # "who is she with?" afterwards means this person
                uid = next((u for u, n in r.members.items() if n == fr[0]), "")
                if uid:
                    self.last_person = (uid, r.real.get(uid, fr[0]))
            parts.append(self._are(fr, r.name) + (f" with {_count_word(rest)} other{'s' if rest != 1 else ''}" if rest else ""))
        if not parts:
            return "No, none of your friends are in a call I can see."
        more = f", and {_count_word(len(parts) - 3)} more calls" if len(parts) > 3 else ""
        shown = parts[:3]
        return "Yes, " + (", and ".join(shown) if len(shown) < 3 else ", ".join(shown[:-1]) + ", and " + shown[-1]) + more + "."

    def _who_with(self, name: str) -> str:
        with self._lock:
            rooms = list(self.rooms.values())
        people = {n: (r, uid) for r in rooms for uid, n in r.real.items() if uid != self.me_id}
        people.update({n: (r, uid) for r in rooms for uid, n in r.members.items() if uid != self.me_id})  # nicknames too
        if _is_pronoun(name) and self.last_person:
            hit = next(((n, v) for n, v in people.items() if v[1] == self.last_person[0]), None)
        else:
            m = fuzzy.best_match(name, people) if name.strip() else None
            hit = (m[0], people[m[0]]) if m else None
        if not hit:
            raise ToolError(f"I don't see {name or 'them'} in a call.")
        room, uid = hit[1]
        who = room.members.get(uid, hit[0])
        self.last_person = (uid, room.real.get(uid, who))
        others = [n for u, n in room.members.items() if u != self.me_id and u != uid]
        if not others:
            return f"{who} is on their own in {room.name}."
        return f"{who} is in {room.name} with {_join(others)}."

    def _who(self, name: str = "") -> str:
        """Everyone, not just friends. No name: the call I'm in, else every watched call. "anyone": every
        call. A server name: that server's calls (or a channel name: that channel)."""
        with self._lock:
            rooms = dict(self.rooms)
        scope = ""
        if not name.strip():
            mine = rooms.get(self.current)
            if mine:
                others = self._others(mine)
                return f"{self._are(others, mine.name)}." if others else f"Nobody else is in {mine.name}."
        elif name.strip().lower() not in ("anyone", "everyone", "anybody", "all", "any"):
            guild = fuzzy.best_match(name, self.server_names(), min_score=0.6)
            if guild:
                scope = guild[0]
                rooms = {c: r for c, r in rooms.items() if self._guild_name(r) == guild[0]}
            else:
                room_hit = fuzzy.best_match(name, [r.name for r in rooms.values()], min_score=0.6)
                if not room_hit:
                    raise ToolError(f"I don't know a server or call like {name}.")
                scope = room_hit[0]
                rooms = {c: r for c, r in rooms.items() if r.name == room_hit[0]}
        busy = [(r.name, self._others(r)) for r in rooms.values() if self._others(r)]
        if not busy:
            return (f"Nobody is in a call in {scope}." if scope else
                    "Nobody is in the calls I watch." if self.watched else "I'm not watching any calls.")
        text = ", and ".join(self._are(o, n) for n, o in busy[:4])
        return (f"In {scope}, " if scope and len(busy) > 1 else "") + text + "."

    def _read_messages(self) -> str:
        if not self.cfg.read_messages:
            return "Reading Discord messages is turned off."
        recent = self._recent(self.messages)[-3:]
        if not recent:
            return "No new Discord messages."
        if recent[-1].get("uid"):
            self.last_person = (recent[-1]["uid"], recent[-1].get("real") or recent[-1]["who"])
        return " ".join(f"{m['who']} says {m['text']}." for m in recent)

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {"connected": self.connected, "me": self.me_name, "in_call": self.current,
                    "watched": dict(self.watched), "saw_voice_events": self.saw_voice_events,
                    "rooms": {r.name: len(r.members) for r in self.rooms.values()},
                    "messages_kept": len(self.messages), "last_error": self.last_error,
                    "watch_count": len(self.watched), "subscribe_errors": list(self.subscribe_errors),
                    "friends": len(self.cfg.friends), "people_seen": len(self.people)}


_PRONOUNS = {"", "him", "her", "them", "he", "she", "they", "that person", "this person", "that guy", "that girl",
             "that one", "that user", "that friend", "the person", "that dude", "this guy"}


def _is_pronoun(name: str) -> bool:
    return name.strip().lower().rstrip(".") in _PRONOUNS


def _join(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


# Letters from other alphabets that are drawn like a Latin letter. Used only inside a word that already
# mixes in plain Latin letters, so a real Greek or Russian name is left alone.
_LOOKALIKE = {
    0x391: "A",
    0x392: "B",
    0x395: "E",
    0x396: "Z",
    0x397: "H",
    0x399: "I",
    0x39a: "K",
    0x39c: "M",
    0x39d: "N",
    0x39f: "O",
    0x3a1: "P",
    0x3a4: "T",
    0x3a5: "Y",
    0x3a7: "X",
    0x3b1: "a",
    0x3b5: "e",
    0x3b9: "i",
    0x3ba: "k",
    0x3bd: "v",
    0x3bf: "o",
    0x3c1: "p",
    0x3c4: "t",
    0x3c5: "u",
    0x3c7: "x",
    0x3c9: "w",
    0x410: "A",
    0x412: "B",
    0x415: "E",
    0x41a: "K",
    0x41c: "M",
    0x41d: "H",
    0x41e: "O",
    0x420: "P",
    0x421: "C",
    0x422: "T",
    0x425: "X",
    0x430: "a",
    0x435: "e",
    0x43e: "o",
    0x440: "p",
    0x441: "c",
    0x443: "y",
    0x445: "x",
    0x455: "s",
    0x456: "i",
    0x458: "j",
    0x461: "w",
    0x460: "W",
    0x251: "a",
    0x192: "f",
    0x142: "l",
    0x141: "L",
    0xf8: "o",
    0xd8: "O",
    0x111: "d",
    0x110: "D",
    0x131: "i",
    0x261: "g",
    0x280: "r",
    0x274: "n",
    0x1d00: "a",
    0x299: "b",
    0x1d04: "c",
    0x1d05: "d",
    0x1d07: "e",
    0x262: "g",
    0x29c: "h",
    0x1d0a: "j",
    0x1d0b: "k",
    0x29f: "l",
    0x1d0d: "m",
    0x1d0f: "o",
    0x1d18: "p",
    0xa731: "s",
    0x1d1b: "t",
    0x1d1c: "u",
    0x1d20: "v",
    0x1d21: "w",
    0x28f: "y",
    0x1d22: "z",
}


def _unlook(word: str) -> str:
    """Swap look-alike letters for Latin ones, but only in a word that mixes them with plain Latin letters."""
    if any(c.isascii() and c.isalpha() for c in word) and any(ord(c) in _LOOKALIKE for c in word):
        return word.translate(_LOOKALIKE)
    return word


def clean_name(text: str) -> str:
    """A name as it is said and shown: fancy lettering becomes plain ("𝐋𝐢𝐯𝐢𝐧𝐠 𝐑𝐨𝐨𝐦" -> "Living Room") and
    decoration is dropped ("† Freya †" -> "Freya"). Falls back to the original if nothing is left."""
    plain = " ".join(_unlook(w) for w in unicodedata.normalize("NFKC", text).split())
    kept = "".join(c if (c.isalnum() or c in " -_.'&") else " " for c in plain)
    out = " ".join(kept.split()).strip(" -_.")
    return out or text.strip()


def _count_word(n: int) -> str:
    words = ["no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"]
    return words[n] if 0 <= n < len(words) else str(n)


def _room(data: dict[str, Any], fallback: str = "", nick: Callable[[str, str], str] | None = None) -> Room:
    members: dict[str, str] = {}
    real: dict[str, str] = {}
    for vs in data.get("voice_states") or []:
        user = vs.get("user") if isinstance(vs, dict) else None
        if isinstance(user, dict) and user.get("id"):
            uid = str(user["id"])
            real[uid] = clean_name(str(vs.get("nick") or user.get("global_name") or user.get("username") or "someone"))
            members[uid] = nick(uid, real[uid]) if nick else real[uid]
    return Room(name=clean_name(str(data.get("name") or fallback or "a call")), guild=str(data.get("guild_id") or ""),
                members=members, real=real)
