"""Weather for the briefing, from Open-Meteo (free, no key, no account).

Location: with [briefing] location = "auto", Windows' own location service is asked first (it
works if Settings > Privacy > Location allows desktop apps); if that's off or fails, the city
from [briefing] city is looked up instead. Only the coordinates are sent to Open-Meteo.
"""

from __future__ import annotations

import asyncio
import locale
import logging
import sys
import threading
import time
from datetime import datetime, timedelta
from typing import Any

import httpx

from .store import BRIEFING_DIR, read_json, write_json

log = logging.getLogger(__name__)

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
LOCATION_FILE = BRIEFING_DIR / "location.json"
LOCATION_MAX_AGE_S = 6 * 3600

# WMO weather codes (Open-Meteo) in plain words.
_CODES = {
    0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "cloudy", 45: "fog", 48: "fog",
    51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 56: "freezing drizzle", 57: "freezing drizzle",
    61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "freezing rain",
    71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains",
    80: "showers", 81: "showers", 82: "heavy showers", 85: "snow showers", 86: "snow showers",
    95: "thunderstorms", 96: "thunderstorms with hail", 99: "thunderstorms with hail",
}
WET = {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 71, 73, 75, 77, 80, 81, 82, 85, 86, 95, 96, 99}


def describe(code: int | None) -> str:
    return _CODES.get(int(code), "mixed") if code is not None else "unknown"


def region() -> str:
    """The two-letter country set in Windows (Settings > Time & language > Region), e.g. "US".
    Used for Fahrenheit and for Steam store prices. "" if unknown."""
    code = ""
    if sys.platform == "win32":
        try:
            import ctypes

            buf = ctypes.create_unicode_buffer(16)
            if ctypes.windll.kernel32.GetUserDefaultGeoName(buf, 16):
                code = buf.value
        except Exception:
            pass
    if not code:
        loc = locale.getlocale()[0] or ""
        code = loc.split("_")[-1] if "_" in loc else ""
    code = code.upper()
    return code if len(code) == 2 and code.isalpha() else ""


def imperial_by_default() -> bool:
    """Fahrenheit for the US (and a few others)."""
    return region() in {"US", "LR", "MM", "BS", "BZ", "KY", "PW"}


# -- location ------------------------------------------------------------------------------------

def windows_location(timeout_s: float = 8.0) -> tuple[float, float] | None:
    """Ask Windows for the PC's position (Wi-Fi based, no GPS needed). None if it's off or fails."""
    if sys.platform != "win32":
        return None
    try:
        from winrt.windows.devices.geolocation import GeolocationAccessStatus, Geolocator
    except ImportError:
        log.info("Windows location needs the winrt-Windows.Devices.Geolocation package")
        return None

    async def ask() -> tuple[float, float] | None:
        status = await Geolocator.request_access_async()
        if status != GeolocationAccessStatus.ALLOWED:
            log.info("Windows location is off for apps (%s)", status)
            return None
        pos = await asyncio.wait_for(Geolocator().get_geoposition_async(), timeout_s)
        p = pos.coordinate.point.position
        return round(p.latitude, 2), round(p.longitude, 2)  # about 1 km: enough for weather

    from .. import comthread

    # On the shared COM thread, so the WinRT objects are made and freed in one apartment
    # (see docs/crashes.md).
    try:
        return comthread.shared().run(lambda: asyncio.run(ask()), timeout=timeout_s + 4, collect=True)
    except Exception as e:
        log.info("Windows location failed: %s", e)
        return None


def geocode(city: str, client: httpx.Client) -> dict[str, Any] | None:
    r = client.get(GEOCODE_URL, params={"name": city, "count": 1, "language": "en", "format": "json"})
    r.raise_for_status()
    hits = r.json().get("results") or []
    if not hits:
        return None
    h = hits[0]
    return {"lat": h["latitude"], "lon": h["longitude"], "name": h.get("name") or city, "source": "city"}


