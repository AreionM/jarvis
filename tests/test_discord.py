"""The Discord link against a fake Discord (a socket speaking the same frames). Nothing here has
touched a real Discord client."""

import socket
import threading
import time
from datetime import datetime, timedelta

import pytest

from jarvis import discordlink as dl
from jarvis.config import DEFAULT_CONFIG_PATH, DiscordConfig, load_config
from jarvis.discordrpc import CLOSE, FRAME, PING, PONG, RpcClient, RpcError, SocketTransport, encode, read_frame
from jarvis.router import fast_path
from jarvis.tools import Toolbox
from jarvis.tools.base import ToolError

ME = {"id": "1", "username": "aaron"}


def vs(uid, name):
    return {"user": {"id": uid, "username": name}, "nick": name}


class FakeDiscord:
    """Answers commands from `replies`, records them, and can push events."""

    def __init__(self, replies=None):
        a, b = socket.socketpair()
        self.sock = SocketTransport(b)
        self.t = SocketTransport(a)
        self.replies = {"AUTHENTICATE": {"user": ME}, "GET_SELECTED_VOICE_CHANNEL": {}, **(replies or {})}
        self.seen = []
        self.pongs = []
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def push(self, evt, data):
        self.t.write(encode(FRAME, {"cmd": "DISPATCH", "evt": evt, "data": data}))

    def _serve(self):
        try:
            op, hello = read_frame(self.t)  # handshake
            self.t.write(encode(FRAME, {"cmd": "DISPATCH", "evt": "READY", "data": {"v": 1}}))
            while True:
                op, msg = read_frame(self.t)
                if op == PONG:
                    self.pongs.append(msg)
                if op != FRAME:
                    continue
                self.seen.append((msg["cmd"], msg.get("args"), msg.get("evt")))
                r = self.replies.get(msg["cmd"], {})
                if r is None:
                    continue  # never answers
                if isinstance(r, Exception):
                    self.t.write(encode(FRAME, {"cmd": msg["cmd"], "evt": "ERROR", "nonce": msg["nonce"],
                                                "data": {"code": getattr(r, "code", 1), "message": str(r)}}))
                else:
                    self.t.write(encode(FRAME, {"cmd": msg["cmd"], "nonce": msg["nonce"], "data": r}))
        except (RpcError, OSError):
            pass


