"""v1.6: reminders, the briefing's sources, the spoken version, the page and the daily offer."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from jarvis import router
from jarvis.briefing import build as build_mod
from jarvis.briefing import news, stats, steamfeed, weather
from jarvis.briefing.build import ON_SCREEN, Sources, build, is_weekly, save_issue, speakable
from jarvis.briefing.page import PageServer, issue_names, nav_for, pick_screen, render, window_command, write_html
from jarvis.briefing.sample import sample_issue
from jarvis.briefing.service import BriefingService
from jarvis.commands import Outcome
from jarvis.config import DEFAULT_CONFIG_PATH, BriefingConfig, load_config
from jarvis.reminders import Reminders, parse_when, say_clock
from jarvis.replies import plan
from jarvis.router import fast_path
from jarvis.tools.base import ToolError

NOW = datetime(2026, 12, 22, 8, 14)


# -- reminders ------------------------------------------------------------------------------------

@pytest.fixture
def rem(tmp_path):
    clock = {"now": NOW}
    r = Reminders(tmp_path / "reminders.json", now=lambda: clock["now"])
    r.clock = clock  # type: ignore[attr-defined]
    return r


def test_parse_when_handles_times_days_and_nothing():
    assert parse_when("2026-12-22T10:00", NOW) == "2026-12-22T10:00"
    assert parse_when("2026-12-22T10:00:00Z", NOW) == "2026-12-22T10:00"
    assert parse_when("2026-12-24", NOW) == "2026-12-24"
    assert parse_when("", NOW) == ""
    assert parse_when("18:30", NOW) == "2026-12-22T18:30"
    assert parse_when("07:00", NOW) == "2026-12-23T07:00"  # already past today: tomorrow
    with pytest.raises(ToolError):
        parse_when("next blue moon", NOW)


def test_say_clock_is_easy_to_speak():
    assert say_clock(datetime(2026, 1, 1, 10, 0)) == "10 AM"
    assert say_clock(datetime(2026, 1, 1, 18, 30)) == "6:30 PM"
    assert say_clock(datetime(2026, 1, 1, 0, 5)) == "12:05 AM"


def test_reminders_add_list_and_done(rem):
    assert rem.add("to call the bank back", "2026-12-22T10:00").message == "I'll remind you at 10 AM."
    assert rem.add("return the mic stand", "2026-12-24").message == "I'll remind you on Thursday."
    assert "briefing" in rem.add("look at chairs").message
    assert [r.text for r in rem.open()] == ["call the bank back", "return the mic stand", "look at chairs"]
    assert "call the bank back at 10 AM" in rem.describe().message
    assert rem.finish("I called the bank").message == "Done: call the bank back."
    assert [r.text for r in rem.open()] == ["return the mic stand", "look at chairs"]
    with pytest.raises(ToolError):
        rem.finish("walk the dog")
    # Saved and read back by a fresh copy.
    again = Reminders(rem.path, now=lambda: NOW)
    assert len(again.open()) == 2 and len(again.done_since(NOW - timedelta(days=1))) == 1


def test_timed_reminders_come_due_once(rem):
    rem.add("call the bank", "2026-12-22T10:00")
    rem.add("a day, not a time", "2026-12-22")
    assert rem.coming_due() == []
    rem.clock["now"] = NOW.replace(hour=10, minute=1)
    due = rem.coming_due()
    assert [r.text for r in due] == ["call the bank"]  # day-only reminders are never "said"
    rem.mark_said([r.id for r in due])
    assert rem.coming_due() == []


def test_reminder_tool_and_fast_path():
    assert fast_path("what are my reminders") == fast_path("any reminders today")
    assert fast_path("what are my reminders").name == "reminder"
    assert fast_path("brief me").args == {"action": "both"}
    assert fast_path("read my briefing").args == {"action": "read"}
    assert fast_path("show me my briefing").args == {"action": "open"}
    assert fast_path("weekly recap").args == {"action": "weekly"}
    assert fast_path("remind me to call the bank at ten") is None  # needs Claude for the time


def test_claude_gets_reminder_and_briefing_tools():
    from jarvis.tools import Toolbox

    names = [t["name"] for t in Toolbox(load_config(DEFAULT_CONFIG_PATH)).definitions()]
    assert "reminder" in names and "briefing" in names


# -- weather --------------------------------------------------------------------------------------

def forecast(now=NOW):
    day = now.strftime("%Y-%m-%d")
    hours = [f"{day}T{h:02d}:00" for h in range(24)]
    codes = [0] * 18 + [61] * 6  # rain from 18:00
    return {
        "current": {"temperature_2m": 4.2, "weather_code": 0, "wind_speed_10m": 12.4},
        "hourly": {"time": hours, "temperature_2m": [3 + h / 6 for h in range(24)], "weather_code": codes,
                   "precipitation_probability": [0] * 18 + [80] * 6},
        "daily": {"time": [day], "weather_code": [61], "temperature_2m_max": [7.4], "temperature_2m_min": [0.6],
                  "sunset": [f"{day}T16:41"], "precipitation_probability_max": [80]},
    }


def test_weather_summary_and_spoken_line():
    w = weather.summarize(forecast(), NOW, imperial=False)
    assert (w["temp"], w["sky"], w["hi"], w["lo"], w["rain_from"], w["sunset"]) == (4, "clear", 7, 1, 18, "16:41")
    assert [h["hour"] for h in w["hours"]] == [9, 12, 15, 18, 21]
    assert w["hours"][3]["wet"] is True
    assert weather.spoken(w) == "4 degrees and clear, rain from 6 PM."


def test_location_uses_windows_then_city_then_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(weather, "LOCATION_FILE", tmp_path / "loc.json")
    asked = []

    def handler(req: httpx.Request) -> httpx.Response:
        asked.append(req.url.params.get("name"))
        return httpx.Response(200, json={"results": [{"latitude": 53.8, "longitude": -1.55, "name": "Leeds"}]})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    loc = weather.resolve_location("auto", "Leeds", client, NOW, ask_windows=lambda: (51.5, -0.1))
    assert loc["source"] == "windows" and asked == []
    monkeypatch.setattr(weather, "LOCATION_FILE", tmp_path / "loc2.json")
    loc = weather.resolve_location("auto", "Leeds", client, NOW, ask_windows=lambda: None)
    assert loc["name"] == "Leeds" and asked == ["Leeds"]
    loc = weather.resolve_location("auto", "Leeds", client, NOW + timedelta(minutes=5), ask_windows=lambda: None)
    assert asked == ["Leeds"]  # cached
    assert weather.resolve_location("off", "Leeds", client, NOW) is None


# -- Steam ----------------------------------------------------------------------------------------

def test_plain_strips_bbcode_and_html():
    text = "[h1]Patch 1.004[/h1][p]Fixes the <b>extraction</b> bug.[/p] {STEAM_CLAN_IMAGE}/x.png https://x.y &amp; more"
    assert steamfeed.plain(text) == "Patch 1.004 Fixes the extraction bug. & more"
    assert steamfeed.plain("word " * 100, 40).endswith("…")


def test_steam_id_from_loginusers(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "loginusers.vdf").write_text(
        '"users"\n{\n "76561198000000001"\n {\n  "AccountName" "a"\n  "MostRecent" "0"\n }\n'
        ' "76561198000000002"\n {\n  "AccountName" "b"\n  "MostRecent" "1"\n }\n}\n', encoding="utf-8")
    assert steamfeed.steam_id(tmp_path) == "76561198000000002"
    assert steamfeed.steam_id(tmp_path / "nope") is None


def steam_api(wishlist_status=200):
    def handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path.startswith("/ISteamNews"):
            return httpx.Response(200, json={"appnews": {"newsitems": [
                {"title": "Patch 1.004", "url": "https://store.steampowered.com/news/1", "contents": "[p]Fixes.[/p]",
                 "date": int(NOW.timestamp()) - 3600, "feedname": "steam_community_announcements", "tags": ["patchnotes"]},
                {"title": "A blog wrote about it", "url": "https://press.example/1", "contents": "x",
                 "date": int(NOW.timestamp()) - 3600, "feedname": "pcgamer", "feed_type": 0},
                {"title": "Old news", "url": "https://store.steampowered.com/news/0", "contents": "x",
                 "date": int(NOW.timestamp()) - 30 * 86400, "feedname": "steam_community_announcements"},
            ]}})
        if path.startswith("/IWishlistService"):
            if wishlist_status == "private":
                return httpx.Response(200, json={"response": {}})
            if wishlist_status != 200:
                return httpx.Response(wishlist_status)
            return httpx.Response(200, json={"response": {"items": [{"appid": 1}, {"appid": 2}, {"appid": 3}]}})
        if path.startswith("/IStoreBrowseService"):
            ids = [i["appid"] for i in json.loads(req.url.params["input_json"])["ids"]]
            assert ids == [1, 2, 3]
            return httpx.Response(200, json={"response": {"store_items": [
                {"appid": 1, "name": "Deep Rock Galactic", "best_purchase_option": {
                    "discount_pct": 60, "formatted_final_price": "$11.99", "active_discounts": [{"discount_end_date": 1767000000}]}},
                {"appid": 2, "name": "Full Price", "best_purchase_option": {"formatted_final_price": "$20"}},
                {"appid": 3, "name": "Hades II", "best_purchase_option": {"discount_pct": 25, "formatted_final_price": "$22.49"}},
            ]}})
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_game_news_keeps_recent_official_posts_only():
    items = steamfeed.game_news(553850, steam_api(), NOW.timestamp() - 3 * 86400)
    assert [n["title"] for n in items] == ["Patch 1.004"] and items[0]["patch"] and items[0]["summary"] == "Fixes."


def test_wishlist_sales_and_a_private_wishlist():
    out = steamfeed.wishlist_sales("765", steam_api())
    assert out["count"] == 3 and [s["name"] for s in out["sales"]] == ["Deep Rock Galactic", "Hades II"]
    assert out["sales"][0]["url"] == "https://store.steampowered.com/app/1/"
    assert steamfeed.wishlist_sales("765", steam_api(wishlist_status=403)) is None
    assert steamfeed.wishlist_sales("765", steam_api(wishlist_status="private")) is None


def test_recent_games_window():
    games = [SimpleNamespace(app_id=1, name="New", last_played=NOW.timestamp() - 86400),
             SimpleNamespace(app_id=2, name="Old", last_played=NOW.timestamp() - 40 * 86400)]
    out = steamfeed.recent_games(games, {"1": 90}, NOW)
    assert [(g["name"], g["total_min"]) for g in out] == [("New", 90)]


# -- news -----------------------------------------------------------------------------------------

RSS = b"""<?xml version="1.0"?><rss xmlns:media="http://search.yahoo.com/mrss/"><channel><title>PC News</title>
<item><title>New Steam Deck confirmed &lt;b&gt;today&lt;/b&gt;</title><link>https://news.example/deck</link>
<description>&lt;p&gt;Valve says so.&lt;/p&gt;</description><pubDate>Tue, 22 Dec 2026 06:00:00 +0000</pubDate>
<media:thumbnail url="https://img.example/deck.jpg"/></item>
<item><title>Not https</title><link>http://news.example/x</link></item>
<item><title>&lt;/script&gt;&lt;script&gt;alert(1)&lt;/script&gt; Patch day</title><link>https://news.example/p</link>
<pubDate>Tue, 22 Dec 2026 05:00:00 +0000</pubDate></item>
</channel></rss>"""

ATOM = b"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><title>Atom site</title>
<entry><title>AMD driver update</title><link rel="alternate" href="https://atom.example/amd"/>
<updated>2026-12-22T04:00:00Z</updated><summary>Frame pacing fixes.</summary></entry></feed>"""