def resolve_location(mode: str, city: str, client: httpx.Client, now: datetime,
                     ask_windows=windows_location) -> dict[str, Any] | None:
    """{lat, lon, name, source} or None. Cached a few hours so Windows isn't asked every time."""
    if mode == "off":
        return None
    cached = read_json(LOCATION_FILE, {})
    fresh = cached and now.timestamp() - cached.get("at", 0) < LOCATION_MAX_AGE_S
    if fresh and cached.get("mode") == mode and cached.get("city", "") == city:
        return cached
    loc: dict[str, Any] | None = None
    if mode == "auto":
        pos = ask_windows()
        if pos:
            loc = {"lat": pos[0], "lon": pos[1], "name": "", "source": "windows"}
    if loc is None and city.strip():
        try:
            loc = geocode(city.strip(), client)
        except httpx.HTTPError as e:
            log.info("Couldn't look up %s: %s", city, e)
    if loc is None:
        return cached or None  # yesterday's place is better than none
    loc.update(at=now.timestamp(), mode=mode, city=city)
    write_json(LOCATION_FILE, loc)
    return loc


# -- forecast ------------------------------------------------------------------------------------

def fetch(loc: dict[str, Any], imperial: bool, client: httpx.Client) -> dict[str, Any]:
    params: dict[str, Any] = {
        "latitude": loc["lat"], "longitude": loc["lon"], "timezone": "auto", "forecast_days": 7,
        "current": "temperature_2m,weather_code,wind_speed_10m",
        "hourly": "temperature_2m,precipitation_probability,weather_code",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,sunset,precipitation_probability_max",
    }
    if imperial:
        params.update(temperature_unit="fahrenheit", wind_speed_unit="mph")
    r = client.get(FORECAST_URL, params=params)
    r.raise_for_status()
    return r.json()


def summarize(raw: dict[str, Any], now: datetime, imperial: bool, place: str = "") -> dict[str, Any]:
    """The weather section: now, today's hours (every 3 h from now), the week, and when rain starts."""
    cur = raw.get("current") or {}
    hourly = raw.get("hourly") or {}
    daily = raw.get("daily") or {}
    times = hourly.get("time") or []
    today = now.strftime("%Y-%m-%d")
    hours = []
    rain_from = None
    for i, t in enumerate(times):
        if not t.startswith(today) or (hourly.get("temperature_2m") or [None] * len(times))[i] is None:
            continue
        hour = int(t[11:13])
        code = (hourly.get("weather_code") or [None] * len(times))[i]
        pp = (hourly.get("precipitation_probability") or [None] * len(times))[i]
        wet = code in WET or (pp or 0) >= 50
        if hour >= now.hour and wet and rain_from is None:
            rain_from = hour
        if hour >= now.hour and hour % 3 == 0:
            hours.append({"hour": hour, "temp": round(hourly["temperature_2m"][i]), "wet": wet,
                          "sky": describe(code)})
    days = []
    for i, d in enumerate(daily.get("time") or []):
        if daily["temperature_2m_max"][i] is None or daily["temperature_2m_min"][i] is None:
            continue
        days.append({
            "date": d, "sky": describe(daily["weather_code"][i]),
            "hi": round(daily["temperature_2m_max"][i]), "lo": round(daily["temperature_2m_min"][i]),
            "rain_pct": (daily.get("precipitation_probability_max") or [None] * 7)[i],
        })
    sunset = (daily.get("sunset") or [""])[0]
    unit = "F" if imperial else "C"
    return {
        "place": place, "unit": unit, "wind_unit": "mph" if imperial else "km/h",
        "as_of": str(cur.get("time") or ""),  # when Open-Meteo last updated "current" (every 15 min)
        "temp": round(cur["temperature_2m"]) if cur.get("temperature_2m") is not None else None,
        "sky": describe(cur.get("weather_code")),
        "wind": round(cur["wind_speed_10m"]) if cur.get("wind_speed_10m") is not None else None,
        "hi": days[0]["hi"] if days else None, "lo": days[0]["lo"] if days else None,
        "sunset": sunset[11:16] if len(sunset) >= 16 else "",
        "rain_from": rain_from, "hours": hours[:6], "days": days, "next": _next_hours(hourly, now),
    }


