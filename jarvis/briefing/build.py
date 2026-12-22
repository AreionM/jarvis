"""Puts a briefing issue together: every source in parallel, each allowed to fail on its own,
then the spoken version (30 to 45 seconds, most important first, empty parts skipped).

An issue is plain JSON (state/briefing/issues/<date>.json); the page renders it as it is.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from ..config import LOG_DIR, BriefingConfig
from ..reminders import Reminders, say_clock
from . import news as news_mod
from . import steamfeed, weather
from .stats import Stats, played_last, recap
from .store import BRIEFING_DIR, prune_issues, write_json

log = logging.getLogger(__name__)

ISSUES_DIR = BRIEFING_DIR / "issues"
VERSION = 1
DEADLINE_S = 20.0  # the whole build; a source still going after this is left out
MAX_SPOKEN_WORDS = 115
ON_SCREEN = "The full briefing is on your screen."
_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def is_weekly(cfg: BriefingConfig, day: date) -> bool:
    return cfg.weekly_day.lower() != "never" and _DAYS[day.weekday()] == cfg.weekly_day.lower()


@dataclass
class Sources:
    """What the builder reads. Each is optional: a missing one leaves its section out."""

    steam: Any = None  # tools.steam.Steam
    reminders: Reminders | None = None
    stats: Stats | None = None
    discord: Any = None  # discordlink.DiscordLink (None when the link is off)
    log_dir: Path = LOG_DIR
    http: httpx.Client | None = None
    temps: Callable[[], tuple[float | None, float | None]] | None = None  # live (GPU, CPU) in degrees C
    # Each section's builder, replaceable in tests: name -> fn(now) -> section or None.
    overrides: dict[str, Callable[[datetime], Any]] = field(default_factory=dict)


def _reminders(rem: Reminders | None, now: datetime, clock24: bool) -> dict[str, Any] | None:
    if rem is None:
        return None
    items = rem.open()
    end_today = datetime.combine(now.date() + timedelta(days=1), datetime.min.time())
    week = end_today + timedelta(days=6)

    def row(r) -> dict[str, Any]:
        due = r.due
        when = ""
        if due is not None:
            if due < end_today:
                when = (f"{due:%H:%M}" if clock24 else say_clock(due)) if r.has_time else "today"
                if due < datetime.combine(now.date(), datetime.min.time()):
                    when = "overdue"
            elif due < week:
                when = f"{due:%a}".upper() + (f" {due:%H:%M}" if r.has_time and clock24 else f" {say_clock(due)}" if r.has_time else "")
            else:
                when = f"{due:%d %b}".lstrip("0").upper()
        return {"id": r.id, "text": r.text, "when": when, "source": r.source,
                "due": due.isoformat(timespec="minutes") if due else "", "timed": r.has_time}

    today = [row(r) for r in items if r.due is not None and r.due < end_today]
    upcoming = [row(r) for r in items if r.due is not None and end_today <= r.due < week]
    later = [row(r) for r in items if r.due is not None and r.due >= week]
    undated = [row(r) for r in items if r.due is None]
    return {"today": today, "upcoming": upcoming, "later": later[:5], "undated": undated[:8], "open": len(items)}


def _safe(name: str, fn: Callable[[], Any], errors: list[str]) -> Any:
    try:
        return fn()
    except Exception as e:  # one broken source must never sink the briefing
        log.warning("Briefing: %s failed: %s", name, e)
        errors.append(name)
        return None


def build(cfg: BriefingConfig, src: Sources, now: datetime | None = None, kind: str | None = None,
          clock24: bool | None = None) -> dict[str, Any]:
    now = now or datetime.now()
    kind = kind or ("weekly" if is_weekly(cfg, now.date()) else "daily")
    weekly = kind == "weekly"
    imperial = cfg.units == "imperial" or (cfg.units == "auto" and weather.imperial_by_default())
    clock24 = (not imperial) if clock24 is None else clock24
    own_client = src.http is None
    client = src.http or httpx.Client(timeout=httpx.Timeout(6.0, connect=3.0), follow_redirects=True)
    errors: list[str] = []
    try:
        return _build(cfg, src, now, kind, weekly, clock24, client, errors)
    finally:
        if own_client:
            client.close()


def _build(cfg: BriefingConfig, src: Sources, now: datetime, kind: str, weekly: bool, clock24: bool,
           client: httpx.Client, errors: list[str]) -> dict[str, Any]:

    def run(name: str, default: Callable[[datetime], Any]) -> Any:
        fn = src.overrides.get(name, default)
        return _safe(name, lambda: fn(now), errors)

    def steam_part(t: datetime) -> Any:
        if src.steam is None:
            return None
        return steamfeed.section(src.steam, client, t, news_days=7 if weekly else 3, country=weather.region())

    jobs = {
        "weather": lambda t: weather.section(cfg, t, client) if cfg.location != "off" else None,
        "games": steam_part,
        "news": lambda t: news_mod.section(cfg, client, t, src.log_dir / "commands.jsonl", days=7 if weekly else 2),
        "discord": lambda t: src.discord.briefing_section(t) if src.discord is not None else None,
    }
    pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="briefing")
    futures = {name: pool.submit(run, name, fn) for name, fn in jobs.items()}
    done, _ = wait(futures.values(), timeout=DEADLINE_S)
    parts: dict[str, Any] = {}
    for name, f in futures.items():
        if f in done:
            parts[name] = f.result()
        else:
            log.warning("Briefing: %s took too long; left out", name)
            errors.append(name)
            parts[name] = None
    pool.shutdown(wait=False, cancel_futures=True)

    # The recap covers yesterday (daily) or the last seven days (weekly).
    midnight = datetime.combine(now.date(), datetime.min.time())
    start = midnight - timedelta(days=7 if weekly else 1)
    games = parts["games"] or {}
    names = {str(g["app_id"]): g["name"] for g in games.get("recent") or []}
    rec = _safe("recap", lambda: recap(src.stats.snapshot() if src.stats else {}, start, midnight, src.log_dir, names), errors)
    stats_src = src.stats
    if stats_src is not None and games.get("recent"):
        # Jarvis's own count for the last 30 days (Steam only knows two weeks and all time).
        month, since = _safe("month", lambda: played_last(stats_src.snapshot(), now.date() + timedelta(days=1), 30),
                             errors) or ({}, "")
        games["month"] = {"minutes": month, "since": since}
    if rec is not None and games.get("recent"):
        # Without play-time snapshots yet, at least say which games were played in the period.
        # Steam's last-played time moves on if a game is opened again today, so "since" the start.
        rec["played_games"] = [g["name"] for g in games["recent"] if g["last_played"] >= start.timestamp()]
    health = _health(src, now)
    issue: dict[str, Any] = {
        "v": VERSION, "kind": kind, "date": now.date().isoformat(), "made": now.isoformat(timespec="seconds"),
        "style": cfg.style, "clock24": clock24,
        "weather": parts["weather"],
        "reminders": run("reminders", lambda t: _reminders(src.reminders, t, clock24)),
        "games": parts["games"], "news": parts["news"],
        "discord": parts["discord"] or {"connected": False},
        "recap": rec, "health": health, "errors": errors,
    }
    issue["lead"] = lead_story(issue)
    issue["tldr"] = tldr(issue, now)
    issue["spoken"] = spoken(issue, now)
    return issue


def _health(src: Sources, now: datetime) -> dict[str, Any]:
    """Temperatures right now and today's peaks, beside the recap (which covers only yesterday).
    monitor False means no temperature source answered (LibreHardwareMonitor or HWiNFO not running)."""
    live: dict[str, int | None] = {"gpu": None, "cpu": None}
    if src.temps is not None:
        try:
            gpu, cpu = src.temps()
        except Exception as e:  # the sensor source is extra
            log.info("Briefing temperatures: %s", e)
            gpu = cpu = None
        live = {k: round(v) if v is not None and 0 < v < 150 else None for k, v in (("gpu", gpu), ("cpu", cpu))}
        if src.stats is not None and (live["gpu"] is not None or live["cpu"] is not None):
            src.stats.record_temps(now, gpu, cpu)
    today = ((src.stats.snapshot().get("health") or {}).get(now.date().isoformat()) or {}) if src.stats else {}
    peaks = {k: today.get(f"{k}_peak") or None for k in ("gpu", "cpu")}
    monitor = live["gpu"] is not None or live["cpu"] is not None
    return {"now": live, "today_peak": peaks, "monitor": monitor,
            "checked": src.temps is not None, "at": now.isoformat(timespec="minutes")}


def lead_story(issue: dict[str, Any]) -> dict[str, Any] | None:
    """The top story: news about a game you play, else something you asked about, else the newest headline."""
    games = issue.get("games") or {}
    for n in games.get("news") or []:
        return {"kind": "game", "title": n["title"], "summary": n["summary"], "url": n["url"],
                "image": n.get("art") or n.get("image", ""), "image2": n.get("image", ""),
                "label": f"{n['game']} · your library", "date": n["date"]}
    news = issue.get("news") or {}
    for s in (news.get("asked") or []) + (news.get("stories") or []):
        return {"kind": "news", "title": s["title"], "summary": s["summary"], "url": s["url"], "image": s.get("image", ""),
                "label": s.get("source", "news"), "date": s["date"]}
    return None


def _hours(minutes: int) -> str:
    h = minutes / 60
    return f"{h:.1f} hours".replace(".0 ", " ") if h >= 1 else f"{minutes} minutes"


def tldr(issue: dict[str, Any], now: datetime) -> list[dict[str, str]]:
    """The page's five-line summary: [{mark, text, note}], "!" for things that need you."""
    out: list[dict[str, str]] = []
    w = issue.get("weather")
    if w and w.get("temp") is not None:
        rain = w.get("rain_from")
        if rain is not None:
            note = f"rain from {rain:02d}:00" if issue.get("clock24") else f"rain from {rain % 12 or 12} {'AM' if rain < 12 else 'PM'}"
        else:
            note = f"hi {w['hi']} / lo {w['lo']}"
        out.append({"mark": "+", "text": f"{w['temp']}°{w['unit']} {w['sky']}", "note": note})
    rem = issue.get("reminders") or {}
    for r in (rem.get("today") or [])[:2]:
        out.append({"mark": "!", "text": f"{r['when']} {r['text']}".strip(), "note": "you asked me" if r["source"] == "voice" else r["source"]})
    games = issue.get("games") or {}
    for n in (games.get("news") or [])[:1]:
        out.append({"mark": "+", "text": f"{n['game']}: {n['title']}", "note": "patch notes" if n["patch"] else "news"})
    wl = (games.get("wishlist") or {}).get("sales") or []
    if wl:
        s = wl[0]
        more = f" + {len(wl) - 1} more" if len(wl) > 1 else ""
        out.append({"mark": "+", "text": f"{s['name']} −{s['pct']}%", "note": f"wishlist{more}"})
    rec = issue.get("recap") or {}
    if rec.get("played_min"):
        top = rec["games"][0]["name"] if rec.get("games") else ""
        when = "this week" if issue["kind"] == "weekly" else "yesterday"
        out.append({"mark": "+", "text": f"{_hours(rec['played_min'])} played {when}", "note": f"mostly {top}" if top else ""})
    return out[:6]