def test_parse_rss_and_atom():
    rss = news.parse_feed(RSS)
    assert [s["title"] for s in rss][0] == "New Steam Deck confirmed today"
    assert rss[0]["image"] == "https://img.example/deck.jpg" and rss[0]["summary"] == "Valve says so."
    assert all(s["url"].startswith("https://") for s in rss) and len(rss) == 2
    atom = news.parse_feed(ATOM)
    assert atom[0]["url"] == "https://atom.example/amd" and atom[0]["source"] == "Atom site"


def test_because_you_asked_matches_your_questions(tmp_path):
    log = tmp_path / "commands.jsonl"
    rows = [
        {"ts": (NOW - timedelta(days=2)).isoformat(), "text": "is there a new steam deck coming", "route": "claude",
         "tools": [], "outcome": "ok"},
        {"ts": (NOW - timedelta(days=1)).isoformat(), "text": "skip", "route": "fast",
         "tools": [{"tool": "media"}], "outcome": "ok"},
        {"ts": (NOW - timedelta(days=20)).isoformat(), "text": "tell me about amd drivers", "route": "claude",
         "tools": [], "outcome": "ok"},
    ]
    log.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    asked = news.recent_questions(log, NOW)
    assert [a["text"] for a in asked] == ["is there a new steam deck coming"]
    stories = news.parse_feed(RSS) + news.parse_feed(ATOM)
    picks = news.because_you_asked(stories, asked, topics=[])
    assert [p["url"] for p in picks] == ["https://news.example/deck"] and picks[0]["why"].startswith("is there")
    by_topic = news.because_you_asked(stories, [], topics=["AMD drivers"])
    assert by_topic[0]["url"] == "https://atom.example/amd" and by_topic[0]["topic"]