def _next_hours(hourly: dict[str, Any], now: datetime, span: int = 36) -> list[dict[str, Any]]:
    """Every hour from now for `span` hours (for "tonight" and "will it rain"): {t, temp, wet, pp, sky}."""
    times = hourly.get("time") or []
    start = now.strftime("%Y-%m-%dT%H:00")
    temps = hourly.get("temperature_2m") or [None] * len(times)
    codes = hourly.get("weather_code") or [None] * len(times)
    pps = hourly.get("precipitation_probability") or [None] * len(times)
    out = []
    for i, t in enumerate(times):
        if t < start or temps[i] is None:
            continue
        out.append({"t": t, "temp": round(temps[i]), "pp": pps[i], "sky": describe(codes[i]),
                    "wet": codes[i] in WET or (pps[i] or 0) >= 50})
        if len(out) >= span:
            break
    return out


def spoken(w: dict[str, Any]) -> str:
    """ "Four degrees and clear, rain after six." """
    if w.get("temp") is None:
        return ""
    sky = w["sky"]
    text = f"{w['temp']} degrees and {sky}"
    if w.get("rain_from") is not None and not any(x in sky for x in ("rain", "drizzle", "shower", "snow", "thunder")):
        h = w["rain_from"]
        text += f", rain from {h % 12 or 12} {'AM' if h < 12 else 'PM'}"
    elif w.get("hi") is not None and w["hi"] - (w["temp"] or 0) >= 3:
        text += f", up to {w['hi']} later"
    return text + "."


def _clock(hour: int) -> str:
    return "midnight" if hour == 0 else "noon" if hour == 12 else f"{hour % 12} {'AM' if hour < 12 else 'PM'}"


_WET_WORDS = ("rain", "drizzle", "shower", "snow", "thunder")


def answer(w: dict[str, Any], when: str, now: datetime, focus: str = "general") -> str:
    """One or two spoken sentences for a weather question, not the briefing.
    when: now | today | tonight | tomorrow | week. focus: general | rain | temperature | wind."""
    if w.get("temp") is None:
        return "I couldn't get the weather."
    days = w.get("days") or []
    nxt = w.get("next") or []
    today = now.strftime("%Y-%m-%d")
    tomorrow = (now + timedelta(days=1)).strftime("%Y-%m-%d")

    def hours_between(a: str, b: str) -> list[dict[str, Any]]:
        return [h for h in nxt if a <= h["t"] < b]

    def first_wet(hs: list[dict[str, Any]]) -> dict[str, Any] | None:
        return next((h for h in hs if h["wet"]), None)

    if when == "tonight":
        if now.hour < 6:  # after midnight "tonight" is the rest of this night
            hs = hours_between(now.strftime("%Y-%m-%dT%H:00"), f"{today}T06:00")
        else:
            evening = max(now.hour, 18)
            hs = hours_between(f"{today}T{evening:02d}:00", f"{tomorrow}T06:00")
        if not hs:
            return "I don't have tonight's forecast."
        low = min(h["temp"] for h in hs)
        wet = first_wet(hs)
        rain = (f"rain likely from {_clock(int(wet['t'][11:13]))}" if wet else "dry")
        if focus == "rain":
            return (f"Yes, {rain} tonight." if wet else "No rain expected tonight.")
        return f"Tonight: down to {low} degrees, {rain}."
    if when == "tomorrow":
        d = next((x for x in days if x["date"] == tomorrow), None)
        if d is None:
            return "I don't have tomorrow's forecast."
        pct = d.get("rain_pct")
        if focus == "rain":
            if pct is None:
                return f"Tomorrow looks {d['sky']}."
            return (f"Probably, a {pct} percent chance of rain tomorrow." if pct >= 50
                    else f"Probably not, a {pct} percent chance of rain tomorrow.")
        rain = f", {pct} percent chance of rain" if pct else ""
        return f"Tomorrow: {d['sky']}, high {d['hi']}, low {d['lo']}{rain}."
    if when == "week":
        week = days[:7]
        if not week:
            return "I don't have the week's forecast."
        wet_days = [datetime.strptime(x["date"], "%Y-%m-%d").strftime("%A") for x in week if (x.get("rain_pct") or 0) >= 50]
        his = [x["hi"] for x in week]
        rain = ("rain likely " + (", ".join(wet_days[:-1]) + " and " + wet_days[-1] if len(wet_days) > 1 else wet_days[0])
                if wet_days else "no rain likely")
        if focus == "rain":
            return rain[0].upper() + rain[1:] + " this week."
        return f"This week: highs {min(his)} to {max(his)}, {rain}."
    if when == "today":
        hs = hours_between(now.strftime("%Y-%m-%dT%H:00"), f"{tomorrow}T00:00")
        wet = first_wet(hs)
        if focus == "rain":
            if any(x in w["sky"] for x in _WET_WORDS):
                return f"Yes, it's {w['sky']} now."
            return (f"Yes, rain likely from {_clock(int(wet['t'][11:13]))}." if wet else "No rain expected today.")
        wet_now = any(x in w["sky"] for x in _WET_WORDS)
        rain = ("" if wet_now else f", rain from {_clock(int(wet['t'][11:13]))}" if wet else ", staying dry")
        return f"Today: {w['sky']}, high {w['hi']}, low {w['lo']}{rain}."
    # now
    if focus == "rain":
        if any(x in w["sky"] for x in _WET_WORDS):
            return f"Yes, it's {w['sky']} right now."
        wet = first_wet(nxt[:6])
        return (f"Not right now; rain likely from {_clock(int(wet['t'][11:13]))}." if wet else "No, it's dry out.")
    if focus == "wind" and w.get("wind") is not None:
        return f"Wind is {w['wind']} {w['wind_unit']} right now."
    text = f"It's {w['temp']} degrees and {w['sky']}"
    if focus != "temperature":
        wet = first_wet(nxt[1:6])
        if wet and not any(x in w["sky"] for x in _WET_WORDS):
            text += f", rain from {_clock(int(wet['t'][11:13]))}"
    return text + "."


