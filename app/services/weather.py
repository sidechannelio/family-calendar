"""Weather for the screensaver from Open-Meteo (free, no API key).

A place is looked up once when it's set in Settings; the 3-day forecast is fetched in the
background and stored, so the screensaver never waits on the network and keeps showing the
last forecast when the internet is down.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from app.services.timeutil import parse_utc_str, to_utc_str
from app.sync.canvas import fetch

log = logging.getLogger(__name__)

Fetcher = Callable[[str], bytes]
GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
STALE_AFTER = timedelta(hours=3)
_LAT_LON = re.compile(r"^\s*(-?\d{1,2}(?:\.\d+)?)\s*,\s*(-?\d{1,3}(?:\.\d+)?)\s*$")

# WMO weather codes (as Open-Meteo reports them) -> (label, icon name in screensaver.html).
CODES = {
    0: ("Clear", "sun"), 1: ("Mostly clear", "sun"), 2: ("Partly cloudy", "partly"),
    3: ("Cloudy", "cloud"), 45: ("Fog", "fog"), 48: ("Fog", "fog"),
    51: ("Drizzle", "rain"), 53: ("Drizzle", "rain"), 55: ("Drizzle", "rain"),
    56: ("Freezing drizzle", "rain"), 57: ("Freezing drizzle", "rain"),
    61: ("Light rain", "rain"), 63: ("Rain", "rain"), 65: ("Heavy rain", "rain"),
    66: ("Freezing rain", "rain"), 67: ("Freezing rain", "rain"),
    71: ("Light snow", "snow"), 73: ("Snow", "snow"), 75: ("Heavy snow", "snow"),
    77: ("Snow grains", "snow"), 80: ("Showers", "rain"), 81: ("Showers", "rain"),
    82: ("Heavy showers", "rain"), 85: ("Snow showers", "snow"), 86: ("Snow showers", "snow"),
    95: ("Thunderstorms", "storm"), 96: ("Thunderstorms", "storm"), 99: ("Thunderstorms", "storm"),
}


class WeatherError(ValueError):
    pass


@dataclass(frozen=True)
class Day:
    date: date
    label: str
    icon: str
    high: int
    low: int
    rain_chance: int | None


@dataclass(frozen=True)
class Weather:
    place: str
    unit: str  # "°F" / "°C"
    now_temp: int | None
    now_label: str
    now_icon: str
    days: list[Day]
    stale: bool  # the last forecast is old (couldn't update)


def describe(code: int | None) -> tuple[str, str]:
    return CODES.get(code if code is not None else -1, ("", "cloud"))


def _get_json(url: str, fetcher: Fetcher | None) -> dict:
    try:
        return json.loads((fetcher or fetch)(url))
    except Exception as e:
        raise WeatherError(f"Couldn't reach Open-Meteo ({type(e).__name__})") from e


def geocode(query: str, fetcher: Fetcher | None = None) -> tuple[str, float, float]:
    """(place label, latitude, longitude) for a place name, ZIP/postal code or "lat, lon"."""
    query = " ".join(query.split())
    if not query:
        raise WeatherError("Enter a town or city")
    m = _LAT_LON.match(query)
    if m:
        lat, lon = float(m.group(1)), float(m.group(2))
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise WeatherError("Latitude must be -90 to 90 and longitude -180 to 180")
        return f"{lat:.3f}, {lon:.3f}", lat, lon
    params = urllib.parse.urlencode({"name": query, "count": 1, "language": "en",
                                     "format": "json"})
    found = (_get_json(f"{GEOCODE_URL}?{params}", fetcher).get("results") or [None])[0]
    if not found:
        raise WeatherError(f"Couldn't find “{query}”. Try “Town, State” or a ZIP code")
    parts = [found.get("name"), found.get("admin1")]
    if found.get("country_code") not in ("US", None):
        parts.append(found.get("country"))
    label = ", ".join(p for p in parts if p)
    return label, float(found["latitude"]), float(found["longitude"])


def set_place(conn: sqlite3.Connection, place: str, lat: float, lon: float, units: str) -> None:
    if units not in ("fahrenheit", "celsius"):
        raise WeatherError("Pick °F or °C")
    with conn:
        conn.execute(
            "INSERT INTO weather (id, place, latitude, longitude, units) VALUES (1, ?, ?, ?, ?)"
            " ON CONFLICT (id) DO UPDATE SET place = excluded.place,"
            " latitude = excluded.latitude, longitude = excluded.longitude,"
            " units = excluded.units, forecast_json = NULL, fetched_at = NULL,"
            " last_error = NULL",
            (place, lat, lon, units),
        )


def clear_place(conn: sqlite3.Connection) -> None:
    with conn:
        conn.execute("DELETE FROM weather")


def refresh(conn: sqlite3.Connection, timezone: str, now: datetime,
            fetcher: Fetcher | None = None) -> bool:
    """Fetch the forecast for the saved place. Failures keep the last forecast."""
    row = conn.execute("SELECT * FROM weather").fetchone()
    if row is None:
        return True
    params = urllib.parse.urlencode({
        "latitude": row["latitude"], "longitude": row["longitude"],
        "current": "temperature_2m,weather_code",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
                 "precipitation_probability_max",
        "timezone": timezone, "forecast_days": 3, "temperature_unit": row["units"],
    })
    try:
        body = _get_json(f"{FORECAST_URL}?{params}", fetcher)
        if "daily" not in body:
            raise WeatherError(str(body.get("reason") or "No forecast in the reply")[:200])
    except WeatherError as e:
        log.warning("weather update failed: %s", e)
        with conn:
            conn.execute("UPDATE weather SET last_error = ?", (str(e),))
        return False
    with conn:
        conn.execute("UPDATE weather SET forecast_json = ?, fetched_at = ?, last_error = NULL",
                     (json.dumps(body), to_utc_str(now)))
    return True


def load(conn: sqlite3.Connection, today: date, now: datetime) -> Weather | None:
    """The stored forecast from today on, or None if there's no place or no forecast yet."""
    row = conn.execute("SELECT * FROM weather").fetchone()
    if row is None or not row["forecast_json"]:
        return None
    body = json.loads(row["forecast_json"])
    daily = body.get("daily", {})
    days = []
    for i, day in enumerate(daily.get("time", [])):
        d = date.fromisoformat(day)
        if d < today:
            continue
        label, icon = describe(_at(daily, "weather_code", i))
        rain = _at(daily, "precipitation_probability_max", i)
        days.append(Day(d, label, icon, round(_at(daily, "temperature_2m_max", i) or 0),
                        round(_at(daily, "temperature_2m_min", i) or 0),
                        None if rain is None else int(rain)))
    current = body.get("current") or {}
    now_label, now_icon = describe(current.get("weather_code"))
    stale = now - parse_utc_str(row["fetched_at"]) > STALE_AFTER
    temp = current.get("temperature_2m")
    return Weather(
        place=row["place"], unit="°C" if row["units"] == "celsius" else "°F",
        # A current reading hours old is misleading; the daily highs and lows still help.
        now_temp=None if stale or temp is None else round(temp),
        now_label=now_label, now_icon=now_icon, days=days[:3], stale=stale,
    )


def _at(daily: dict, key: str, i: int):
    values = daily.get(key) or []
    return values[i] if i < len(values) else None