# -- stats and the recap --------------------------------------------------------------------------

def test_play_time_per_day_comes_from_daily_snapshots(tmp_path):
    st = stats.Stats(tmp_path / "s.json")
    st.snapshot_playtime(NOW - timedelta(days=2), {"1": 100, "2": 50}, {"1": "Helldivers 2", "2": "Hades"})
    st.snapshot_playtime(NOW - timedelta(days=1), {"1": 250, "2": 50}, {})
    st.record_temps(NOW - timedelta(days=1, hours=-11), gpu=71.4, cpu=None)
    st.record_temps(NOW - timedelta(days=1, hours=-12), gpu=66, cpu=999)  # nonsense values are dropped
    st.save(NOW.date())
    data = stats.Stats(tmp_path / "s.json").data()
    midnight = datetime.combine(NOW.date(), datetime.min.time())
    rec = stats.recap(data, midnight - timedelta(days=1), midnight, tmp_path)
    assert rec["played_min"] == 150 and rec["games"][0]["name"] == "Helldivers 2"
    assert rec["gpu_peak"] == 71 and rec["cpu_peak"] is None and rec["gpu_hours"][19] == 71
    two = stats.recap(data, midnight - timedelta(days=2), midnight, tmp_path)
    assert [d["minutes"] for d in two["daily"]] == [None, 150]  # no snapshot before the first day


def test_spotify_plays_are_merged_once(tmp_path):
    st = stats.Stats(tmp_path / "s.json")
    item = {"played_at": "2026-12-21T20:00:00Z", "track": {"name": "Nightcall", "artists": [{"name": "Kavinsky"}],
                                                           "duration_ms": 258000}}
    assert st.record_plays([item, item]) == 1
    assert st.record_plays([item]) == 0


def test_commands_and_restarts_for_the_recap(tmp_path):
    rows = [
        {"ts": "2026-12-21T20:00:00", "text": "Skip.", "route": "fast", "outcome": "ok"},
        {"ts": "2026-12-21T20:01:00", "text": "skip", "route": "fast", "outcome": "ok"},
        {"ts": "2026-12-21T20:02:00", "text": "open the pod bay", "route": "claude", "outcome": "failed"},
        {"ts": "2026-12-21T20:03:00", "outcome": "no_speech"},
        {"ts": "2026-12-21T20:04:00", "outcome": "wake_rejected"},
        {"ts": "2026-12-20T20:00:00", "text": "too early", "route": "fast", "outcome": "ok"},
    ]
    (tmp_path / "commands.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    (tmp_path / "jarvis.log").write_text(
        "2026-12-21 21:00:00,123 WARNING jarvis.supervisor: Jarvis stopped unexpectedly (exit 1) after 50 s.\n"
        "2026-12-19 21:00:00,123 WARNING jarvis.supervisor: Jarvis stopped unexpectedly (exit 1) after 50 s.\n",
        encoding="utf-8")
    c = stats.commands_between(tmp_path / "commands.jsonl", datetime(2026, 12, 21), datetime(2026, 12, 22))
    assert c == {"total": 3, "failed": 1, "misfires": 1, "top": [{"text": "skip", "n": 2}, {"text": "open the pod bay", "n": 1}]}
    assert stats.restarts_between(tmp_path, datetime(2026, 12, 21), datetime(2026, 12, 22)) == 1


def test_sampler_records_and_backs_off_without_sensors(tmp_path):
    calls = {"temps": 0}

    def temps():
        calls["temps"] += 1
        return None, None

    st = stats.Stats(tmp_path / "s.json")
    s = stats.Sampler(st, temps=temps, playtime=lambda: ({"1": 10}, {"1": "X"}), plays=lambda: [], now=lambda: NOW)
    for mono in (0, 61, 122, 183, 244, 300, 304):
        s.tick(mono)
    assert calls["temps"] == 4  # three misses (0, 61, 122), then every 2 minutes (244)
    assert st.data()["playtime"]["2026-12-22"] == {"1": 10}


# -- building and speaking --------------------------------------------------------------------------

