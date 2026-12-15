"""Calendars from .ics links or uploaded .ics files.

The last good feed body is stored, so a failed refresh keeps showing the old events and the
display window can slide forward without re-downloading. Recurring events, overridden and
cancelled occurrences (RECURRENCE-ID), VTIMEZONE/TZID and X-WR-TIMEZONE are handled by the
recurring-ical-events library.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import urllib.parse
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta, tzinfo

import icalendar
import recurring_ical_events
import x_wr_timezone

from app.services.recurrence import instance_key
from app.services.timeutil import to_utc_str
from app.sync.canvas import fetch

log = logging.getLogger(__name__)

SOURCE = "ics"
MAX_BYTES = 5 * 1024 * 1024
WINDOW_PAST = timedelta(days=90)
WINDOW_FUTURE = timedelta(days=400)
_lock = threading.Lock()

Fetcher = Callable[[str], bytes]


class IcsError(ValueError):
    pass


def calendar_key(cal_id: int) -> str:
    return f"ics:{cal_id}"


def normalize_url(raw: str) -> str:
    url = raw.strip()
    if url.lower().startswith("webcal://"):
        url = "https://" + url[len("webcal://"):]
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise IcsError("Enter a link starting with https://, http:// or webcal://")
    return url


def describe_source(url: str | None) -> str:
    """What the settings page shows instead of the link itself (links often hold tokens)."""
    if not url:
        return "Uploaded file"
    return f"Link · {urllib.parse.urlsplit(url).hostname}"


def parse(data: bytes | str) -> icalendar.Calendar:
    raw = data.encode() if isinstance(data, str) else data
    if len(raw) > MAX_BYTES:
        raise IcsError("Calendar file is larger than 5 MB")
    if not raw.lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"BEGIN:VCALENDAR"):
        raise IcsError("That isn't an iCalendar (.ics) calendar")
    try:
        cal = icalendar.Calendar.from_ical(raw)
        return x_wr_timezone.to_standard(cal)
    except ValueError as e:
        raise IcsError(f"Couldn't read the calendar: {e}") from e


def expand(cal: icalendar.Calendar, now: datetime, tz: tzinfo) -> list[tuple]:
    """(ext_id, title, location, all_day, start_at, end_at) for the display window."""
    rows: dict[str, tuple] = {}
    window = (now - WINDOW_PAST, now + WINDOW_FUTURE)
    for ev in recurring_ical_events.of(cal).between(*window):
        if str(ev.get("STATUS", "")).upper() == "CANCELLED" or "DTSTART" not in ev:
            continue
        start = _value(ev.decoded("DTSTART"), tz)
        if "DTEND" in ev:
            end = _value(ev.decoded("DTEND"), tz)
        elif "DURATION" in ev:
            end = start + ev.decoded("DURATION")
        else:
            end = start + timedelta(days=1) if not isinstance(start, datetime) else start
        all_day = not isinstance(start, datetime)
        if isinstance(end, datetime) != isinstance(start, datetime):
            continue  # malformed: mixed date/datetime
        if end < start:
            end = start
        if all_day and end == start:
            end = start + timedelta(days=1)
        ext_id = f"{ev.get('UID', '')}|{instance_key(start)}"
        fmt = (lambda d: d.isoformat()) if all_day else to_utc_str
        rows[ext_id] = (ext_id, str(ev.get("SUMMARY", "")).strip() or "Busy",
                        str(ev.get("LOCATION", "")).strip() or None, int(all_day),
                        fmt(start), fmt(end))
    return list(rows.values())


def _value(v: date | datetime, tz: tzinfo) -> date | datetime:
    if isinstance(v, datetime):
        if v.tzinfo is None:  # floating time: read as local
            v = v.replace(tzinfo=tz)
        return v.astimezone(UTC)
    return v


def materialize(conn: sqlite3.Connection, cal_id: int, now: datetime, tz: tzinfo) -> int:
    row = conn.execute("SELECT member_id, content FROM ics_calendars WHERE id = ?",
                       (cal_id,)).fetchone()
    if row is None or not row["content"]:
        return 0
    rows = expand(parse(row["content"]), now, tz)
    key = calendar_key(cal_id)
    with conn:
        conn.execute("DELETE FROM events WHERE calendar_id = ?", (key,))
        conn.executemany(
            "INSERT INTO events (source, external_id, calendar_id, member_id, title, location,"
            " all_day, start_at, end_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(SOURCE, f"{key}|{ext}", key, row["member_id"], *rest) for ext, *rest in rows],
        )
        conn.execute("UPDATE ics_calendars SET event_count = ? WHERE id = ?", (len(rows), cal_id))
    return len(rows)


def _download(url: str, fetcher: Fetcher | None) -> str:
    try:
        data = (fetcher or fetch)(url)
    except Exception as e:
        # Links can carry private tokens: keep them out of messages and logs.
        raise IcsError(f"Couldn't download it ({type(e).__name__}: {e})"
                       .replace(url, "<link>")[:300]) from e
    parse(data)  # validate before replacing the last good copy
    return data.decode("utf-8", errors="replace")


def add(
    conn: sqlite3.Connection, name: str, member_id: int | None, tz: tzinfo, *,
    url: str | None = None, content: bytes | None = None,
    fetcher: Fetcher | None = None, now: datetime | None = None,
) -> int:
    """Validate the source, then save the calendar and show its events. Raises IcsError."""
    now = now or datetime.now(UTC)
    name = " ".join(name.split())[:80]
    if not name:
        raise IcsError("Give the calendar a name")
    if (url is None) == (content is None):
        raise IcsError("Add either a link or a file, not both")
    if url is not None:
        url = normalize_url(url)
        text = _download(url, fetcher)
    else:
        parse(content)
        text = content.decode("utf-8", errors="replace")
    stamp = to_utc_str(now)
    with conn:
        cal_id = conn.execute(
            "INSERT INTO ics_calendars (name, member_id, url, content, created_at,"
            " last_attempt_at, last_success_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (name, member_id, url, text, stamp, stamp, stamp),
        ).lastrowid
    materialize(conn, cal_id, now, tz)
    return cal_id


def update(conn: sqlite3.Connection, cal_id: int, name: str, member_id: int | None) -> None:
    name = " ".join(name.split())[:80]
    with conn:
        if name:
            conn.execute("UPDATE ics_calendars SET name = ? WHERE id = ?", (name, cal_id))
        conn.execute("UPDATE ics_calendars SET member_id = ? WHERE id = ?", (member_id, cal_id))
        conn.execute("UPDATE events SET member_id = ? WHERE calendar_id = ?",
                     (member_id, calendar_key(cal_id)))


def remove(conn: sqlite3.Connection, cal_id: int) -> None:
    with conn:
        conn.execute("DELETE FROM events WHERE calendar_id = ?", (calendar_key(cal_id),))
        conn.execute("DELETE FROM ics_calendars WHERE id = ?", (cal_id,))


def refresh(
    conn: sqlite3.Connection, cal_id: int, tz: tzinfo,
    fetcher: Fetcher | None = None, now: datetime | None = None,
) -> bool:
    """Re-download a linked calendar (uploads just re-expand). False if the download failed;
    the previous events stay either way."""
    now = now or datetime.now(UTC)
    row = conn.execute("SELECT url FROM ics_calendars WHERE id = ?", (cal_id,)).fetchone()
    if row is None:
        return False
    ok = True
    if row["url"]:
        stamp = to_utc_str(now)
        try:
            text = _download(row["url"], fetcher)
        except IcsError as e:
            ok = False
            log.warning("ics calendar %d refresh failed: %s", cal_id, e)
            with conn:
                conn.execute("UPDATE ics_calendars SET last_attempt_at = ?, last_error = ?"
                             " WHERE id = ?", (stamp, str(e), cal_id))
        else:
            with conn:
                conn.execute("UPDATE ics_calendars SET content = ?, last_attempt_at = ?,"
                             " last_success_at = ?, last_error = NULL WHERE id = ?",
                             (text, stamp, stamp, cal_id))
    try:
        materialize(conn, cal_id, now, tz)
    except IcsError as e:  # stored copy unreadable: shouldn't happen, but don't crash the loop
        log.warning("ics calendar %d could not be expanded: %s", cal_id, e)
        return False
    return ok


def refresh_all(conn: sqlite3.Connection, tz: tzinfo, fetcher: Fetcher | None = None,
                now: datetime | None = None) -> bool:
    with _lock:
        ids = [r[0] for r in conn.execute("SELECT id FROM ics_calendars")]
        results = [refresh(conn, cal_id, tz, fetcher, now) for cal_id in ids]
    return all(results)