def section(cfg, now: datetime, client: httpx.Client) -> dict[str, Any] | None:
    imperial = cfg.units == "imperial" or (cfg.units == "auto" and imperial_by_default())
    loc = resolve_location(cfg.location, cfg.city, client, now)
    if loc is None:
        return None
    raw = fetch(loc, imperial, client)
    w = summarize(raw, now, imperial, loc.get("name") or "")
    w["located"] = "auto location" if loc.get("source") == "windows" else (loc.get("name") or cfg.city)
    return w


class WeatherNow:
    """The `weather` tool: answers one weather question from the briefing's source, without the
    rest of the briefing. Every question fetches the forecast fresh (Open-Meteo's "current" values
    are refreshed every 15 minutes); the last good one is only used, with its age said, when the
    service can't be reached."""

    def __init__(self, cfg, client: httpx.Client | None = None, now=datetime.now, clock=time.monotonic):
        self.cfg = cfg  # BriefingConfig
        self._client = client
        self._now = now
        self._clock = clock
        self._lock = threading.Lock()
        self._last: tuple[datetime, dict[str, Any]] | None = None

    def fetch(self) -> dict[str, Any] | None:
        client = self._client or httpx.Client(timeout=8.0, follow_redirects=True)
        try:
            w = section(self.cfg, self._now(), client)
        finally:
            if self._client is None:
                client.close()
        if w is not None:
            with self._lock:
                self._last = (self._now(), w)
        return w

    def __call__(self, when: str = "now", focus: str = "general"):
        from ..tools.base import Result, ToolError

        if when not in ("now", "today", "tonight", "tomorrow", "week"):
            when = "now"
        if focus not in ("general", "rain", "temperature", "wind"):
            focus = "general"
        if self.cfg.location == "off":
            raise ToolError("Weather is off: set a location in the briefing settings.")
        try:
            w = self.fetch()
        except (httpx.HTTPError, ValueError, KeyError) as e:
            log.info("Weather failed: %s", e)
            with self._lock:
                last = self._last
            if last is None:
                raise ToolError("I can't reach the weather service right now.") from e
            mins = max(1, round((self._now() - last[0]).total_seconds() / 60))
            age = f"{mins} minutes" if mins < 90 else f"{round(mins / 60)} hours"
            return Result.done(f"I can't reach the weather service. As of {age} ago: "
                               + answer(last[1], when, last[0] if when == "now" else self._now(), focus),
                               news=True)
        if w is None:
            raise ToolError("I don't know where you are. Set a city in the briefing settings.")
        return Result.done(answer(w, when, self._now(), focus), news=True)