def test_sample_issue_is_complete_and_short_enough_to_say(tmp_path):
    issue = sample_issue(NOW, tmp_path)
    assert issue["sample"] and issue["errors"] == []
    words = len((issue["spoken"] + " " + ON_SCREEN).split())
    assert 40 <= words <= 120
    s = issue["spoken"]
    assert s.startswith("Good morning. Two reminders today: call the bank back at 10 AM")
    assert "Helldivers 2 has patch notes out" in s and "™" not in s
    assert s.index("reminder") < s.index("degrees") < s.index("Helldivers 2 has")  # most important first
    assert issue["lead"]["kind"] == "game"
    weekly = sample_issue(NOW, tmp_path, "weekly")
    assert "Your weekly briefing." in weekly["spoken"] and "this week" in weekly["spoken"]


def test_a_broken_source_is_left_out_not_fatal(tmp_path):
    def boom(t):
        raise httpx.ConnectError("no internet")

    cfg = BriefingConfig(units="metric")
    issue = build(cfg, Sources(reminders=Reminders(tmp_path / "r.json", now=lambda: NOW),
                               overrides={"weather": boom, "games": boom, "news": boom}, log_dir=tmp_path), now=NOW)
    assert issue["errors"] == ["weather", "games", "news"]
    assert issue["weather"] is None and issue["spoken"].startswith("Good morning.")
    assert "Nothing needs you today." in issue["spoken"]


def test_weekly_day_and_speakable_names():
    cfg = BriefingConfig(weekly_day="sunday")
    assert is_weekly(cfg, datetime(2026, 12, 27).date()) and not is_weekly(cfg, NOW.date())
    assert not is_weekly(BriefingConfig(weekly_day="never"), datetime(2026, 12, 27).date())
    assert speakable("HELLDIVERS™ 2") == "Helldivers 2" and speakable("DOOM Eternal") == "DOOM Eternal"


def test_briefing_settings_are_checked():
    with pytest.raises(ValueError):
        BriefingConfig(weekly_day="someday")
    with pytest.raises(ValueError):
        BriefingConfig(news_feeds=["http://insecure.example/feed"])
    with pytest.raises(ValueError):
        BriefingConfig(style="neon")


# -- the page -------------------------------------------------------------------------------------

def test_render_keeps_hostile_text_inside_the_data(tmp_path):
    issue = sample_issue(NOW, tmp_path)
    issue["news"]["stories"][0]["title"] = "</script><script>alert(1)</script>"
    page = render(issue)
    assert page.count("</script>") == 2  # the data block's and the code's own
    assert "__BRIEFING_DATA__" not in page and "\\u003c/script\\u003e" in page


def test_issue_files_and_their_links(tmp_path):
    a = sample_issue(NOW - timedelta(days=1), tmp_path)
    b = sample_issue(NOW, tmp_path)
    save_issue(a, tmp_path)
    p = save_issue(b, tmp_path)
    write_html(p)
    assert issue_names(tmp_path) == ["2026-12-21", "2026-12-22"]
    assert nav_for("2026-12-22", issue_names(tmp_path)) == {"prev": {"href": "2026-12-21.html", "label": "21.12"}}
    assert (tmp_path / "2026-12-21.html").exists() and (tmp_path / "2026-12-22.html").exists()


def test_old_issues_are_pruned(tmp_path):
    old = sample_issue(NOW - timedelta(days=40), tmp_path)
    save_issue(old, tmp_path)
    save_issue(sample_issue(NOW, tmp_path), tmp_path, keep_days=30)
    assert issue_names(tmp_path) == ["2026-12-22"]


def _post(url: str) -> int:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="POST"), timeout=5) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def test_page_server_needs_the_token_and_only_opens_known_links(tmp_path):
    save_issue(sample_issue(NOW, tmp_path), tmp_path)
    read, opened = threading.Event(), []
    srv = PageServer(tmp_path, on_read=read.set, on_open=opened.append).start()
    try:
        with urllib.request.urlopen(srv.url(), timeout=5) as r:
            page = r.read().decode()
        assert r.status == 200 and f'"server": "/{srv.token}"' in page.replace("\\u002f", "/")
        base = f"http://127.0.0.1:{srv.port}"
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(f"{base}/wrong-token/", timeout=5)
        assert _post(f"{base}/{srv.token}/read") == 204 and read.wait(2)
        known = "https://store.steampowered.com/news/app/553850"
        assert _post(f"{base}/{srv.token}/open?url={known}") == 204 and opened == [known]
        assert _post(f"{base}/{srv.token}/open?url=https://evil.example/") == 403
        assert _post(f"{base}/{srv.token}/open?url=file:///C:/Windows") == 403
    finally:
        srv.close()


def test_window_goes_on_the_second_screen():
    screens = [{"x": 0, "y": 0, "w": 2560, "h": 1400, "primary": True},
               {"x": -1080, "y": -300, "w": 1080, "h": 1880, "primary": False}]
    assert pick_screen(screens, "second")["x"] == -1080
    assert pick_screen(screens, "main")["primary"]
    assert pick_screen(screens[:1], "second")["primary"]
    cmd = window_command("msedge.exe", "http://127.0.0.1:1/t/", screens[1], Path("prof"))
    assert "--app=http://127.0.0.1:1/t/" in cmd and "--window-position=-1080,-300" in cmd
    assert "--window-size=1080,1880" in cmd


# -- the service: offering once a day -----------------------------------------------------------------

class FakeSteam:
    def __init__(self):
        self.game = None

    def running(self):
        return self.game


@pytest.fixture
def service(tmp_path):
    cfg = load_config(DEFAULT_CONFIG_PATH)
    clock = {"now": NOW, "idle": 2.0, "mic": []}
    tb = SimpleNamespace(steam=FakeSteam(), reminders=Reminders(tmp_path / "r.json", now=lambda: clock["now"]))
    opened = []
    svc = BriefingService(cfg, tb, serve=False, now=lambda: clock["now"], idle=lambda: clock["idle"],
                          mic_users=lambda: clock["mic"], folder=tmp_path / "issues",
                          opener=lambda url, which: opened.append(url) or "edge", offer_file=tmp_path / "offer.json",
                          stats=stats.Stats(tmp_path / "stats.json"))
    svc.prepare = lambda: None  # tests build by hand
    svc.clock, svc.opened = clock, opened  # type: ignore[attr-defined]
    return svc