def wait_for(cond, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_frames_round_trip_and_ping():
    a, b = socket.socketpair()
    ta, tb = SocketTransport(a), SocketTransport(b)
    ta.write(encode(FRAME, {"x": 1}))
    assert read_frame(tb) == (FRAME, {"x": 1})
    tb.write(encode(PING, {"n": 1}))
    assert read_frame(ta) == (PING, {"n": 1})


def test_request_matches_nonce_and_raises_errors():
    fake = FakeDiscord({"GET_CHANNEL": {"id": "9"}, "SELECT_VOICE_CHANNEL": RpcError("busy", 5003)})
    rpc = RpcClient(fake.sock)
    rpc.connect("123")
    assert rpc.request("GET_CHANNEL", {"channel_id": "9"}) == {"id": "9"}
    with pytest.raises(RpcError) as e:
        rpc.request("SELECT_VOICE_CHANNEL", {"channel_id": "9"})
    assert e.value.code == 5003
    rpc.close()
    with pytest.raises(RpcError):
        rpc.request("GET_CHANNEL")


def test_ping_gets_pong_and_close_ends_link():
    fake = FakeDiscord()
    closed = []
    rpc = RpcClient(fake.sock, on_close=closed.append)
    rpc.connect("123")
    fake.t.write(encode(PING, {"hi": 1}))
    assert wait_for(lambda: fake.pongs == [{"hi": 1}])
    fake.t.write(encode(CLOSE, {"message": "bye"}))
    assert wait_for(lambda: closed) and closed == ["bye"]


def test_pending_request_fails_when_connection_drops():
    fake = FakeDiscord({"SLOW": None})
    rpc = RpcClient(fake.sock)
    rpc.connect("123")
    threading.Timer(0.2, fake.t.close).start()
    with pytest.raises(RpcError):
        rpc.request("SLOW", timeout=3)


# -- the link -------------------------------------------------------------------------------------


NOW = datetime(2026, 12, 22, 20, 0)


def link(cfg=None, notify=None, reminders=None, now=lambda: NOW, fake=None):
    fake = fake or FakeDiscord()
    keys = {"discord_client_id": "cid", "discord_client_secret": "sec", "discord_refresh_token": "old"}
    cfg = cfg or DiscordConfig(enabled=True)
    lk = dl.DiscordLink(cfg, notify=notify or (lambda *a, **k: None), reminders=reminders, connect=lambda: fake.sock,
                        get=keys.get, put=keys.__setitem__, now=now, retry_s=60)
    lk.keys = keys
    return lk, fake


def connect(lk, fake):
    """Skip OAuth (a network call): authenticate straight on the fake."""
    rpc = RpcClient(fake.sock, on_event=lk._on_event)
    lk.rpc = rpc
    rpc.connect("cid")
    lk.me_id, lk.me_name = "1", "aaron"
    lk._setup_subscriptions(rpc)
    return rpc


@pytest.mark.parametrize("text,yes", [
    ("wanna game tonight?", True), ("you up for some Helldivers later", True), ("anyone want to play?", True),
    ("hop on vc", True), ("lol that was great", False), ("did you see the game last night", False), ("ok", False),
])
def test_ask_detection(text, yes):
    assert dl.looks_like_ask(text) is yes


def test_notification_keeps_message_and_makes_reminder_once(tmp_path):
    from jarvis.reminders import Reminders

    rem = Reminders(tmp_path / "r.json", now=lambda: NOW)
    seen = []
    lk, _ = link(notify=lambda kind, **d: seen.append((kind, d)), reminders=rem)
    note = {"channel_id": "5", "title": "Sam", "body": "wanna game tonight?",
            "message": {"content": "wanna game tonight?", "author": {"username": "sam"}}}
    lk.on_notification(note)
    lk.on_notification(note)  # the same message twice: still one reminder and one notice
    assert len(lk.messages) == 2 and len(lk.asks) == 1
    assert len(seen) == 1 and seen[0][1]["level"] == "quiet"
    items = rem.open()
    assert len(items) == 1 and items[0].source == "discord" and "sam" in items[0].text


def test_messages_off_keeps_nothing_and_reading_says_so():
    lk, _ = link(DiscordConfig(enabled=True, read_messages=False))
    assert "turned off" in lk._read_messages()


def test_read_messages_and_briefing_section():
    lk, _ = link()
    lk.on_notification({"title": "Kim", "body": "patch is out"})
    lk.on_notification({"title": "Sam", "body": "wanna game tonight?"})
    assert lk._recent(lk.messages) and "Kim says patch is out" in lk._read_messages()
    sec = lk.briefing_section()
    assert sec["asks"][0]["who"] == "Sam" and sec["mentions"][0]["who"] == "Kim" and sec["connected"] is False
    assert dl.DiscordLink(DiscordConfig(), ).briefing_section() is None  # off: no section


def test_old_messages_age_out():
    clock = [NOW]
    lk, _ = link(now=lambda: clock[0])
    lk.on_notification({"title": "Kim", "body": "hello there"})
    clock[0] = NOW + timedelta(hours=25)
    assert lk.briefing_section()["mentions"] == []


def test_call_alert_fires_once_at_three_friends_and_not_when_i_am_in_it():
    seen = []
    chan = {"id": "20", "name": "Squad", "voice_states": [vs("2", "A"), vs("3", "B")]}
    fake = FakeDiscord({"GET_CHANNEL": chan})
    lk, _ = link(DiscordConfig(enabled=True, watch_channels=["20"], call_alert_friends=3), notify=lambda k, **d: seen.append(d), fake=fake)
    rpc = connect(lk, fake)
    assert lk.watched == {"20": "20"}
    lk.read_rooms(rpc)
    assert seen == []  # two friends: below the threshold of three
    chan["voice_states"].append(vs("4", "C"))
    lk.read_rooms(rpc)
    assert len(seen) == 1 and "3 friends in Squad" in seen[0]["text"] and seen[0]["level"] == "quiet"
    lk.read_rooms(rpc)  # still three: no second alert
    assert len(seen) == 1
    # I'm one of the people there: never an alert for the call I'm in
    lk2, fake2 = link(DiscordConfig(enabled=True, watch_channels=["20"], call_alert_friends=3), notify=lambda k, **d: seen.append(d),
                      fake=FakeDiscord({"GET_CHANNEL": chan,
                                        "GET_SELECTED_VOICE_CHANNEL": {"id": "20", "name": "Squad", "voice_states": chan["voice_states"]}}))
    seen.clear()
    lk2.read_rooms(connect(lk2, fake2))
    assert seen == []


def test_alert_cooldown_and_session_record():
    clock = [NOW]
    seen = []
    chan = {"id": "20", "name": "Squad", "voice_states": []}
    fake = FakeDiscord({"GET_CHANNEL": chan})
    lk, _ = link(DiscordConfig(enabled=True, watch_channels=["20"], call_alert_friends=3), notify=lambda k, **d: seen.append(d),
                 now=lambda: clock[0], fake=fake)
    rpc = connect(lk, fake)
    lk.read_rooms(rpc)  # the first look never alerts
    chan["voice_states"] = [vs("2", "A"), vs("3", "B"), vs("4", "C")]
    lk.read_rooms(rpc)
    chan["voice_states"] = []
    clock[0] = NOW + timedelta(minutes=10)
    lk.read_rooms(rpc)  # everyone left: the session closes
    assert lk.sessions[0]["to"] and len(seen) == 1
    chan["voice_states"] = [vs("2", "A"), vs("3", "B"), vs("4", "C")]
    clock[0] = NOW + timedelta(minutes=15)
    lk.read_rooms(rpc)  # back within the cooldown: no new alert
    assert len(seen) == 1
    chan["voice_states"] = []
    lk.read_rooms(rpc)
    clock[0] = NOW + timedelta(minutes=60)
    chan["voice_states"] = [vs("2", "A"), vs("3", "B"), vs("4", "C")]
    lk.read_rooms(rpc)
    assert len(seen) == 2


def test_voice_state_event_triggers_a_reread_off_the_reader_thread():
    chan = {"id": "20", "name": "Squad", "voice_states": []}
    fake = FakeDiscord({"GET_CHANNEL": chan})
    lk, _ = link(DiscordConfig(enabled=True, watch_channels=["20"], call_alert_friends=3), fake=fake)
    rpc = connect(lk, fake)
    threading.Thread(target=lk._worker, args=(rpc,), daemon=True).start()
    chan["voice_states"] = [vs("2", "A")]
    fake.push("VOICE_STATE_CREATE", {"user": {"id": "2"}})
    assert wait_for(lambda: lk.rooms.get("20") and len(lk.rooms["20"].members) == 1)
    assert lk.saw_voice_events
    rpc.close()


def test_watch_servers_finds_voice_channels_and_caps_at_the_limit():
    chans = [{"id": str(i), "name": f"v{i}", "type": 2} for i in range(14)] + [{"id": "t", "name": "text", "type": 0}]
    fake = FakeDiscord({"GET_GUILDS": {"guilds": [{"id": "g1", "name": "My Squad"}, {"id": "g2", "name": "Other"}]},
                        "GET_CHANNELS": {"channels": chans}})
    lk, _ = link(DiscordConfig(enabled=True, watch_servers=["my squad"], watch_limit=10), fake=fake)
    connect(lk, fake)
    assert len(lk.watched) == 10 and "t" not in lk.watched
    assert [c for c in fake.seen if c[0] == "GET_CHANNELS"][0][1] == {"guild_id": "g1"}


def test_commands_send_the_right_requests():
    chan = {"id": "20", "name": "Squad", "voice_states": [vs("2", "Alex"), vs("3", "Bo")]}
    fake = FakeDiscord({"GET_CHANNEL": chan})
    lk, _ = link(DiscordConfig(enabled=True, watch_channels=["20"], call_alert_friends=3), fake=fake)
    rpc = connect(lk, fake)
    lk.watched = {"20": "Squad"}
    lk.read_rooms(rpc)
    assert lk.command("mute")[0] == "Muted in Discord."
    assert lk.command("undeafen")[0] == "Undeafened."
    assert lk.command("join", "squad")[0] == "Joining Squad."
    assert lk.command("friend_volume", "alex", 150)[0] == "Alex at 150 percent."
    assert lk.command("who")[0] == "Alex and Bo are in Squad."
    sent = {(c, str(a)) for c, a, _ in fake.seen}
    assert ("SET_VOICE_SETTINGS", "{'mute': True}") in sent
    assert ("SELECT_VOICE_CHANNEL", "{'channel_id': '20'}") in sent
    assert ("SET_USER_VOICE_SETTINGS", "{'user_id': '2', 'volume': 150}") in sent
    with pytest.raises(ToolError):
        lk.command("friend_volume", "alex", 500)
    with pytest.raises(ToolError):
        lk.command("friend_volume", "nobody here", 50)
    assert lk.command("leave") == ("You're not in a call.", True)


def test_join_while_in_a_call_says_so():
    fake = FakeDiscord({"SELECT_VOICE_CHANNEL": RpcError("already", 5003)})
    lk, _ = link(fake=fake)
    connect(lk, fake)
    lk.watched = {"20": "Squad"}
    assert "already in a call" in lk.command("join", "squad")[0]


def test_commands_when_not_connected():
    lk, _ = link()
    with pytest.raises(ToolError, match="isn't connected"):
        lk.command("mute")
    with pytest.raises(ToolError, match="off"):
        dl.DiscordLink(DiscordConfig()).command("mute")


def test_setup_state_lists_what_is_missing():
    s = dl.setup_state({"discord_client_id": "x"}.get)
    assert not s.ready and len(s.missing) == 2
    assert dl.setup_state({"discord_client_id": "x", "discord_client_secret": "y", "discord_refresh_token": "z"}.get).ready


def test_login_exchanges_the_code_and_saves_the_refresh_token(monkeypatch):
    fake = FakeDiscord({"AUTHORIZE": {"code": "abc"}})
    posted = []

    def exchange(http, cid, secret, code, redirect):
        posted.append((cid, secret, code, redirect))
        return {"access_token": "tok", "refresh_token": "ref"}

    monkeypatch.setattr(dl, "exchange_code", exchange)
    saved = {}
    keys = {"discord_client_id": "cid", "discord_client_secret": "sec"}
    who = dl.login(DiscordConfig(), connect=lambda: fake.sock, http=object(), get=keys.get, put=saved.__setitem__)
    assert who == "aaron" and saved == {"discord_refresh_token": "ref"}
    assert posted == [("cid", "sec", "abc", "http://127.0.0.1")]
    assert fake.seen[0][1]["scopes"] == dl.SCOPES
    with pytest.raises(ToolError):
        dl.login(DiscordConfig(), connect=lambda: fake.sock, get={}.get, put=saved.__setitem__)


# -- wiring ---------------------------------------------------------------------------------------


def test_config_validation():
    with pytest.raises(ValueError):
        DiscordConfig(call_alert_friends=0)
    cfg = load_config(DEFAULT_CONFIG_PATH)
    assert cfg.discord.enabled is False


@pytest.mark.parametrize("text,action", [
    ("leave the call", "leave"), ("leave discord", "leave"), ("who's in the call", "who"),
    ("read my discord messages", "messages"), ("any new discord messages", "messages"),
])
def test_fast_path(text, action):
    call = fast_path(text)
    assert call and call.name == "discord" and call.args["action"] == action


def test_tool_only_exists_when_enabled_and_runs_through_the_toolbox():
    cfg = load_config(DEFAULT_CONFIG_PATH)
    assert "discord" not in {d["name"] for d in Toolbox(cfg).definitions()}
    cfg.discord.enabled = True
    box = Toolbox(cfg)
    assert "discord" in {d["name"] for d in box.definitions()}
    assert not box.run("discord", {"action": "mute"}).ok  # no link running yet
    lk, fake = link()
    connect(lk, fake)
    box.set_discord(lk)
    r = box.run("discord", {"action": "mute"})
    assert r.ok and r.message == "Muted in Discord."


def test_briefing_gets_discord_section_and_spoken_line(tmp_path):
    from jarvis.briefing.build import Sources, build
    from jarvis.config import BriefingConfig

    lk, _ = link()
    lk.on_notification({"title": "Sam", "body": "wanna game tonight?"})
    lk.rpc = None
    src = Sources(discord=lk, log_dir=tmp_path, overrides={"weather": lambda t: None, "games": lambda t: None,
                                                          "news": lambda t: None})
    issue = build(BriefingConfig(location="off"), src, now=NOW, kind="daily", clock24=True)
    assert issue["discord"]["asks"][0]["who"] == "Sam"
    assert "Sam asked about playing on Discord." in issue["spoken"]
    off = build(BriefingConfig(location="off"), Sources(log_dir=tmp_path, overrides=src.overrides), now=NOW, kind="daily", clock24=True)
    assert off["discord"] == {"connected": False}


def test_a_call_already_full_at_start_does_not_alert():
    seen = []
    chan = {"id": "20", "name": "Squad", "voice_states": [vs("2", "A"), vs("3", "B"), vs("4", "C")]}
    fake = FakeDiscord({"GET_CHANNEL": chan})
    lk, _ = link(DiscordConfig(enabled=True, watch_channels=["20"], call_alert_friends=3), notify=lambda k, **d: seen.append(d), fake=fake)
    rpc = connect(lk, fake)
    lk.read_rooms(rpc)
    lk.read_rooms(rpc)
    assert seen == []


def test_leaving_a_full_call_does_not_alert_for_it():
    seen = []
    full = [vs("1", "aaron"), vs("2", "A"), vs("3", "B"), vs("4", "C")]
    chan = {"id": "20", "name": "Squad", "voice_states": full}
    fake = FakeDiscord({"GET_CHANNEL": chan, "GET_SELECTED_VOICE_CHANNEL": {"id": "20", "name": "Squad", "voice_states": full}})
    lk, _ = link(DiscordConfig(enabled=True, watch_channels=["20"], call_alert_friends=3), notify=lambda k, **d: seen.append(d), fake=fake)
    rpc = connect(lk, fake)
    lk.read_rooms(rpc)
    fake.replies["GET_SELECTED_VOICE_CHANNEL"] = {}
    lk.read_rooms(rpc)  # I left; the others are still there
    assert seen == []


def test_asks_are_limited_per_person_and_per_hour(tmp_path):
    from jarvis.reminders import Reminders

    clock = [NOW]
    rem = Reminders(tmp_path / "r.json", now=lambda: NOW)
    lk, _ = link(reminders=rem, now=lambda: clock[0])
    for i in range(3):  # one chatty friend: one reminder
        lk.on_notification({"title": "Sam", "body": f"wanna game tonight? ({i})"})
    assert len(rem.open()) == 1
    for name in "ABCDEFG":  # a busy server: at most 5 in the hour
        lk.on_notification({"title": name, "body": "wanna game tonight?"})
    assert len(rem.open()) == 5
    clock[0] = NOW + timedelta(hours=2)
    lk.on_notification({"title": "Sam", "body": "wanna game later?"})
    assert len(rem.open()) == 6


def test_discord_never_spends_the_sign_in_when_discord_is_closed():
    from jarvis.discordrpc import RpcError as E

    def closed():
        raise E("Discord isn't running.")

    lk, _ = link()
    lk._connect = closed
    lk._http = None
    with pytest.raises(E):
        lk._session()
    assert lk.keys["discord_refresh_token"] == "old"  # not touched, no token request made


def test_failed_session_closes_the_connection(monkeypatch):
    fake = FakeDiscord()
    lk, _ = link(fake=fake)
    lk._connect = lambda: fake.sock

    def refused(*a, **k):
        raise RpcError("no", 400)

    monkeypatch.setattr(dl, "refresh_token", refused)
    with pytest.raises(RpcError):
        lk._session()
    assert lk.rpc is not None and lk.rpc.closed.is_set()


def test_a_failed_write_becomes_an_rpc_error():
    fake = FakeDiscord()
    rpc = RpcClient(fake.sock)
    rpc.connect("123")
    fake.sock.close()
    with pytest.raises(RpcError):
        rpc.request("GET_CHANNEL")


def test_reading_messages_aloud_stays_out_of_the_log_and_claudes_context(tmp_path):
    from jarvis.commandlog import CommandLog
    from jarvis.commands import CommandHandler

    cfg = load_config(DEFAULT_CONFIG_PATH)
    cfg.discord.enabled = True
    box = Toolbox(cfg)
    lk, _ = link()
    lk.on_notification({"title": "Kim", "body": "my secret plan"})
    box.set_discord(lk)
    log = CommandLog(tmp_path / "c.jsonl")
    h = CommandHandler(box, commands=log)
    o = h.process("read my discord messages")
    assert "secret plan" in o.reply and h._recent == []
    h.log(o)
    text = (tmp_path / "c.jsonl").read_text(encoding="utf-8")
    assert "read my discord messages" in text and "secret plan" not in text


def test_watching_takes_turns_between_servers():
    big = [{"id": f"a{i}", "name": f"a{i}", "type": 2} for i in range(12)]
    small = [{"id": "b0", "name": "b0", "type": 2}, {"id": "b1", "name": "b1", "type": 2}]

    fake = FakeDiscord({"GET_GUILDS": {"guilds": [{"id": "g1", "name": "Big"}, {"id": "g2", "name": "Small"}]}})
    answers = {"g1": big, "g2": small}

    lk, _ = link(DiscordConfig(enabled=True, watch_servers=["Big", "Small"], watch_limit=10), fake=fake)
    rpc = RpcClient(fake.sock, on_event=lk._on_event)
    rpc.connect("cid")
    real = rpc.request
    rpc.request = lambda cmd, args=None, **kw: ({"channels": answers[args["guild_id"]]} if cmd == "GET_CHANNELS" else real(cmd, args, **kw))
    lk.guilds = lk._read_guilds(rpc)
    watched = lk._resolve_watched(rpc)
    assert len(watched) == 10 and "b0" in watched and "b1" in watched


def test_refused_subscriptions_are_recorded():
    fake = FakeDiscord({"SUBSCRIBE": RpcError("too many", 4000)})
    lk, _ = link(DiscordConfig(enabled=True, watch_channels=["20"], call_alert_friends=3), fake=fake)
    connect(lk, fake)
    assert lk.status()["subscribe_errors"] and "too many" in lk.status()["subscribe_errors"][0]
    assert lk.status()["watch_count"] == 1


def friend_link(cfg, chan, now=lambda: NOW, notify=None, path=None):
    seen = []
    fake = FakeDiscord({"GET_CHANNEL": chan})
    lk = dl.DiscordLink(cfg, notify=notify or (lambda k, **d: seen.append(d)), connect=lambda: fake.sock,
                        get={}.get, put=lambda k, v: None, now=now, retry_s=60, people_path=path)
    lk.save_setting = lambda key, value: setattr(cfg, key.split(".")[1], value)
    rpc = connect(lk, fake)
    return lk, rpc, seen


def test_one_friend_sets_off_the_alert_and_names_everyone_friends_first():
    chan = {"id": "20", "name": "Book", "voice_states": []}
    cfg = DiscordConfig(enabled=True, watch_channels=["20"], friends=["Sam", "3"])
    lk, rpc, seen = friend_link(cfg, chan)
    lk.read_rooms(rpc)  # first look: nothing
    chan["voice_states"] = [vs("9", "Stranger"), vs("8", "Rando"), vs("2", "Sam")]
    lk.read_rooms(rpc)
    assert len(seen) == 1
    assert seen[0]["text"] == "1 friend in Book: Sam, plus 2 others: Stranger, Rando"


def test_strangers_alone_do_not_alert_when_a_friends_list_exists():
    chan = {"id": "20", "name": "Book", "voice_states": []}
    lk, rpc, seen = friend_link(DiscordConfig(enabled=True, watch_channels=["20"], friends=["Sam"]), chan)
    lk.read_rooms(rpc)
    chan["voice_states"] = [vs("9", "Stranger"), vs("8", "Rando"), vs("7", "Third")]
    lk.read_rooms(rpc)
    assert seen == []


def test_more_friends_joining_update_the_same_notice_quietly_and_not_too_often():
    clock = [NOW]
    chan = {"id": "20", "name": "Book", "voice_states": []}
    cfg = DiscordConfig(enabled=True, watch_channels=["20"], friends=["Sam", "Kim", "Lee"])
    lk, rpc, seen = friend_link(cfg, chan, now=lambda: clock[0])
    lk.read_rooms(rpc)
    chan["voice_states"] = [vs("2", "Sam")]
    lk.read_rooms(rpc)
    chan["voice_states"] = [vs("2", "Sam"), vs("3", "Kim")]
    clock[0] = NOW + timedelta(seconds=10)
    lk.read_rooms(rpc)  # too soon: no update yet
    assert len(seen) == 1
    clock[0] = NOW + timedelta(seconds=45)
    chan["voice_states"].append(vs("4", "Lee"))
    lk.read_rooms(rpc)
    assert len(seen) == 2 and seen[1]["id"] == seen[0]["id"] and "3 friends in Book" in seen[1]["text"]
    lk.read_rooms(rpc)  # nothing new
    assert len(seen) == 2


def test_adding_friends_by_voice_from_a_call_updates_the_one_friends_list():
    chan = {"id": "20", "name": "Book", "voice_states": [vs("2", "Sam"), vs("3", "Kim")]}
    cfg = DiscordConfig(enabled=True, watch_channels=["20"])
    lk, rpc, seen = friend_link(cfg, chan)
    lk.read_rooms(rpc)
    assert "counts everyone" in lk.command("friends")[0]
    assert lk.command("friend_add", "book")[0] == "Added Sam, Kim as friends."
    assert cfg.friends == ["Sam", "Kim"]
    assert lk.command("friend_add", "book")[0] == "They're already on your friends list."
    assert lk.command("friends")[0] == "Your Discord friends list has Sam and Kim."
    assert lk.command("friend_remove", "kim")[0] == "Removed Kim."
    assert cfg.friends == ["Sam"]
    with pytest.raises(ToolError):
        lk.command("friend_add", "nobody here")


def test_people_seen_are_ranked_saved_without_message_text_and_offered_as_choices(tmp_path):
    path = tmp_path / "people.json"
    clock = [NOW]
    chan = {"id": "20", "name": "Book", "voice_states": [vs("2", "Sam")]}
    lk, rpc, _ = friend_link(DiscordConfig(enabled=True, watch_channels=["20"]), chan, now=lambda: clock[0], path=path)
    lk.read_rooms(rpc)  # Sam seen once
    chan["voice_states"] = []
    lk.read_rooms(rpc)
    chan["voice_states"] = [vs("2", "Sam"), vs("3", "Kim")]
    clock[0] = NOW + timedelta(hours=1)
    lk.read_rooms(rpc)  # Sam again (left and came back), Kim new
    lk.on_notification({"title": "Lee", "body": "my private words", "message": {"author": {"id": "4", "username": "lee"}}})
    assert lk.people_names() == ["Sam", "lee", "Kim"] or lk.people_names()[0] == "Sam"
    assert lk.people["2"]["count"] == 2
    saved = path.read_text(encoding="utf-8")
    assert "private words" not in saved and '"count"' in saved and "Lee" not in saved.replace("lee", "")
    again = dl.DiscordLink(DiscordConfig(enabled=True), people_path=path)
    assert again.people_names()[0] == "Sam"
    lk.read_rooms(rpc)  # nobody new: counts stay
    assert lk.people["2"]["count"] == 2


GUILDS = {"guilds": [{"id": "g1", "name": "Afterlife"}, {"id": "g2", "name": "Ace Server"}, {"id": "g3", "name": "Maid Core 💚"}]}
CHANNELS = {"g1": [{"id": "a1", "name": "Book", "type": 2}], "g2": [{"id": "b1", "name": "Lobby", "type": 2}],
            "g3": [{"id": "c1", "name": "Tea", "type": 2}]}


def server_link(watch=("Afterlife",)):
    fake = FakeDiscord({"GET_GUILDS": GUILDS})
    cfg = DiscordConfig(enabled=True, watch_servers=list(watch))
    lk, _ = link(cfg, fake=fake)
    rpc = RpcClient(fake.sock, on_event=lk._on_event)
    real = rpc.request
    rpc.request = lambda cmd, args=None, **kw: ({"channels": CHANNELS[args["guild_id"]]} if cmd == "GET_CHANNELS" else real(cmd, args, **kw))
    lk.rpc = rpc
    rpc.connect("cid")
    lk.me_id = "1"
    lk._setup_subscriptions(rpc)
    lk._first_read = False
    saved = []
    lk.save_servers = lambda names: (saved.append(names), setattr(cfg, "watch_servers", names))
    return lk, fake, saved


def test_servers_are_listed_and_the_watch_starts_from_the_config():
    lk, fake, _ = server_link()
    assert lk.server_names() == ["Afterlife", "Ace Server", "Maid Core 💚"]
    assert lk.watched == {"a1": "Book"}


def test_start_monitoring_a_server_by_a_garbled_name_says_which_one_and_applies_at_once():
    lk, fake, saved = server_link()
    say, _ = lk.command("watch_server", "ace servers")
    assert say == "Now monitoring Ace Server." and saved == [["Afterlife", "Ace Server"]]
    assert set(lk.watched) == {"a1", "b1"}
    say, _ = lk.command("watch_server", "made core")
    assert say == "Now monitoring Maid Core 💚."
    assert "c1" in lk.watched
    assert lk.command("watch_server", "afterlife")[0] == "I'm already monitoring Afterlife."


def test_stop_monitoring_unsubscribes_and_forgets_the_channels():
    lk, fake, saved = server_link(("Afterlife", "Ace Server"))
    assert lk.command("unwatch_server", "afterlife")[0] == "Stopped monitoring Afterlife."
    assert set(lk.watched) == {"b1"}
    assert [c for c in fake.seen if c[0] == "UNSUBSCRIBE"]
    assert lk.command("servers")[0] == "I'm monitoring Ace Server."
    with pytest.raises(ToolError, match="not monitoring"):
        lk.command("unwatch_server", "zzzz")


def test_unknown_server_names_the_ones_you_are_in():
    lk, _, _ = server_link()
    with pytest.raises(ToolError, match="You're in Afterlife, Ace Server and Maid Core"):
        lk.command("watch_server", "quantum cheese")
    with pytest.raises(ToolError):
        lk.command("watch_server", "")


def test_servers_command_with_nothing_monitored():
    lk, _, _ = server_link(())
    assert lk.command("servers")[0] == "I'm not monitoring any servers."


@pytest.mark.parametrize("raw,plain", [("† Freya †", "Freya"), ("𝐋𝐢𝐯𝐢𝐧𝐠 𝐑𝐨𝐨𝐦", "Living Room"), ("Tintaro", "Tintaro"),
                                       ("AmericanSalad", "AmericanSalad"), ("***", "***")])
def test_names_are_cleaned_for_speech_and_display(raw, plain):
    assert dl.clean_name(raw) == plain


def calls_link(friends=("Freya",)):
    book = {"id": "b", "name": "𝐁𝐨𝐨𝐤", "guild_id": "g1",
            "voice_states": [vs("2", "† Freya †"), vs("3", "Tintaro"), vs("4", "AmericanSalad")]}
    base = {"id": "m", "name": "Basement", "guild_id": "g2", "voice_states": [vs("5", "Kyle")]}
    fake = FakeDiscord({"GET_GUILDS": GUILDS, "GET_CHANNEL": book})
    answers = {"b": book, "m": base}
    cfg = DiscordConfig(enabled=True, watch_channels=["b", "m"], friends=list(friends))
    lk, _ = link(cfg, fake=fake)
    rpc = RpcClient(fake.sock, on_event=lk._on_event)
    real = rpc.request
    rpc.request = lambda cmd, args=None, **kw: (answers[args["channel_id"]] if cmd == "GET_CHANNEL" else real(cmd, args, **kw))
    lk.rpc = rpc
    rpc.connect("cid")
    lk.me_id = "1"
    lk._setup_subscriptions(rpc)
    lk.read_rooms(rpc)
    return lk


def test_are_my_friends_in_a_call_names_friends_and_only_counts_the_others():
    lk = calls_link()
    assert lk.command("friends_in_call")[0] == "Yes, Freya is in Book with two others."


def test_friends_in_several_calls_and_none_and_no_list():
    lk = calls_link(("Freya", "Kyle"))
    assert lk.command("friends_in_call")[0] == "Yes, Freya is in Book with two others, and Kyle is in Basement."
    assert calls_link(("Nobody Here",)).command("friends_in_call")[0] == "No, none of your friends are in a call I can see."
    assert "haven't told me who your friends are" in calls_link(()).command("friends_in_call")[0]


def test_who_is_she_with_names_the_others():
    lk = calls_link()
    assert lk.command("with", "Freya")[0] == "Freya is in Book with Tintaro and AmericanSalad."
    assert lk.command("with", "kyle")[0] == "Kyle is on their own in Basement."
    with pytest.raises(ToolError):
        lk.command("with", "zzzz")


def test_who_covers_everyone_a_server_or_a_channel():
    lk = calls_link()
    assert lk.command("who", "anyone")[0] == "Freya, Tintaro and AmericanSalad are in Book, and Kyle is in Basement."
    assert lk.command("who")[0] == lk.command("who", "anyone")[0]  # not in a call myself
    assert lk.command("who", "afterlife")[0] == "Freya, Tintaro and AmericanSalad are in Book."
    assert lk.command("who", "ace server")[0] == "Kyle is in Basement."
    assert lk.command("who", "book")[0] == "Freya, Tintaro and AmericanSalad are in Book."
    with pytest.raises(ToolError):
        lk.command("who", "quantum")


def test_friends_match_clean_names_and_ids():
    lk = calls_link(("freya",))
    assert lk.command("friends_in_call")[0].startswith("Yes, Freya is in Book")
    assert calls_link(("2",)).command("friends_in_call")[0].startswith("Yes, Freya")


@pytest.mark.parametrize("text,action,name", [
    ("are any of my friends in call?", "friends_in_call", None), ("is anyone in a call", "who", "anyone"),
    ("who's in vc in the Afterlife server", "who", "afterlife"),
])
def test_fast_path_for_the_new_questions(text, action, name):
    call = fast_path(text)
    assert call.name == "discord" and call.args["action"] == action and call.args.get("name") == name


def test_bots_and_webhooks_stay_out_of_people_and_asks():
    lk, _ = link()
    lk.people["9"] = {"name": "Old Hook", "last": "", "count": 1}
    hook = {"title": "Server announcements", "body": "wanna game tonight?",
            "message": {"webhook_id": "9", "author": {"id": "9", "username": "Server announcements"}}}
    lk.on_notification(hook)
    lk.on_notification({"title": "Bot", "body": "wanna play?", "message": {"author": {"id": "8", "username": "bot", "bot": True}}})
    assert "9" not in lk.people and "8" not in lk.people
    assert not lk.asks and len(lk.messages) == 2


def test_people_names_show_a_person_once_with_clean_spelling():
    lk, _ = link()
    lk.people = {"1": {"name": "Freya", "last": "b", "count": 3}, "2": {"name": "♰ Freya ♰", "last": "a", "count": 1}}
    assert lk.people_names() == ["Freya"]


def test_clean_name_fixes_lookalike_letters_only_in_mixed_words():
    assert dl.clean_name("Μεταℓ Ѡοℓƒ") == "Metal Wolf"
    assert dl.clean_name("Москва") == "Москва"  # a real Russian word is left alone
    assert dl.clean_name("Αλφα") == "Αλφα"


def test_nickname_by_that_person_after_reading_a_message_then_used_everywhere(tmp_path):
    cfg = DiscordConfig(enabled=True, watch_channels=["20"], friends=["Freya"])
    chan = {"id": "20", "name": "Book", "voice_states": [vs("2", "Freya"), vs("3", "Sam")]}
    lk, rpc, _ = friend_link(cfg, chan)
    lk.on_notification({"title": "Freya", "body": "hello there", "message": {"author": {"id": "2", "username": "freya", "global_name": "Freya"}}})
    assert "Freya says hello there" in lk._read_messages()
    say, _ = lk.command("nickname_set", "that person", nickname="Metal Wolf")
    assert say == "Okay, I'll call Freya Metal Wolf." and cfg.nicknames == {"2": "Metal Wolf"}
    lk.read_rooms(rpc)
    assert "Metal Wolf says hello" not in lk._read_messages()  # old message kept its old name
    lk.on_notification({"title": "Freya", "body": "again", "message": {"author": {"id": "2", "username": "freya", "global_name": "Freya"}}})
    assert "Metal Wolf says again" in lk._read_messages()
    assert lk.command("friends_in_call")[0] == "Yes, Metal Wolf is in Book with one other." or "Metal Wolf is in Book" in lk.command("friends_in_call")[0]
    assert "Metal Wolf is in Book with Sam" in lk.command("with", "her")[0]
    assert lk.command("with", "Metal Wolf")[0].startswith("Metal Wolf is in Book")
    # friends still match by their real name
    assert lk.command("friends_in_call")[0].startswith("Yes")
    assert "Metal Wolf for Freya" in lk.command("nicknames")[0]
    say, _ = lk.command("nickname_set", "Freya", nickname="Wolfie")  # change it
    assert cfg.nicknames == {"2": "Wolfie"}
    say, _ = lk.command("nickname_clear", "Wolfie")
    assert cfg.nicknames == {} and "back to calling them Freya" in say


def test_nickname_with_nobody_mentioned_asks_who():
    lk, _ = link()
    lk.save_setting = lambda k, v: None
    with pytest.raises(ToolError):
        lk.command("nickname_set", "that person", nickname="X")


def test_nickname_settings_view_shows_names_and_stores_ids():
    lk, _ = link()
    lk.people = {"2": {"name": "Freya", "last": "", "count": 1}}
    assert lk.nick_view({"2": "Metal Wolf", "9": "Z"}) == {"Freya": "Metal Wolf", "9": "Z"}
    assert lk.nick_store({"freya": "Metal Wolf", "Other": "O"}) == {"2": "Metal Wolf", "Other": "O"}
