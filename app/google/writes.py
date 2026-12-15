"""Create, edit and delete Google Calendar events from the screen.

Recurring events: edits and deletes apply to the single occurrence (its instance id) unless
the caller explicitly passes scope="series", which targets the recurring master.
After every write the affected calendar is re-synced, so the screen shows Google's result.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from app.config import Settings
from app.google.auth import GoogleError, GoogleSession, NeedsReconnect, calendar_path
from app.google.http import Transport
from app.services.recurrence import parse_time
from app.sync import google as sync

Scope = Literal["one", "series"]
WRITABLE_ROLES = ("owner", "writer")


class WriteError(Exception):
    """A user-facing reason the change wasn't made."""


@dataclass(frozen=True)
class EventInput:
    title: str
    all_day: bool
    start_date: date
    end_date: date               # inclusive last day (what people type), not Google's
    start_time: time | None = None
    end_time: time | None = None
    location: str | None = None
    color_id: str | None = None  # "1".."11", or None for the calendar/person default

    def validate(self) -> None:
        if not self.title.strip():
            raise WriteError("Give the event a title")
        if self.color_id is not None and self.color_id not in sync.EVENT_COLORS:
            raise WriteError("Unknown color")
        if self.all_day:
            if self.end_date < self.start_date:
                raise WriteError("The end date is before the start date")
        else:
            if self.start_time is None or self.end_time is None:
                raise WriteError("Pick a start and end time, or make it all day")
            if (self.end_date, self.end_time) <= (self.start_date, self.start_time):
                raise WriteError("The event has to end after it starts")


def google_times(inp: EventInput, tz_name: str) -> tuple[dict, dict]:
    if inp.all_day:
        return ({"date": inp.start_date.isoformat()},
                {"date": (inp.end_date + timedelta(days=1)).isoformat()})
    tz = ZoneInfo(tz_name)
    start = datetime.combine(inp.start_date, inp.start_time, tz)
    end = datetime.combine(inp.end_date, inp.end_time, tz)
    return ({"dateTime": start.isoformat(), "timeZone": tz_name},
            {"dateTime": end.isoformat(), "timeZone": tz_name})


def _body(inp: EventInput, tz_name: str) -> dict[str, Any]:
    start, end = google_times(inp, tz_name)
    return {
        "summary": " ".join(inp.title.split()),
        "location": (inp.location or "").strip(),
        "start": start,
        "end": end,
        "colorId": inp.color_id,  # null resets to the calendar color
    }


def writable_calendars(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM google_calendars WHERE selected = 1 AND access_role IN ('owner', 'writer')"
        " ORDER BY member_id IS NOT NULL, is_primary DESC, summary"
    ).fetchall()


def create(conn: sqlite3.Connection, settings: Settings, transport: Transport,
           calendar_id: str, inp: EventInput, now: datetime | None = None) -> None:
    inp.validate()
    cal = _writable(conn, calendar_id)
    session = GoogleSession(conn, settings, transport, now)
    body = {k: v for k, v in _body(inp, settings.app_timezone).items() if v is not None}
    _call(session, "POST", calendar_path(cal["id"], "/events"), json_body=body)
    _resync(conn, session, cal["id"], settings)


def update(conn: sqlite3.Connection, settings: Settings, transport: Transport,
           event: sqlite3.Row, inp: EventInput, scope: Scope = "one",
           now: datetime | None = None) -> None:
    inp.validate()
    cal = _writable(conn, event["calendar_id"])
    session = GoogleSession(conn, settings, transport, now)
    if scope == "series" and event["series_id"]:
        target, body = event["series_id"], _series_body(conn, event, inp, settings)
    else:
        target, body = event["google_event_id"], _body(inp, settings.app_timezone)
    _call(session, "PATCH", calendar_path(cal["id"], f"/events/{target}"), json_body=body)
    _resync(conn, session, cal["id"], settings)


def delete(conn: sqlite3.Connection, settings: Settings, transport: Transport,
           event: sqlite3.Row, scope: Scope = "one", now: datetime | None = None) -> None:
    cal = _writable(conn, event["calendar_id"])
    session = GoogleSession(conn, settings, transport, now)
    target = event["series_id"] if scope == "series" and event["series_id"] \
        else event["google_event_id"]
    _call(session, "DELETE", calendar_path(cal["id"], f"/events/{target}"))
    _resync(conn, session, cal["id"], settings)


def _series_body(conn: sqlite3.Connection, event: sqlite3.Row, inp: EventInput,
                 settings: Settings) -> dict[str, Any]:
    """Whole-series edits keep the series' dates; they change title, place, color and, for
    timed series, the time of day and length."""
    master = conn.execute(
        "SELECT start_json, end_json FROM google_events WHERE calendar_id = ? AND event_id = ?",
        (event["calendar_id"], event["series_id"]),
    ).fetchone()
    if master is None:
        raise WriteError("Couldn't find the series; try again after the next sync")
    body: dict[str, Any] = {
        "summary": " ".join(inp.title.split()),
        "location": (inp.location or "").strip(),
        "colorId": inp.color_id,
    }
    start_raw = json.loads(master["start_json"])
    series_all_day = "date" in start_raw
    if series_all_day != inp.all_day:
        raise WriteError("To switch between all-day and timed, change one event at a time")
    if not inp.all_day:
        start, tz_name = parse_time(start_raw, settings.app_timezone)
        tz = ZoneInfo(tz_name)
        first_day = start.astimezone(tz).date()
        length = (datetime.combine(inp.end_date, inp.end_time)
                  - datetime.combine(inp.start_date, inp.start_time))
        new_start = datetime.combine(first_day, inp.start_time, tz)
        body["start"] = {"dateTime": new_start.isoformat(), "timeZone": tz_name}
        body["end"] = {"dateTime": (new_start + length).astimezone(tz).isoformat(),
                       "timeZone": tz_name}
    return body


def _writable(conn: sqlite3.Connection, calendar_id: str | None) -> sqlite3.Row:
    cal = conn.execute("SELECT * FROM google_calendars WHERE id = ? AND selected = 1",
                       (calendar_id,)).fetchone()
    if cal is None:
        raise WriteError("That calendar isn't connected")
    if cal["access_role"] not in WRITABLE_ROLES:
        raise WriteError(f"“{cal['summary']}” is read-only")
    return cal


def _call(session: GoogleSession, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
    try:
        return session.request(method, path, **kwargs)
    except NeedsReconnect as e:
        raise WriteError("Google sign-in needs attention in Settings") from e
    except GoogleError as e:
        if e.status in (404, 410) and method == "DELETE":
            return {}  # already deleted at Google
        if e.status == 403:
            raise WriteError("Google says you don't have permission to change this") from e
        raise WriteError(f"Google didn't accept the change ({e})") from e
    except OSError as e:
        raise WriteError("Couldn't reach Google; check the internet connection") from e


def _resync(conn: sqlite3.Connection, session: GoogleSession, calendar_id: str,
            settings: Settings) -> None:
    with sync._lock:
        cal = conn.execute("SELECT * FROM google_calendars WHERE id = ?",
                           (calendar_id,)).fetchone()
        try:
            sync.sync_calendar(session, conn, cal, session.now, settings.app_timezone)
        except (GoogleError, OSError) as e:
            # The change went through; the screen catches up on the next sync.
            with conn:
                conn.execute("UPDATE google_calendars SET last_error = ? WHERE id = ?",
                             (str(e)[:300], calendar_id))