def _ready(svc):
    issue = sample_issue(svc.clock["now"], svc.folder.parent)
    issue["kind"] = svc.kind_for(svc.clock["now"].date())
    save_issue(issue, svc.folder)
    return issue


def test_offer_waits_for_an_issue_and_you(service):
    assert not service.should_offer()  # nothing built yet
    _ready(service)
    service.clock["idle"] = 600
    assert not service.should_offer()  # away from the PC
    service.clock["idle"] = 1
    service._hold_checked = -1e9
    assert service.should_offer()
    service.mark_offered("yes")
    assert not service.should_offer()  # once a day
    service.clock["now"] = NOW + timedelta(days=1)
    _ready(service)
    assert service.should_offer()


def test_offer_holds_for_games_calls_and_early_hours(service):
    _ready(service)
    service.toolbox.steam.game = "Helldivers 2"
    assert not service.should_offer()
    service.toolbox.steam.game = None
    service.clock["mic"] = ["discord.exe"]
    service._hold_checked = -1e9
    assert not service.should_offer()
    service.clock["mic"] = ["python.exe"]  # Jarvis itself doesn't count
    service._hold_checked = -1e9
    assert service.should_offer()
    service.clock["now"] = NOW.replace(hour=3)
    assert not service.should_offer()


def test_briefing_tool_speaks_and_opens(service):
    _ready(service)
    r = service("both")
    assert r.ok and r.data["always_speak"] and r.message.endswith(ON_SCREEN) and len(service.opened) == 1
    assert service.offered_today()
    r = service("read")
    assert not r.message.endswith(ON_SCREEN) and len(service.opened) == 1
    assert service("open").message == "It's on your screen."
    with pytest.raises(ToolError):
        service("dance")


def test_asking_to_hear_it_speaks_even_in_quiet_mode():
    o = Outcome("read my briefing", "fast", reply="Good morning.", news=True, must_speak=True)
    assert plan("quiet", o).speak == "Good morning."
    assert plan("quiet", Outcome("x", "fast", reply="Song", news=True)).speak == ""


# -- the voice loop: due reminders and the spoken offer -------------------------------------------------

class _Wake:
    deciding = False

    def start_cooldown(self):
        pass


@pytest.fixture
def vloop(monkeypatch, tmp_path):
    from jarvis import voiceloop as vl
    from tests.test_feedback import FakeMic, FakeSpeaker, FakeSTT, FakeVAD

    chimes: list[str] = []
    monkeypatch.setattr(vl, "play_chime", chimes.append)
    cfg = load_config(DEFAULT_CONFIG_PATH)
    loop = vl.VoiceLoop(cfg, out=lambda m: None)
    logged: list[dict] = []
    loop.commands = type("Log", (), {"write": lambda self, **kw: logged.append(kw)})()
    loop.handler.commands = None
    loop.vad = FakeVAD()
    loop.speaker = FakeSpeaker()
    loop.wake = _Wake()
    loop.checker = None
    loop._mute_mic = lambda on: None
    events: list[tuple] = []
    loop.on_event = lambda kind, **data: events.append((kind, data))
    clock = {"now": NOW}
    loop.toolbox._made["reminders"] = Reminders(tmp_path / "r.json", now=lambda: clock["now"])
    loop.toolbox._made["voicemeeter"] = None
    loop._mixworker = SimpleNamespace(duck=lambda *a: None, restore=lambda: None, flush=lambda t: True)
    loop.mic, loop.chimes, loop.logged, loop.events, loop.clock = FakeMic(), chimes, logged, events, clock
    loop.FakeSTT = FakeSTT
    return loop


def _tick(loop):
    for _ in range(loop.IDLE_CHECK_FRAMES - 1):
        assert loop._idle_check(loop.mic) is False
    return loop._idle_check(loop.mic)


def test_a_due_reminder_is_said_once(vloop):
    vloop.toolbox.reminders.add("call the bank", "2026-12-22T10:00")
    assert _tick(vloop) is False
    vloop.clock["now"] = NOW.replace(hour=10)
    assert _tick(vloop) is True
    assert vloop.speaker.said == ["Reminder: call the bank."]
    assert any(k == "notice" and d["title"] == "Reminder" for k, d in vloop.events)
    assert _tick(vloop) is False and vloop.speaker.said == ["Reminder: call the bank."]


def test_offer_yes_reads_and_opens_the_briefing(vloop, service):
    _ready(service)
    vloop.briefing = service
    vloop.toolbox.set_briefing(service)
    vloop.stt = vloop.FakeSTT("Yeah, go on.")
    assert _tick(vloop) is True
    said = vloop.speaker.said
    assert said[0] == "Your briefing's ready. Want to hear it?"
    assert said[1].startswith("Good morning.") and said[1].endswith(ON_SCREEN)
    assert len(service.opened) == 1 and service.offered_today()
    assert vloop.logged[-1]["outcome"] == "briefing_offer" and vloop.logged[-1]["ok"] is True
    assert _tick(vloop) is False  # not again today


def test_offer_no_leaves_it_for_later(vloop, service):
    _ready(service)
    vloop.briefing = service
    vloop.toolbox.set_briefing(service)
    vloop.stt = vloop.FakeSTT("No thanks.")
    assert _tick(vloop) is True
    assert vloop.speaker.said == ["Your briefing's ready. Want to hear it?", "Whenever you're ready."]
    assert service.opened == [] and service.offered_today()


