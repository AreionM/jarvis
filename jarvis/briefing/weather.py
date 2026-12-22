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
from datetime import datetime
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

    import ctypes

    # Each build runs on a fresh worker thread: give it its own COM apartment for the call.
    inited = ctypes.windll.ole32.CoInitializeEx(None, 0) in (0, 1)  # S_OK / S_FALSE
    try:
        return asyncio.run(ask())
    except Exception as e:
        log.info("Windows location failed: %s", e)
        return None
    finally:
        if inited:
            ctypes.windll.ole32.CoUninitialize()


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
        "temp": round(cur["temperature_2m"]) if cur.get("temperature_2m") is not None else None,
        "sky": describe(cur.get("weather_code")),
        "wind": round(cur["wind_speed_10m"]) if cur.get("wind_speed_10m") is not None else None,
        "hi": days[0]["hi"] if days else None, "lo": days[0]["lo"] if days else None,
        "sunset": sunset[11:16] if len(sunset) >= 16 else "",
        "rain_from": rain_from, "hours": hours[:6], "days": days,
    }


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


def section(cfg, now: datetime, client: httpx.Client) -> dict[str, Any] | None:
    imperial = cfg.units == "imperial" or (cfg.units == "auto" and imperial_by_default())
    loc = resolve_location(cfg.location, cfg.city, client, now)
    if loc is None:
        return None
    raw = fetch(loc, imperial, client)
    w = summarize(raw, now, imperial, loc.get("name") or "")
    w["located"] = "auto location" if loc.get("source") == "windows" else (loc.get("name") or cfg.city)
    return w
