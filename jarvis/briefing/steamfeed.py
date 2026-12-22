"""Steam for the briefing: the games you played lately, their news and patch notes, and wishlist
games on sale. Read from Steam's public web API (no key, no sign-in) plus Steam's own files on
this PC. The wishlist needs your Steam profile's "Game details" to be public; if it isn't, the
sale list is simply left out.
"""

from __future__ import annotations

import html
import json
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from ..tools.steam import _get, parse_vdf

log = logging.getLogger(__name__)

NEWS_URL = "https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/"
WISHLIST_URL = "https://api.steampowered.com/IWishlistService/GetWishlist/v1/"
ITEMS_URL = "https://api.steampowered.com/IStoreBrowseService/GetItems/v1/"
STEAMID64_BASE = 76561197960265728
CDN_HEADER = "https://cdn.cloudflare.steamstatic.com/steam/apps/{app}/header.jpg"


def steam_id(steam_dir: Path) -> str | None:
    """The 64-bit id of the account last signed in to Steam on this PC (config/loginusers.vdf)."""
    try:
        users = _get(parse_vdf((steam_dir / "config" / "loginusers.vdf").read_text(encoding="utf-8", errors="replace")),
                     "users") or {}
    except (OSError, ValueError):
        return None
    ids = [k for k, v in users.items() if isinstance(v, dict) and k.isdigit()]
    recent = [k for k in ids if str(_get(users[k], "MostRecent")) == "1"]
    return (recent or ids or [None])[0]


ASSET_BASE = "https://shared.cloudflare.steamstatic.com/store_item_assets/"


def header_art(app_id: int | str) -> str:
    """The game's banner at Steam's old fixed address. Newer games only have it at a hashed path
    (store_art); the page shows stripes if it doesn't load."""
    return CDN_HEADER.format(app=int(app_id))


def store_art(app_ids: list[int], client: httpx.Client) -> dict[int, str]:
    """Each game's banner as the store lists it: {app_id: https url}. One request for up to 50 games;
    games the store doesn't answer for are left out."""
    out: dict[int, str] = {}
    if not app_ids:
        return out
    query = {"ids": [{"appid": int(a)} for a in app_ids[:50]], "context": {"language": "english"},
             "data_request": {"include_assets": True}}
    r = client.get(ITEMS_URL, params={"input_json": json.dumps(query)})
    r.raise_for_status()
    for item in (r.json().get("response") or {}).get("store_items") or []:
        assets = item.get("assets") or {}
        fmt, name = str(assets.get("asset_url_format") or ""), str(assets.get("header") or "")
        if not fmt or not name or "${FILENAME}" not in fmt or "://" in fmt or ".." in fmt:
            continue
        out[int(item.get("appid") or 0)] = ASSET_BASE + fmt.replace("${FILENAME}", name)
    return out


_TAG = re.compile(r"<[^>]+>|\[/?[a-z0-9*]+(?:=[^\]]*)?\]", re.IGNORECASE)


def plain(text: str, limit: int = 220) -> str:
    """News bodies come with HTML or Steam's BBCode: keep words only, cut at a sentence if we can."""
    t = html.unescape(_TAG.sub(" ", text or ""))
    t = re.sub(r"\{STEAM_CLAN_IMAGE\}\S*|https?://\S+", " ", t)
    t = " ".join(t.split())
    if len(t) <= limit:
        return t
    cut = t[:limit]
    stop = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return (cut[: stop + 1] if stop > limit * 0.5 else cut.rsplit(" ", 1)[0] + "…").strip()


def recent_games(games, playtime: dict[str, int], now: datetime, days: int = 30, limit: int = 8,
                 two_weeks: dict[str, int] | None = None) -> list[dict[str, Any]]:
    """Installed games played in the last `days` days, most recent first. total_min is all time;
    recent_min is Steam's last-two-weeks figure (None when Steam doesn't give one)."""
    since = now.timestamp() - days * 86400
    out = []
    for g in sorted(games, key=lambda g: g.last_played, reverse=True):
        if g.last_played < since:
            break
        out.append({"app_id": int(g.app_id), "name": g.name, "last_played": g.last_played,
                    "total_min": playtime.get(str(g.app_id), 0),
                    "recent_min": two_weeks.get(str(g.app_id), 0) if two_weeks else None})
        if len(out) >= limit:
            break
    return out


_IMG = re.compile(r"\[img\]\s*([^\[\s]+)\s*\[/img\]|<img\b[^<>]{0,500}?src=[\"']([^\"']+)[\"']|(\{STEAM_CLAN_IMAGE\}/\S+?\.(?:jpe?g|png|gif|webp))",
                  re.IGNORECASE)
CLAN_IMAGES = "https://clan.cloudflare.steamstatic.com/images"