def test_hear_it_on_the_page_is_read_on_the_voice_thread(vloop, service):
    _ready(service)
    vloop.briefing = service
    vloop.toolbox.set_briefing(service)
    service.mark_offered("asked")
    vloop._read_briefing_from_page()
    vloop._read_briefing_from_page()  # a double click counts once
    assert vloop.speaker.said == []  # nothing from the server's thread
    assert _tick(vloop) is True
    assert len(vloop.speaker.said) == 1 and vloop.speaker.said[0].startswith("Good morning.")
    assert _tick(vloop) is False


def test_a_failing_offer_never_stops_the_loop(vloop, service):
    _ready(service)
    vloop.briefing = service

    def boom(*a, **k):
        raise RuntimeError("mic gone")

    vloop._record = boom
    assert _tick(vloop) is True  # handled (and logged), the loop goes on
    assert vloop.events[-1][1]["id"] == "confirm" and vloop.events[-1][1]["sticky"] is False


def test_a_stale_issue_is_returned_at_once_and_refreshed_later(service):
    issue = _ready(service)
    refreshed = []
    service.prepare = lambda kind=None: refreshed.append(kind)
    service.clock["now"] = NOW + timedelta(hours=5)
    assert service.current()["made"] == issue["made"] and refreshed == ["daily"]


def test_a_slow_source_is_cut_off(tmp_path, monkeypatch):
    import jarvis.briefing.build as b

    monkeypatch.setattr(b, "DEADLINE_S", 0.2)
    gate = threading.Event()

    def slow(t):
        gate.wait(5)
        return None

    issue = build(BriefingConfig(units="metric"), Sources(overrides={"news": slow, "weather": lambda t: None,
                                                                     "games": lambda t: None}, log_dir=tmp_path), now=NOW)
    gate.set()
    assert issue["errors"] == ["news"]


# -- fixes after the first PC check -------------------------------------------------------------------

def test_app_window_browser_without_edge(tmp_path):
    from jarvis.briefing.page import find_browser

    local = tmp_path / "local"
    (local / "Programs" / "Opera GX").mkdir(parents=True)
    (local / "Programs" / "Opera GX" / "opera.exe").write_text("")
    env = {"LOCALAPPDATA": str(local), "ProgramFiles": str(tmp_path / "pf")}
    assert find_browser(env, which=lambda exe: None) is None  # Opera ignores --app: never used
    chrome = tmp_path / "pf" / "Google" / "Chrome" / "Application"
    chrome.mkdir(parents=True)
    (chrome / "chrome.exe").write_text("")
    assert find_browser(env, which=lambda exe: None) == ("chrome", str(chrome / "chrome.exe"))


def test_the_tile_shows_the_page_when_it_can(monkeypatch):
    from jarvis.briefing import page

    asked = []
    page.set_window_host(lambda url, screen: asked.append((url, screen)) or True)
    try:
        assert page.open_window("http://127.0.0.1:5/t/", "second", popen=lambda *a, **k: 1 / 0) == "tile"
        assert asked == [("http://127.0.0.1:5/t/", "second")]
        page.set_window_host(lambda url, screen: False)  # an older tile: a browser instead
        opened = []
        monkeypatch.setattr(page.webbrowser, "open", opened.append)
        assert page.open_window("http://127.0.0.1:5/t/", browser=None) == "browser" and opened
    finally:
        page.set_window_host(None)


def test_tile_hello_can_list():
    from jarvis.tilebus import TileBus

    assert TileBus._hello_can(b'{"type":"hello","token":"x","can":["open_page",3]}') == {"open_page"}
    assert TileBus._hello_can(b'{"type":"hello","token":"x"}') == set()


def test_news_post_picture():
    assert steamfeed.first_image("[p][img]{STEAM_CLAN_IMAGE}/123/abc.png[/img][/p]") == (
        "https://clan.cloudflare.steamstatic.com/images/123/abc.png")
    assert steamfeed.first_image('<img src="http://x/a.png"> [img]https://ok.example/b.jpg[/img]') == "https://ok.example/b.jpg"
    assert steamfeed.first_image("no pictures") == ""


def test_open_window_places_the_window(monkeypatch):
    from jarvis.briefing import page

    monkeypatch.setattr(page, "monitors", lambda: [{"x": 0, "y": 0, "w": 2560, "h": 1400, "primary": True},
                                                   {"x": -1080, "y": -300, "w": 1080, "h": 1880, "primary": False}])
    launched, placed = [], []
    how = page.open_window("http://127.0.0.1:1/t/", "second", popen=lambda cmd, **kw: launched.append(cmd),
                           browser=("opera gx", "opera.exe"), placer=lambda rect, skip: placed.append(rect),
                           wait=True)
    assert how == "opera gx" and launched[0][0] == "opera.exe" and placed == [(-1080, -300, 1080, 1880)]
    opened = []
    monkeypatch.setattr(page.webbrowser, "open", opened.append)
    assert page.open_window("http://x/", browser=None) == "browser" and opened == ["http://x/"]


def test_reminders_made_by_another_process_are_seen(tmp_path):
    path = tmp_path / "reminders.json"
    voice = Reminders(path, now=lambda: NOW)
    assert voice.coming_due() == []
    cli = Reminders(path, now=lambda: NOW - timedelta(hours=1))
    cli.add("stretch", "2026-12-22T08:10", source="typed")
    due = voice.coming_due()
    assert [r.text for r in due] == ["stretch"]
    voice.mark_said([due[0].id])
    assert Reminders(path, now=lambda: NOW).coming_due() == []  # the change reached the file


def test_one_everyday_word_is_not_enough():
    asked = [{"text": "what's the weather like", "ts": ""}, {"text": "when does valve ship the deck", "ts": ""}]
    stories = [
        {"title": "Man puts his Mac on the roof to check the weather", "summary": "It works.",
         "url": "https://a.example/1", "date": 2, "source": "x"},
        {"title": "Valve confirms more stock next month", "summary": "", "url": "https://a.example/2", "date": 1,
         "source": "x"},
    ]
    picks = news.because_you_asked(stories, asked, topics=[])
    assert [p["url"] for p in picks] == ["https://a.example/2"]


