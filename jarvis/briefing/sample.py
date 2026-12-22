"""A made-up issue for trying the page's look without internet or history (`jarvis briefing
sample`) and for the tests. It is marked as a sample, and the page says so in its header."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from ..config import BriefingConfig
from ..reminders import Reminders
from .build import Sources, build


def sample_issue(now: datetime, folder: Path, kind: str = "daily", style: str = "redline") -> dict[str, Any]:
    ts = now.timestamp()
    rem = Reminders(folder / "sample-reminders.json", now=lambda: now)
    if not rem.open():
        rem.add("call the bank back", (now + timedelta(hours=2)).strftime("%Y-%m-%dT%H:00"))
        rem.add("squad night, Helldivers", now.strftime("%Y-%m-%dT18:30"))
        rem.add("return the mic stand", (now + timedelta(days=2)).strftime("%Y-%m-%d"))
        rem.add("look at a new desk chair")

    def weather(t: datetime) -> dict[str, Any]:
        days = [{"date": (t + timedelta(days=i)).strftime("%Y-%m-%d"), "sky": sky, "hi": hi, "lo": hi - 6, "rain_pct": 20}
                for i, (sky, hi) in enumerate([("clear", 7), ("rain", 5), ("cloudy", 6), ("partly cloudy", 8),
                                                ("showers", 6), ("clear", 4), ("mostly clear", 5)])]
        hours = [{"hour": h, "temp": temp, "wet": wet, "sky": "rain" if wet else "clear"}
                 for h, temp, wet in [(9, 3, False), (12, 6, False), (15, 7, False), (18, 5, True), (21, 3, True)]]
        return {"place": "", "unit": "C", "wind_unit": "km/h", "temp": 4, "sky": "clear", "wind": 12, "hi": 7, "lo": 1,
                "sunset": "16:41", "rain_from": 18, "hours": hours, "days": days, "located": "sample city"}

    def games(t: datetime) -> dict[str, Any]:
        recent = [
            {"app_id": 553850, "name": "HELLDIVERS™ 2", "last_played": ts - 20 * 3600, "total_min": 14 * 60,
             "recent_min": 260},
            {"app_id": 1091500, "name": "Cyberpunk 2077", "last_played": ts - 4 * 86400, "total_min": 390,
             "recent_min": 95},
            {"app_id": 1086940, "name": "Baldur's Gate 3", "last_played": ts - 10 * 86400, "total_min": 126,
             "recent_min": 40},
        ]
        for g in recent:
            g["art"] = f"https://cdn.cloudflare.steamstatic.com/steam/apps/{g['app_id']}/header.jpg"
        news = [
            {"app_id": 553850, "game": "HELLDIVERS™ 2", "title": "Patch 1.004 and a new Warbond tonight",
             "summary": "New armor and two primaries. Fixes the extraction softlock and a ship module crash.",
             "url": "https://store.steampowered.com/news/app/553850", "date": ts - 2 * 3600, "patch": True,
             "art": recent[0]["art"]},
            {"app_id": 1086940, "game": "Baldur's Gate 3", "title": "Hotfix 7", "summary": "A small stability fix.",
             "url": "https://store.steampowered.com/news/app/1086940", "date": ts - 3 * 86400, "patch": True,
             "art": recent[2]["art"]},
        ]
        sales = [{"app_id": 548430, "name": "Deep Rock Galactic", "pct": 60, "price": "$11.99", "was": "$29.99",
                  "ends": ts + 5 * 86400, "url": "https://store.steampowered.com/app/548430/"},
                 {"app_id": 1145350, "name": "Hades II", "pct": 25, "price": "$22.49", "was": "$29.99",
                  "ends": ts + 5 * 86400, "url": "https://store.steampowered.com/app/1145350/"}]
        since = (t - timedelta(days=9)).date().isoformat()  # as if tracking began nine days ago
        month = {"minutes": {"553850": 300, "1091500": 95, "1086940": 40}, "since": since}
        return {"recent": recent, "news": news, "wishlist": {"count": 11, "sales": sales}, "month": month}

    def news(t: datetime) -> dict[str, Any]:
        stories = [{"title": title, "url": f"https://example.com/sample-{i}", "summary": summary, "image": "",
                    "date": ts - (i + 2) * 3600, "source": "Sample feed"}
                   for i, (title, summary) in enumerate([
                       ("Driver update targets frame pacing on new GPUs", "Fixes stutter in a few DX12 games."),
                       ("The year's game awards: winners and three surprise reveals", "The full list."),
                       ("Winter sale dates confirmed", "Starts on Thursday."),
                       ("A co-op shooter hits a new player record", "Over 400,000 at once."),
                   ])]
        asked = [{**stories[0], "title": "New handheld PC confirmed for next year", "url": "https://example.com/sample-asked",
                  "why": "is there a new handheld coming", "why_ts": (t - timedelta(days=2)).isoformat(timespec="minutes"),
                  "topic": False}]
        return {"stories": stories, "asked": asked}

    def discord(t: datetime) -> dict[str, Any]:
        stamp = lambda h, m: t.replace(hour=h, minute=m, second=0, microsecond=0).isoformat(timespec="minutes")  # noqa: E731
        return {"connected": True,
                "asks": [{"who": "Sample Friend", "text": "wanna game tonight?", "when": stamp(7, 12), "channel": "0"}],
                "voice": [{"channel": "Squad", "friends": ["Friend A", "Friend B", "Friend C"], "from": stamp(21, 5), "to": stamp(23, 40)}],
                "mentions": [{"who": "Friend A", "text": "patch is out", "when": stamp(8, 2), "channel": "0"}]}

    cfg = BriefingConfig(style=style, units="metric")
    issue = build(cfg, Sources(reminders=rem, temps=lambda: (64.0, 51.0), overrides={"weather": weather, "games": games, "news": news, "discord": discord}),
                  now=now, kind=kind, clock24=True)
    rec: dict[str, Any] = dict(issue["recap"] or {})
    none: list[int | None] = [None] * 19
    rec.update({
        "played_min": 194 if kind == "daily" else 1164,
        "games": [{"app_id": "553850", "name": "HELLDIVERS™ 2", "minutes": 150}, {"app_id": "1091500", "name": "Cyberpunk 2077", "minutes": 44}],
        "daily": [{"date": (now - timedelta(days=d)).strftime("%Y-%m-%d"), "minutes": m}
                  for d, m in zip(range(7 if kind == "weekly" else 1, 0, -1), [120, 270, 60, 438, 66, 194, 16], strict=False)],
        "songs_n": 41, "songs_min": 158,
        "top_songs": [{"track": "Nightcall", "artist": "Kavinsky", "n": 6}, {"track": "Resonance", "artist": "HOME", "n": 4},
                      {"track": "Turbo Killer", "artist": "Carpenter Brut", "n": 3}],
        "commands": {"total": 23, "failed": 1, "misfires": 2,
                     "top": [{"text": "skip", "n": 9}, {"text": "volume down", "n": 5}, {"text": "launch helldivers", "n": 2}]},
        "restarts": 0, "gpu_peak": 71, "cpu_peak": 64,
        "gpu_hours": none + [62, 68, 71, 66, None], "cpu_hours": none + [55, 60, 64, 58, None],
    })
    issue["recap"] = rec
    from .build import spoken, tldr

    issue["tldr"] = tldr(issue, now)
    issue["spoken"] = spoken(issue, now)
    issue["sample"] = True
    return issue