_NUM = ("no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")


def count(n: int) -> str:
    """Small numbers as words: voices read "Two reminders" more naturally than "2 reminders"."""
    return _NUM[n] if 0 <= n < len(_NUM) else str(n)


def speakable(name: str) -> str:
    """ "HELLDIVERS™ 2" -> "Helldivers 2": no symbols, and shouted words in normal case so the voice
    doesn't spell them out. In a mixed name short ones like "DOOM Eternal" or "XCOM 2" stay; a name
    written all in capitals is shouted throughout ("PUKEY GODDESS SHOT TRICK"), so every word of
    four letters or more is evened out."""
    name = re.sub(r"[™®©]", "", name)
    words = name.split()
    lettered = [w for w in words if any(c.isalpha() for c in w)]
    shouted = len(lettered) >= 2 and all(w.isupper() for w in lettered)
    least = 4 if shouted else 5
    return " ".join(w.capitalize() if w.isupper() and len(w) >= least else w for w in words)


# Words the butler doesn't say out loud. A story whose title has one is left out of the spoken
# version (it stays on the page).
_PROFANE = re.compile(r"(?<![a-z])(?:\w*fuck\w*|(?!shitake|shiitake)\w*shit\w*|bitch\w*|cunt\w*|asshole\w*|dickhead\w*|"
                      r"motherf\w*|bastard\w*|piss(?:ed)?|wank\w*|twat\w*)(?![a-z])", re.IGNORECASE)