def test_spoken_skips_profanity_and_cuts_titles_cleanly():
    from jarvis.briefing.build import _clean_title, greeting, profane, spoken

    long = "Ten things we learned after playing the new expansion for two years straight without a single break at all"
    cut = _clean_title(long)
    assert len(cut) <= 90 and long.startswith(cut) and long[len(cut)] == " "
    assert _clean_title("Big patch: what changed in the economy, the maps and the weapons after two years of feedback") == (
        "Big patch: what changed in the economy, the maps and the weapons after two years")
    assert profane("This shit is wild") and not profane("Scunthorpe United win")
    issue = {"kind": "daily", "news": {"asked": [{"title": "What the fuck happened", "url": "u"}]}, "recap": {}}
    assert "fuck" not in spoken(issue, NOW).lower()
    assert greeting(NOW.replace(hour=2, minute=40)) == "Good evening."
    assert greeting(NOW.replace(hour=6)) == "Good morning."


def test_shouted_names_are_evened_out():
    assert speakable("PUKEY GODDESS SHOT TRICK") == "Pukey Goddess Shot Trick"
    assert speakable("XCOM 2") == "XCOM 2" and speakable("DOOM Eternal") == "DOOM Eternal"
    assert speakable("HELLDIVERS™ 2") == "Helldivers 2"


def test_store_art_for_newer_games():
    def handler(req: httpx.Request) -> httpx.Response:
        q = json.loads(req.url.params["input_json"])
        assert q["data_request"] == {"include_assets": True}
        return httpx.Response(200, json={"response": {"store_items": [
            {"appid": 4150720, "assets": {"asset_url_format": "steam/apps/4150720/abc123/${FILENAME}?t=1", "header": "header.jpg"}},
            {"appid": 9, "assets": {"asset_url_format": "https://evil.example/${FILENAME}", "header": "x.jpg"}},
        ]}})

    art = steamfeed.store_art([4150720, 9], httpx.Client(transport=httpx.MockTransport(handler)))
    assert art == {4150720: "https://shared.cloudflare.steamstatic.com/store_item_assets/steam/apps/4150720/abc123/header.jpg?t=1"}


def test_crash_and_outside_kill_are_told_apart(tmp_path, caplog):
    from jarvis import supervisor

    codes = [1, supervisor.CRASHED, 0]
    with caplog.at_level("WARNING"):
        supervisor.supervise(["x"], start=lambda cmd: codes.pop(0), sleep=lambda s: None)
    lines = [r.getMessage() for r in caplog.records]
    assert "closed from outside" in lines[0] and "stopped unexpectedly" in lines[1]


def test_reminder_changes_survive_a_write_from_elsewhere(tmp_path):
    path = tmp_path / "reminders.json"
    a = Reminders(path, now=lambda: NOW)
    a.add("one")
    b = Reminders(path, now=lambda: NOW)
    b.add("two")
    a.add("three")  # a reloads first (sees "two"), then saves its own change on top
    assert sorted(r.text for r in Reminders(path, now=lambda: NOW).open()) == ["one", "three", "two"]


def test_an_unreadable_reminders_file_is_left_alone(tmp_path):
    path = tmp_path / "reminders.json"
    r = Reminders(path, now=lambda: NOW)
    r.add("keep me")
    path.write_text("{broken", encoding="utf-8")
    with pytest.raises(ToolError):
        r.add("another")
    assert path.read_text(encoding="utf-8") == "{broken"


def test_profanity_list():
    from jarvis.briefing.build import profane

    assert profane("A total clusterfuck") and profane("Horseshit patch") and profane("PISSED off")
    assert not profane("Shitake soup") and not profane("Scunthorpe") and not profane("Dickens novel")


def test_discord_tab_data_is_escaped_and_states_are_told_apart():
    issue = sample_issue(NOW, Path("unused"), "daily", "redline")
    issue["discord"] = {"connected": True, "voice": [], "mentions": [],
                        "asks": [{"who": "</script><b>x", "text": "on tonight?", "when": "2026-12-22T07:00", "channel": "1"}]}
    html = render(issue)
    assert "</script><b>" not in html and "DC_ON = Array.isArray(DC.asks)" in html
    assert "DISCORD PENDING" not in html and "coming soon" not in html


def test_page_server_ignores_a_closed_window(caplog):
    from jarvis.briefing.page import _QuietServer

    srv = _QuietServer.__new__(_QuietServer)
    try:
        raise ConnectionAbortedError(10053, "closed")
    except ConnectionAbortedError:
        with caplog.at_level("WARNING"):
            srv.handle_error(None, ("127.0.0.1", 1))
    assert not caplog.records


# -- single-topic answers (not the whole briefing) ------------------------------------------------------

