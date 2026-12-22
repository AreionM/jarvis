"""News for the briefing: gaming headlines from RSS feeds ([briefing] news_feeds), and stories
that match what you've asked Jarvis about lately ("because you asked").

Topics come from your own recent questions in logs/commands.jsonl and [briefing] topics; they are
matched here on this PC, never sent anywhere.
"""

from __future__ import annotations

import json
import logging
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import httpx

from .steamfeed import plain

log = logging.getLogger(__name__)

MAX_FEED_BYTES = 3_000_000
_MEDIA = "{http://search.yahoo.com/mrss/}"
_ATOM = "{http://www.w3.org/2005/Atom}"

# Words that say nothing about a topic.
_STOP = set("""a an the and or but if then so to of in on at by for with from about as is are was were be been being
it its this that these those there here what whats which who whom whose when where why how do does did done
can could would should will shall may might must i me my mine you your yours we our they them their he she his her
just really very more most less least some any all no not yes ok okay please thanks thank tell say said ask asked
get got go going make made new now today tonight tomorrow yesterday time times day week good best play playing
played game games jarvis hey up down out over into than too also like want need know think much many one two
three still yet ever whether going gonna wanna lot bit little""".split())


def _stem(w: str) -> str:
    """ "drivers" and "driver" are the same topic."""
    return w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith("ss") else w