def profane(text: str) -> bool:
    return bool(_PROFANE.search(text or ""))


def _clean_title(title: str, limit: int = 90) -> str:
    """A headline fit to read out: no "| Site" tail, and if it's long, cut at a clause or a word
    boundary rather than in the middle of a word."""
    t = re.sub(r"\s*[|•·]\s*.*$", "", title).strip(" .!:-")
    if len(t) <= limit:
        return t
    head = t[:limit + 1]
    for mark in (": ", " — ", " - ", "; ", ", "):  # a whole clause reads best
        cut = head.rfind(mark)
        if cut >= limit // 2:
            return t[:cut].strip(" .!:-,;—")
    if " " not in head:
        return t[:limit]
    words = head[:head.rfind(" ")].split()
    while len(words) > 3 and words[-1].lower().strip(",;:") in _DANGLING:  # not "...after two years of"
        words.pop()
    return " ".join(words).strip(" .!:-,;—")


_DANGLING = {"a", "an", "the", "of", "and", "or", "but", "to", "for", "in", "on", "at", "by", "with", "from", "as",
             "is", "are", "was", "its", "their", "his", "her", "your", "our", "my", "that", "this"}


def greeting(now: datetime) -> str:
    """Morning from 5 AM; after midnight until then it's still the evening."""
    h = now.hour
    return "Good morning." if 5 <= h < 12 else "Good afternoon." if 12 <= h < 18 else "Good evening."