def _forecast(now):
    hours = [(now.replace(minute=0) + timedelta(hours=i)) for i in range(40)]
    rain_at = {now.replace(minute=0, hour=21)}
    raw = {
        "current": {"temperature_2m": 20.4, "weather_code": 2, "wind_speed_10m": 12, "time": now.strftime("%Y-%m-%dT%H:00")},
        "hourly": {"time": [h.strftime("%Y-%m-%dT%H:00") for h in hours],
                   "temperature_2m": [20 - i * 0.3 for i in range(40)],
                   "weather_code": [63 if h in rain_at else 2 for h in hours],
                   "precipitation_probability": [80 if h in rain_at else 5 for h in hours]},
        "daily": {"time": [(now + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(7)],
                  "weather_code": [2, 61, 3, 3, 0, 0, 1], "temperature_2m_max": [23, 18, 19, 20, 21, 22, 22],
                  "temperature_2m_min": [12, 11, 10, 9, 9, 10, 11], "sunset": ["2026-12-22T16:30"] * 7,
                  "precipitation_probability_max": [80, 70, 10, 5, 0, 0, 55]},
    }
    return weather.summarize(raw, now, imperial=False)


def test_weather_answers_only_the_question():
    w = _forecast(NOW)
    assert weather.answer(w, "now", NOW) == "It's 20 degrees and partly cloudy."
    assert weather.answer(w, "tonight", NOW, "rain") == "Yes, rain likely from 9 PM tonight."
    assert weather.answer(w, "tonight", NOW).startswith("Tonight: down to ")
    assert weather.answer(w, "tomorrow", NOW) == "Tomorrow: light rain, high 18, low 11, 70 percent chance of rain."
    assert weather.answer(w, "tomorrow", NOW, "rain").startswith("Probably, a 70 percent")
    assert weather.answer(w, "week", NOW, "rain") == "Rain likely Tuesday, Wednesday and Monday this week."
    assert weather.answer(w, "now", NOW, "rain") == "No, it's dry out."
    assert w["as_of"] == NOW.strftime("%Y-%m-%dT%H:00")


def test_weather_tool_fetches_fresh_and_says_how_old_a_fallback_is(monkeypatch):
    calls = []
    clock = {"now": NOW}

    def section(cfg, now, client):
        calls.append(now)
        if len(calls) > 2:
            raise httpx.ConnectError("down")
        return _forecast(now)

    monkeypatch.setattr(weather, "section", section)
    tool = weather.WeatherNow(BriefingConfig(), client=httpx.Client(), now=lambda: clock["now"])
    assert tool().message.startswith("It's 20 degrees")
    clock["now"] = NOW + timedelta(minutes=5)
    tool()
    assert len(calls) == 2  # asked twice, fetched twice: never an old copy while the service answers
    clock["now"] = NOW + timedelta(minutes=12)
    msg = tool().message
    assert msg.startswith("I can't reach the weather service. As of 7 minutes ago: It's 20 degrees")


def test_weather_questions_skip_claude():
    assert fast_path("What's the weather like outside right now?").name == "weather"
    assert fast_path("will it rain tonight").args == {"when": "tonight", "focus": "rain"}
    assert fast_path("what's the forecast for tomorrow").args == {"when": "tomorrow", "focus": "general"}
    assert fast_path("brief me").name == "briefing"


def test_briefing_parts_answer_on_their_own(service):
    _ready(service)
    assert service("sales").message.startswith("On sale from your wishlist: ")
    news_msg = service("game_news").message
    assert " has " in news_msg and "Good morning" not in news_msg
    assert service("headlines").message.startswith("Top headlines: ")
    service.toolbox.steam.find = lambda name: (_ for _ in ()).throw(ToolError("no"))
    assert "couldn't find" in service("game_news", "Not A Game").message


def test_game_sessions_give_play_time(tmp_path):
    st = stats.Stats(tmp_path / "s.json")
    day = NOW.date() - timedelta(days=1)
    t = datetime.combine(day, datetime.min.time()) + timedelta(hours=20)
    for i in range(0, 91, 1):  # seen every minute from 20:00 to 21:30
        st.record_game(t + timedelta(minutes=i), "553850", "HELLDIVERS 2")
    st.record_game(t + timedelta(hours=3), "553850")  # after a long gap: a new session
    st.record_game(t + timedelta(hours=3, minutes=30), "553850")
    rec = stats.recap(st.snapshot(), datetime.combine(day, datetime.min.time()),
                      datetime.combine(NOW.date(), datetime.min.time()), tmp_path)
    assert rec["played_min"] == 90 and rec["games"][0]["name"] == "HELLDIVERS 2"
    assert stats.session_minutes({"sessions": []}, day) is None  # not tracked: unknown, not zero


def test_briefing_button_status(service):
    seen = []
    service.on_status = lambda ready, s: seen.append((ready, s))
    service.publish_status()
    _ready(service)
    service.open_page()
    assert seen[0] == (False, False) and seen[-1] == (True, True)


def test_hours_over_14_and_30_days(tmp_path):
    games = [SimpleNamespace(app_id=1, name="Rivals", last_played=NOW.timestamp() - 86400)]
    out = steamfeed.recent_games(games, {"1": 252 * 60}, NOW, two_weeks={"1": 240})
    assert out[0]["recent_min"] == 240 and out[0]["total_min"] == 252 * 60
    assert steamfeed.recent_games(games, {}, NOW)[0]["recent_min"] is None  # Steam gave no figure
    st = stats.Stats(tmp_path / "s.json")
    t = NOW - timedelta(days=2)
    st.record_game(t, "1", "Rivals")
    st.record_game(t + timedelta(minutes=2), "1")
    month, since = stats.played_last(st.snapshot(), NOW.date() + timedelta(days=1))
    assert month == {"1": 2} and since == t.date().isoformat()


def test_regenerate_rebuilds_updates_the_page_and_stays_short(service):
    assert router.fast_path("regenerate my briefing") == router.Call("briefing", {"action": "refresh"})
    assert router.fast_path("refresh the briefing") == router.Call("briefing", {"action": "refresh"})
    built = []

    def fake_build(kind):
        issue = sample_issue(service.clock["now"], service.folder.parent)
        issue["errors"] = ["news"]
        built.append(kind)
        return issue

    service._build = fake_build
    _ready(service)
    r = service("refresh")
    assert built and service.opened  # rebuilt, page shown again
    assert r.message == "Done, it's updated, but I couldn't reach the news feeds."


def test_health_shows_now_and_today_and_a_missing_monitor(tmp_path):
    st = stats.Stats(tmp_path / "s.json")
    st.record_temps(NOW.replace(hour=9), 78, 60)
    h = build_mod._health(build_mod.Sources(stats=st, temps=lambda: (64.4, 51.0)), NOW)
    assert h["now"] == {"gpu": 64, "cpu": 51} and h["today_peak"] == {"gpu": 78, "cpu": 60} and h["monitor"]
    off = build_mod._health(build_mod.Sources(stats=st, temps=lambda: (None, None)), NOW)
    assert off["monitor"] is False and off["checked"] and off["today_peak"]["gpu"] == 78
