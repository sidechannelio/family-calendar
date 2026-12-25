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

Each feed (Settings → Homework feeds) belongs to one student. Failures never touch existing
rows: the last good data stays and the feed row records the error so the screen can say how
old the data is.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import urllib.parse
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
_COURSE_ID = re.compile(r"(?:^|,)course_(\d+)(?:,|$)")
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


def item_link(url: str | None) -> str | None:
    """The assignment's own Canvas page, from the feed's calendar link.

    The feed links each item to the Canvas calendar
    ('/calendar?include_contexts=course_<course>&...#assignment_<id>'); both ids are in
    there, so no API call is needed. Without an assignment id, fall back to the course's
    grades; with neither, keep the feed's link. Anything but a web link gives no link.
    """
    parts = urllib.parse.urlsplit(url or "")
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    contexts = urllib.parse.parse_qs(parts.query).get("include_contexts", [""])[0]
    course = _COURSE_ID.search(contexts)
    if not course:
        return url
    base = f"{parts.scheme}://{parts.netloc}/courses/{course[1]}"
    assignment = _ASSIGNMENT_ID.fullmatch(parts.fragment)
    return f"{base}/assignments/{assignment[1]}" if assignment else f"{base}/grades"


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


def apply_feed(conn: sqlite3.Connection, feed_id: int, items: list[FeedItem],
               now: datetime) -> None:
    """Upsert a feed's items for its student and mark ones it no longer lists as gone.
    Never touches homework statuses."""
    member_id = conn.execute("SELECT member_id FROM homework_feeds WHERE id = ?",
                             (feed_id,)).fetchone()[0]
    now_s = to_utc_str(now)
    with conn:
        for it in items:
            conn.execute(
                "INSERT INTO homework (member_id, feed_id, item_key, source, uid, title, course,"
                " url, description, due_date, due_at, in_feed, first_seen_at, last_seen_at)"
                " VALUES (?, ?, ?, 'canvas', ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)"
                " ON CONFLICT (member_id, item_key) DO UPDATE SET feed_id = excluded.feed_id,"
                " uid = excluded.uid, title = excluded.title, course = excluded.course,"
                " url = excluded.url, description = excluded.description,"
                " due_date = excluded.due_date, due_at = excluded.due_at, in_feed = 1,"
                " last_seen_at = excluded.last_seen_at",
                (member_id, feed_id, it.item_key, it.uid, it.title, it.course, it.url,
                 it.description, it.due_date.isoformat(), it.due_at and to_utc_str(it.due_at),
                 now_s, now_s),
            )
        conn.execute(
            "UPDATE homework SET in_feed = 0 WHERE feed_id = ?"
            " AND item_key NOT IN (SELECT value FROM json_each(?))",
            (feed_id, json.dumps([it.item_key for it in items])),
        )
        conn.execute(
            "UPDATE homework_feeds SET last_attempt_at = ?, last_success_at = ?,"
            " last_error = NULL, item_count = ? WHERE id = ?",
            (now_s, now_s, len(items), feed_id),
        )


def record_failure(conn: sqlite3.Connection, feed_id: int, error: str, now: datetime) -> None:
    with conn:
        conn.execute("UPDATE homework_feeds SET last_attempt_at = ?, last_error = ? WHERE id = ?",
                     (to_utc_str(now), error, feed_id))


def fetch(url: str, timeout: float = 30) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "family-calendar"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(10 * 1024 * 1024)


def _redact(e: Exception, url: str) -> str:
    # The URL carries a private token; make sure it never reaches logs, the DB or the page.
    return f"{type(e).__name__}: {e}".replace(url, "<feed url>")[:300]


def sync_feed(conn: sqlite3.Connection, feed_id: int, tz: tzinfo, now: datetime | None = None,
              fetcher: Callable[[str], bytes] | None = None) -> bool:
    """Fetch and apply one feed. Returns True on success; failures are recorded, not raised."""
    with _lock:
        now = now or datetime.now(UTC)
        row = conn.execute("SELECT url FROM homework_feeds WHERE id = ?", (feed_id,)).fetchone()
        if row is None:
            return False
        url = row[0]
        try:
            items = parse_feed((fetcher or fetch)(url), tz)
        except Exception as e:  # network, HTTP, or parse error: keep the last good data
            message = _redact(e, url)
            log.warning("canvas feed %d sync failed: %s", feed_id, message)
            record_failure(conn, feed_id, message, now)
            return False
        apply_feed(conn, feed_id, items, now)
        log.info("canvas feed %d sync ok: %d items", feed_id, len(items))
        return True