def keywords(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9][a-z0-9+'-]*", text.lower())
    return {_stem(w.strip("'-")) for w in words if len(w) > 2 and w not in _STOP and not w.isdigit()}


def _text(el: ET.Element | None) -> str:
    return (el.text or "").strip() if el is not None else ""


def _date(raw: str) -> float:
    raw = raw.strip()
    if not raw:
        return 0.0
    try:
        return parsedate_to_datetime(raw).timestamp()
    except (TypeError, ValueError):
        pass
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _https(url: str) -> str:
    url = (url or "").strip()
    return url if url.startswith("https://") else ""


def parse_feed(xml: bytes, source: str = "") -> list[dict[str, Any]]:
    """RSS 2.0 or Atom -> [{title, url, summary, image, date, source}]."""
    root = ET.fromstring(xml)
    title = _text(root.find("channel/title")) or _text(root.find(f"{_ATOM}title")) or source
    out = []
    items = root.findall("channel/item") or root.findall(f"{_ATOM}entry")
    for it in items:
        if it.tag == f"{_ATOM}entry":
            link_el = it.find(f"{_ATOM}link[@rel='alternate']")
            if link_el is None:
                link_el = it.find(f"{_ATOM}link")
            url = link_el.get("href", "") if link_el is not None else ""
            summary = _text(it.find(f"{_ATOM}summary")) or _text(it.find(f"{_ATOM}content"))
            date = _date(_text(it.find(f"{_ATOM}updated")) or _text(it.find(f"{_ATOM}published")))
            head = _text(it.find(f"{_ATOM}title"))
        else:
            url = _text(it.find("link"))
            summary = _text(it.find("description"))
            date = _date(_text(it.find("pubDate")))
            head = _text(it.find("title"))
        image = ""
        for tag in (f"{_MEDIA}thumbnail", f"{_MEDIA}content", "enclosure"):
            el = it.find(tag)
            if el is not None and _https(el.get("url", "")) and (tag != "enclosure" or el.get("type", "").startswith("image")):
                image = el.get("url", "")
                break
        head = plain(head, 160)
        if head and _https(url):
            out.append({"title": head, "url": url.strip(), "summary": plain(summary, 200), "image": image,
                        "date": date, "source": plain(title, 40)})
    return out


def fetch_feeds(urls: list[str], client: httpx.Client) -> list[dict[str, Any]]:
    stories: list[dict[str, Any]] = []
    for url in urls:
        try:
            r = client.get(url, headers={"User-Agent": "Jarvis briefing (RSS reader)"})
            r.raise_for_status()
            if len(r.content) > MAX_FEED_BYTES:
                log.info("Feed %s too large, skipped", url)
                continue
            stories += parse_feed(r.content, url)
        except (httpx.HTTPError, ET.ParseError) as e:
            log.info("Feed %s failed: %s", url, e)
    return stories


def recent_questions(path: Path, now: datetime, days: int = 7, limit: int = 40) -> list[dict[str, Any]]:
    """What you asked Jarvis lately that wasn't a plain action: questions Claude answered without a
    tool, and things you asked it to remember. Newest first."""
    since = now - timedelta(days=days)
    try:
        lines = path.read_text(encoding="utf-8").splitlines()[-3000:]
    except OSError:
        return []
    asked: list[dict[str, Any]] = []
    for line in reversed(lines):
        try:
            e = json.loads(line)
            when = datetime.fromisoformat(e["ts"]).replace(tzinfo=None)
        except (ValueError, KeyError, TypeError):
            continue
        if when < since:
            continue
        text = str(e.get("text") or "")
        tools = [t.get("tool") for t in e.get("tools") or [] if isinstance(t, dict)]
        question = e.get("route") == "claude" and not tools and e.get("outcome") == "ok"
        if (question or "remember" in tools) and len(keywords(text)) >= 1:
            asked.append({"text": text, "ts": when.isoformat(timespec="minutes")})
        if len(asked) >= limit:
            break
    return asked


# Ordinary words that one alone can't tie a story to a question ("what's the weather" isn't
# interest in a weather story). Names and products are what a single shared word should be.
_COMMON = set("""weather temperature outside rain snow music song songs album artist video videos news update updates
patch price prices money people world computer phone movie movies show shows window windows screen mouse keyboard
sound volume friend friends player players review reviews release released launch launches version free sale deal
deals store online offline internet battery power light lights water house home work office school family thing
things stuff something anything everything story stories problem problems question answer reminder reminders
remember minute minutes hour hours morning evening night""".split())
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9+'-]*")


def _names(text: str) -> set[str]:
    """Words written like names (capitalised, or with a digit; everyday words are filtered by the
    caller). Headlines in Title Case capitalise everything, so there only digits and acronyms count."""
    words = _WORD.findall(text)
    caps = [w for w in words if w[0].isupper()]
    if len(words) >= 4 and len(caps) / len(words) > 0.6:
        return {_stem(w.lower().strip("'-")) for w in words if any(c.isdigit() for c in w) or (w.isupper() and len(w) > 1)}
    out = set()
    for w in words:
        if any(c.isdigit() for c in w) or w[0].isupper():
            out.add(_stem(w.lower().strip("'-")))
    return out


def because_you_asked(stories: list[dict[str, Any]], asked: list[dict[str, Any]], topics: list[str],
                      limit: int = 3) -> list[dict[str, Any]]:
    """Stories sharing a meaningful word with something you asked about (or a configured topic).
    Each pick says why: the question it matched."""
    reasons = [(keywords(a["text"]), a) for a in asked] + [(keywords(t), {"text": t, "ts": "", "topic": True})
                                                           for t in topics]
    picks: list[dict[str, Any]] = []
    seen: set[str] = set()
    for s in sorted(stories, key=lambda s: s["date"], reverse=True):
        words = keywords(s["title"] + " " + s["summary"])
        names = _names(s["title"]) | _names(s["summary"])
        for kw, why in reasons:
            hit = kw & words
            # A topic you set matches on any of its words. From a question, one shared word is
            # enough only if the story writes it like a name ("Valve", "RX 9070") and it isn't an
            # everyday word; otherwise two shared words are needed.
            single = any(w in names and w not in _COMMON and (len(w) >= 4 or any(c.isdigit() for c in w)) for w in hit)
            if hit and (why.get("topic") or len(hit - _COMMON) >= 2 or single):
                if s["url"] not in seen:
                    seen.add(s["url"])
                    picks.append({**s, "why": why["text"], "why_ts": why.get("ts", ""), "topic": bool(why.get("topic"))})
                break
        if len(picks) >= limit:
            break
    return picks


def section(cfg, client: httpx.Client, now: datetime, log_path: Path, days: int = 2) -> dict[str, Any]:
    stories = fetch_feeds(cfg.news_feeds, client)
    since = (now - timedelta(days=days)).timestamp()
    fresh = [s for s in stories if s["date"] >= since or not s["date"]]
    # One copy of a story that several sites ran, newest first.
    seen: set[frozenset[str]] = set()
    unique = []
    for s in sorted(fresh, key=lambda s: s["date"], reverse=True):
        key = frozenset(sorted(keywords(s["title"]))[:6])
        if key and key in seen:
            continue
        seen.add(key)
        unique.append(s)
    asked = recent_questions(log_path, now)
    picks = because_you_asked(unique, asked, cfg.topics)
    picked = {p["url"] for p in picks}
    return {"stories": [s for s in unique if s["url"] not in picked][:12], "asked": picks}