def spoken(issue: dict[str, Any], now: datetime) -> str:
    """The read-out version: a dry, calm butler. Parts in order of importance; the least important
    are dropped to stay near 40 seconds."""
    greet = greeting(now)
    if issue["kind"] == "weekly":
        greet += " Your weekly briefing."
    parts: list[str] = []
    rem = issue.get("reminders") or {}
    today = rem.get("today") or []
    if today:
        def said(r: dict[str, Any]) -> str:
            due = datetime.fromisoformat(r["due"]) if r.get("due") else None
            if r["when"] == "overdue":
                return f"{r['text']}, which is overdue"
            return f"{r['text']} at {say_clock(due)}" if r["timed"] and due else r["text"]
        names = [said(r) for r in today[:2]]
        if len(today) == 1:
            parts.append(f"One reminder today: {names[0]}.")
        else:
            more = f", and {count(len(today) - 2)} more" if len(today) > 2 else ""
            parts.append(f"{count(len(today)).capitalize()} reminders today: {'; and '.join(names)}{more}.")
    elif rem.get("upcoming"):
        r = rem["upcoming"][0]
        parts.append(f"Nothing due today. Next up: {r['text']}.")
    asks = (issue.get("discord") or {}).get("asks") or []
    if asks:
        n = len({a["who"] for a in asks})
        parts.append(f"{asks[0]['who']} asked about playing on Discord." if n == 1
                     else f"{count(n).capitalize()} friends asked about playing on Discord.")
    w = issue.get("weather")
    if w:
        text = weather.spoken(w)
        if text:
            parts.append(text[0].upper() + text[1:])
    games = issue.get("games") or {}
    news_items = games.get("news") or []
    seen: set[str] = set()
    for n in news_items:
        if n["game"] in seen or len(seen) >= 2:
            continue
        game = speakable(n["game"])
        if seen:  # the second game gets a shorter line
            parts.append(f"{game} has {'an update' if n['patch'] else 'news'} too.")
        elif profane(n["title"]):
            parts.append(f"{game} has {'patch notes out' if n['patch'] else 'news'}.")
        else:
            title = _clean_title(n["title"])
            parts.append(f"{game} has patch notes out: {title}." if n["patch"] else f"News from {game}: {title}.")
        seen.add(n["game"])
    sales = (games.get("wishlist") or {}).get("sales") or []
    if sales:
        s = sales[0]
        extra = len(sales) - 1
        more = (" Another from your wishlist is on sale as well." if extra == 1
                else f" {count(extra).capitalize()} more wishlist games are on sale too." if extra > 1 else "")
        parts.append(f"{speakable(s['name'])} is {s['pct']} percent off.{more}")
    asked = [a for a in (issue.get("news") or {}).get("asked") or [] if not profane(a["title"])]
    if asked:
        parts.append(f"On something you asked about: {_clean_title(asked[0]['title'])}.")
    rec = issue.get("recap") or {}
    weekly = issue["kind"] == "weekly"
    if rec.get("played_min"):
        top = rec["games"][0]["name"] if rec.get("games") else ""
        when = "this week" if weekly else "yesterday"
        line = f"You played {_hours(rec['played_min'])} {when}" + (f", mostly {speakable(top)}" if top else "") + "."
        parts.append(line)
    elif rec.get("played_games"):
        played = ", and ".join(speakable(g) for g in rec["played_games"][:2])
        parts.append(f"You've played {played} {'this week' if weekly else 'since yesterday'}.")
    if weekly and rec.get("top_songs"):
        s = rec["top_songs"][0]
        parts.append(f"{rec['songs_n']} songs this week; most played, {s['track']}.")
    health = []
    if rec.get("gpu_peak") and rec["gpu_peak"] >= 85:
        health.append(f"the GPU peaked at {rec['gpu_peak']} degrees, which is warm")
    if rec.get("restarts"):
        n = rec["restarts"]
        health.append(f"I had to restart {'once' if n == 1 else f'{n} times'}")
    if health:
        parts.append("Also, " + " and ".join(health) + ".")
    elif rec.get("gpu_peak"):
        parts.append("The PC ran cool.")
    if not parts:
        parts.append("Nothing needs you today.")
    # Trim from the end (least important) to stay near 40 seconds, keeping at least two parts.
    # Room is left for the closing line added when the page opens too (ON_SCREEN).
    while len(parts) > 2 and len(" ".join([greet, *parts, ON_SCREEN]).split()) > MAX_SPOKEN_WORDS:
        parts.pop()
    return " ".join([greet, *parts])


def save_issue(issue: dict[str, Any], folder: Path = ISSUES_DIR, keep_days: int = 30) -> Path:
    path = folder / f"{issue['date']}{'-weekly' if issue['kind'] == 'weekly' else ''}.json"
    write_json(path, issue)
    prune_issues(folder, keep_days, date.fromisoformat(issue["date"]))
    return path
