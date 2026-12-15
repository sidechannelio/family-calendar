"""Canvas iCal feed: fetch, parse into homework items, and apply to the database.

What the real feed looks like (inspected Dec 2026):
  - Every VEVENT is an assignment. UIDs are 'event-assignment-<id>' or, when a teacher set
    a per-section/per-student due date, 'event-assignment-override-<override id>'. The
    item URL always ends in '#assignment_<id>', so that is the stable identity.
    Course calendar events would use 'event-calendar-event-<id>'; those aren't homework
    and are skipped.
  - Due "end of day" items are DTSTART;VALUE=DATE (sometimes with VALUE=DATE repeated).
    Items with a specific due time have DTSTART == DTEND in UTC.
  - SUMMARY is 'Title [Course name - Teacher - period - section]'.
  - The feed only covers roughly the last month onward; older items drop out.

Failures never touch existing rows: the last good data stays and sync_status records the
error so the screen can say how old the data is.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, tzinfo

import icalendar

from app.services.timeutil import to_utc_str

log = logging.getLogger(__name__)

SOURCE = "canvas"
_SUMMARY = re.compile(r"^(?P<title>.*?)\s*\[(?P<course>[^\[\]]+)\]\s*$", re.S)
_ASSIGNMENT_ID = re.compile(r"assignment_(\d+)")
_lock = threading.Lock()


class FeedError(Exception):
    pass


@dataclass(frozen=True)
class FeedItem:
    item_key: str
    uid: str
    title: str
    course: str | None
    url: str | None
    description: str | None
    due_date: date
    due_at: datetime | None  # UTC; None means due by end of day


def split_summary(summary: str) -> tuple[str, str | None]:
    summary = " ".join(summary.split())
    m = _SUMMARY.match(summary)
    if not m or not m["title"]:
        return summary, None
    return m["title"], m["course"].strip()


def short_course(course: str | None) -> str | None:
    """'Band 1 - Hoey - p03 - s003' -> 'Band 1' (drop teacher, period and section)."""
    if not course:
        return None
    return course.split(" - ")[0].strip()


def parse_feed(data: bytes, tz: tzinfo) -> list[FeedItem]:
    if not data.lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"BEGIN:VCALENDAR"):
        # e.g. an HTML login or error page served with 200
        raise FeedError("response is not an iCalendar feed")
    try:
        cal = icalendar.Calendar.from_ical(data)
    except ValueError as e:
        raise FeedError(f"could not parse feed: {e}") from e

    by_key: dict[str, FeedItem] = {}
    for ev in cal.walk("VEVENT"):
        uid = str(ev.get("UID", "")).strip()
        if not uid.startswith("event-assignment") or "DTSTART" not in ev:
            continue
        start = ev.decoded("DTSTART")
        if isinstance(start, datetime):
            if start.tzinfo is None:  # floating time: read as local
                start = start.replace(tzinfo=tz)
            due_at = start.astimezone(UTC)
            due_date = due_at.astimezone(tz).date()
        else:
            due_at, due_date = None, start

        url = str(ev.get("URL", "")).strip() or None
        m = _ASSIGNMENT_ID.search(url or "")
        key = f"canvas:assignment-{m[1]}" if m else f"canvas:uid:{uid}"
        title, course = split_summary(str(ev.get("SUMMARY", "")))
        item = FeedItem(
            item_key=key,
            uid=uid,
            title=title or "(untitled)",
            course=course,
            url=url,
            description=str(ev.get("DESCRIPTION", "")).strip() or None,
            due_date=due_date,
            due_at=due_at,
        )
        # If an assignment and its override both appear, the override is the one that
        # applies to this student.
        if key not in by_key or "override" in uid:
            by_key[key] = item
    return list(by_key.values())


def apply_feed(conn: sqlite3.Connection, items: list[FeedItem], now: datetime) -> None:
    """Upsert feed items and mark missing ones as gone. Never touches homework_done."""
    now_s = to_utc_str(now)
    with conn:
        for it in items:
            conn.execute(
                "INSERT INTO homework (item_key, source, uid, title, course, url, description,"
                " due_date, due_at, in_feed, first_seen_at, last_seen_at)"
                " VALUES (?, 'canvas', ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)"
                " ON CONFLICT (item_key) DO UPDATE SET uid = excluded.uid,"
                " title = excluded.title, course = excluded.course, url = excluded.url,"
                " description = excluded.description, due_date = excluded.due_date,"
                " due_at = excluded.due_at, in_feed = 1, last_seen_at = excluded.last_seen_at",
                (it.item_key, it.uid, it.title, it.course, it.url, it.description,
                 it.due_date.isoformat(), it.due_at and to_utc_str(it.due_at), now_s, now_s),
            )
        conn.execute(
            "UPDATE homework SET in_feed = 0 WHERE source = 'canvas'"
            " AND item_key NOT IN (SELECT value FROM json_each(?))",
            (json.dumps([it.item_key for it in items]),),
        )
        conn.execute(
            "INSERT INTO sync_status (source, last_attempt_at, last_success_at, last_error,"
            " item_count) VALUES (?, ?, ?, NULL, ?)"
            " ON CONFLICT (source) DO UPDATE SET last_attempt_at = excluded.last_attempt_at,"
            " last_success_at = excluded.last_success_at, last_error = NULL,"
            " item_count = excluded.item_count",
            (SOURCE, now_s, now_s, len(items)),
        )


def record_failure(conn: sqlite3.Connection, error: str, now: datetime) -> None:
    with conn:
        conn.execute(
            "INSERT INTO sync_status (source, last_attempt_at, last_error) VALUES (?, ?, ?)"
            " ON CONFLICT (source) DO UPDATE SET last_attempt_at = excluded.last_attempt_at,"
            " last_error = excluded.last_error",
            (SOURCE, to_utc_str(now), error),
        )


def fetch(url: str, timeout: float = 30) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "family-calendar"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(10 * 1024 * 1024)


def sync_once(conn: sqlite3.Connection, url: str, tz: tzinfo, now: datetime | None = None,
              fetcher: Callable[[str], bytes] | None = None) -> bool:
    """Fetch and apply the feed. Returns True on success; failures are recorded, not raised."""
    with _lock:
        now = now or datetime.now(UTC)
        try:
            items = parse_feed((fetcher or fetch)(url), tz)
        except Exception as e:  # network, HTTP, or parse error: keep the last good data
            # The URL carries a private token; make sure it never reaches logs or the DB.
            message = f"{type(e).__name__}: {e}".replace(url, "<feed url>")[:300]
            log.warning("canvas sync failed: %s", message)
            record_failure(conn, message, now)
            return False
        apply_feed(conn, items, now)
        log.info("canvas sync ok: %d items", len(items))
        return True