def first_image(contents: str) -> str:
    """The post's first picture as an https URL ("" if none). Steam writes its own uploads as
    {STEAM_CLAN_IMAGE}/..."""
    for m in _IMG.finditer((contents or "")[:20000]):  # pictures come first; long posts aren't scanned whole
        url = (m.group(1) or m.group(2) or m.group(3) or "").replace("{STEAM_CLAN_IMAGE}", CLAN_IMAGES)
        if url.startswith("https://") and not any(c in url for c in "\"'<> "):
            return url
    return ""


def game_news(app_id: int, client: httpx.Client, since_ts: float, count: int = 4) -> list[dict[str, Any]]:
    """Official announcements and patch notes (Steam's own news feed), newest first."""
    r = client.get(NEWS_URL, params={"appid": app_id, "count": count, "maxlength": 0, "format": "json",
                                     "feeds": "steam_community_announcements"})
    r.raise_for_status()
    items = (r.json().get("appnews") or {}).get("newsitems") or []
    out = []
    for n in items:
        official = n.get("feedname") == "steam_community_announcements" or n.get("feed_type") == 1
        if not official or int(n.get("date") or 0) < since_ts:
            continue
        title = " ".join(str(n.get("title") or "").split())
        tags = [t.lower() for t in n.get("tags") or []]
        patch = "patchnotes" in tags or bool(re.search(r"\b(patch|hotfix|update)\b", title, re.IGNORECASE))
        url = str(n.get("url") or "")
        contents = str(n.get("contents") or "")
        out.append({"app_id": app_id, "title": title, "summary": plain(contents),
                    "url": url if url.startswith("https://") else "", "date": int(n["date"]), "patch": patch,
                    "image": first_image(contents)})
    return out


def wishlist_sales(sid: str, client: httpx.Client, country: str = "", limit: int = 6) -> dict[str, Any] | None:
    """{"count": wishlist size, "sales": [...]} or None when the wishlist can't be read (private)."""
    r = client.get(WISHLIST_URL, params={"steamid": sid})
    if r.status_code in (401, 403):
        return None
    r.raise_for_status()
    response = r.json().get("response") or {}
    if "items" not in response:  # a private wishlist answers with an empty response
        return None
    items = response["items"] or []
    if not items:
        return {"count": 0, "sales": []}
    ids = [int(i["appid"]) for i in items if "appid" in i][:200]
    sales = []
    for start in range(0, len(ids), 50):
        query = {"ids": [{"appid": a} for a in ids[start:start + 50]],
                 "context": {"language": "english", **({"country_code": country} if country else {})},
                 "data_request": {"include_basic_info": False}}
        r = client.get(ITEMS_URL, params={"input_json": json.dumps(query)})
        r.raise_for_status()
        for item in (r.json().get("response") or {}).get("store_items") or []:
            buy = item.get("best_purchase_option") or {}
            pct = int(buy.get("discount_pct") or 0)
            if pct <= 0:
                continue
            ends = [int(d.get("discount_end_date") or 0) for d in buy.get("active_discounts") or []]
            sales.append({"app_id": int(item.get("appid") or 0), "name": item.get("name") or "",
                          "pct": pct, "price": buy.get("formatted_final_price") or "",
                          "was": buy.get("formatted_original_price") or "",
                          "ends": max(ends) if ends else 0,
                          "url": f"https://store.steampowered.com/app/{int(item.get('appid') or 0)}/"})
    sales.sort(key=lambda s: (-int(s["pct"]), str(s["name"])))
    return {"count": len(ids), "sales": [s for s in sales if s["name"]][:limit]}


def section(steam, client: httpx.Client, now: datetime, news_days: int, country: str = "") -> dict[str, Any]:
    """The games section. Pieces that fail are left out; the rest still shows."""
    try:
        playtime = steam.playtime_minutes()
    except Exception as e:
        log.info("No Steam play times: %s", e)
        playtime = {}
    try:
        two_weeks = steam.playtime_minutes("Playtime2wks")
    except Exception as e:
        log.info("No two-week play times: %s", e)
        two_weeks = {}
    games = recent_games(steam.games(refresh=True), playtime, now, two_weeks=two_weeks or None)
    try:
        art = store_art([int(g["app_id"]) for g in games], client)
    except (httpx.HTTPError, ValueError, TypeError) as e:
        log.info("Steam store art failed: %s", e)
        art = {}
    for g in games:
        g["art"] = art.get(int(g["app_id"])) or header_art(g["app_id"])
    since = now.timestamp() - news_days * 86400
    news: list[dict[str, Any]] = []
    for g in games[:6]:
        try:
            for n in game_news(g["app_id"], client, since):
                news.append({**n, "game": g["name"], "art": g["art"]})
        except (httpx.HTTPError, ValueError) as e:
            log.info("Steam news for %s failed: %s", g["name"], e)
    news.sort(key=lambda n: n["date"], reverse=True)
    out: dict[str, Any] = {"recent": games, "news": news[:8], "wishlist": None}
    sid = steam_id(steam.steam_dir)
    if sid:
        try:
            out["wishlist"] = wishlist_sales(sid, client, country)
        except (httpx.HTTPError, ValueError, KeyError) as e:
            log.info("Steam wishlist failed: %s", e)
    return out