def sync_all(conn: sqlite3.Connection, tz: tzinfo, member_id: int | None = None,
             now: datetime | None = None,
             fetcher: Callable[[str], bytes] | None = None) -> bool:
    """Sync every feed (or one student's). True if all of them worked."""
    query = "SELECT id FROM homework_feeds"
    args: tuple = ()
    if member_id is not None:
        query += " WHERE member_id = ?"
        args = (member_id,)
    ids = [r[0] for r in conn.execute(query + " ORDER BY id", args)]
    return all([sync_feed(conn, i, tz, now, fetcher) for i in ids])


def add_feed(conn: sqlite3.Connection, member_id: int, name: str, url: str, tz: tzinfo,
             now: datetime | None = None,
             fetcher: Callable[[str], bytes] | None = None, needs_review: bool = True) -> int:
    """Check the link works and is a Canvas-style feed, then save it and load its items.
    Raises FeedError with a message for the Settings page."""
    from app.sync.ics import IcsError, normalize_url

    now = now or datetime.now(UTC)
    name = " ".join(name.split())[:80] or "Canvas"
    try:
        url = normalize_url(url)
    except IcsError as e:
        raise FeedError(str(e)) from None
    try:
        items = parse_feed((fetcher or fetch)(url), tz)
    except FeedError as e:
        raise FeedError(f"That link didn't return a calendar feed ({e})") from None
    except Exception as e:
        raise FeedError(f"Couldn't download that link ({_redact(e, url)})") from None
    with conn:
        feed_id = conn.execute(
            "INSERT INTO homework_feeds (member_id, name, url, created_at, needs_review,"
            " catch_up_before) VALUES (?, ?, ?, ?, ?, ?)",
            (member_id, name, url, to_utc_str(now), int(needs_review),
             now.astimezone(tz).date().isoformat()),
        ).lastrowid
    apply_feed(conn, feed_id, items, now)
    return feed_id


def remove_feed(conn: sqlite3.Connection, feed_id: int) -> None:
    """Forget a feed and its assignments. Statuses are kept, so re-adding the same feed
    brings them back."""
    with conn:
        conn.execute("DELETE FROM homework WHERE feed_id = ? AND source = 'canvas'", (feed_id,))
        conn.execute("DELETE FROM homework_feeds WHERE id = ?", (feed_id,))


def adopt_env_feed(conn: sqlite3.Connection, url: str, today: date) -> int | None:
    """One-time move of CANVAS_ICS_URL (from .env) into a homework feed for the first
    student, along with homework and check marks saved before feeds had students.
    Returns the new feed id, or None if there's nothing to do yet."""
    if conn.execute("SELECT 1 FROM app_settings WHERE key = 'canvas_env_adopted'").fetchone():
        return None
    student = conn.execute(
        "SELECT id FROM members WHERE is_student = 1 ORDER BY sort_order, name LIMIT 1"
    ).fetchone()
    if student is None:
        log.warning("CANVAS_ICS_URL is set but no family member is marked as a student;"
                    " mark one in Settings to move the feed over")
        return None
    member_id = student[0]
    with conn:
        feed_id = conn.execute(
            "INSERT INTO homework_feeds (member_id, name, url) VALUES (?, 'Canvas', ?)",
            (member_id, url),
        ).lastrowid
        conn.execute("UPDATE homework SET member_id = ?,"
                     " feed_id = CASE source WHEN 'canvas' THEN ? END"
                     " WHERE member_id IS NULL", (member_id, feed_id))
        for table in ("homework_status", "homework_status_log"):
            conn.execute(f"UPDATE {table} SET member_id = ? WHERE member_id IS NULL",
                         (member_id,))
        old = conn.execute("SELECT * FROM sync_status WHERE source = ?", (SOURCE,)).fetchone()
        if old is not None:
            conn.execute(
                "UPDATE homework_feeds SET last_attempt_at = ?, last_success_at = ?,"
                " last_error = ?, item_count = ? WHERE id = ?",
                (old["last_attempt_at"], old["last_success_at"], old["last_error"],
                 old["item_count"], feed_id),
            )
            conn.execute("DELETE FROM sync_status WHERE source = ?", (SOURCE,))
        else:  # never synced before, so its past work hasn't been gone through
            conn.execute("UPDATE homework_feeds SET catch_up_before = ? WHERE id = ?",
                         (today.isoformat(), feed_id))
        conn.execute("INSERT INTO app_settings (key, value) VALUES ('canvas_env_adopted', '1')")
    log.info("moved CANVAS_ICS_URL into a homework feed (Settings)")
    return feed_id
