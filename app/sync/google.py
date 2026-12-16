"""Google Calendar sync: calendar list, incremental event sync, and expansion into events.

Per selected calendar:
  1. First run: full list (singleEvents=false, from WINDOW_PAST ago) -> google_events.
     Later runs: only changes since the stored syncToken. A 410 means the token expired:
     drop the calendar's raw events and do a full sync again.
  2. Expand: one-off events, recurring masters (RRULEs expanded locally) minus their
     exceptions, plus the exceptions themselves -> rows in `events` for the display window.
Failures leave the previous rows in place and are recorded per calendar.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import Any

from app.config import Settings
from app.google.auth import GoogleError, GoogleSession, NeedsReconnect, calendar_path
from app.google.http import Transport, urllib_transport
from app.services.recurrence import expand, instance_key, parse_time
from app.services.timeutil import to_utc_str

log = logging.getLogger(__name__)

SOURCE = "google"
WINDOW_PAST = timedelta(days=90)
WINDOW_FUTURE = timedelta(days=400)
MAX_TOKEN_FAILURES = 2
# Google Calendar's event colors (colorId -> the color its web/mobile apps show).
EVENT_COLORS = {
    "1": "#7986CB",   # Lavender
    "2": "#33B679",   # Sage
    "3": "#8E24AA",   # Grape
    "4": "#E67C73",   # Flamingo
    "5": "#F6BF26",   # Banana
    "6": "#F4511E",   # Tangerine
    "7": "#039BE5",   # Peacock
    "8": "#616161",   # Graphite
    "9": "#3F51B5",   # Blueberry
    "10": "#0B8043",  # Basil
    "11": "#D50000",  # Tomato
}
_lock = threading.Lock()


# ---------- calendar list ----------

def refresh_calendar_list(session: GoogleSession, conn: sqlite3.Connection) -> None:
    items = _paginate(session, "/users/me/calendarList", {"maxResults": 250})
    with conn:
        for c in items:
            conn.execute(
                "INSERT INTO google_calendars (id, summary, google_color, access_role,"
                " time_zone, is_primary) VALUES (?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (id) DO UPDATE SET summary = excluded.summary,"
                " google_color = excluded.google_color, access_role = excluded.access_role,"
                " time_zone = excluded.time_zone, is_primary = excluded.is_primary",
                (c["id"], c.get("summaryOverride") or c.get("summary") or c["id"],
                 c.get("backgroundColor"), c.get("accessRole"), c.get("timeZone"),
                 int(bool(c.get("primary")))),
            )
            if c.get("primary"):
                conn.execute("UPDATE google_account SET email = ?", (c["id"],))
        listed = json.dumps([c["id"] for c in items])
        gone = "SELECT id FROM google_calendars WHERE id NOT IN (SELECT value FROM json_each(?))"
        conn.execute(f"DELETE FROM events WHERE calendar_id IN ({gone})", (listed,))
        conn.execute(f"DELETE FROM google_calendars WHERE id IN ({gone})", (listed,))


# ---------- events ----------

def sync_calendar(
    session: GoogleSession, conn: sqlite3.Connection, cal: sqlite3.Row, now: datetime,
    fallback_tz: str,
) -> None:
    path = calendar_path(cal["id"], "/events")
    tokens_work = cal["token_failures"] < MAX_TOKEN_FAILURES
    token = cal["sync_token"] if tokens_work else None
    params: dict[str, Any] = {"maxResults": 250, "singleEvents": "false"}
    if token:
        params["syncToken"] = token
    else:
        params["timeMin"] = (now - WINDOW_PAST).strftime("%Y-%m-%dT%H:%M:%SZ")

    try:
        items, next_token = _paginate_events(session, path, params)
    except GoogleError as e:
        if e.status == 410 and token:  # sync token rejected: start over with a full sync
            failures = cal["token_failures"] + 1
            if failures >= MAX_TOKEN_FAILURES:
                log.info("calendar %r keeps rejecting sync tokens; using full syncs for it",
                         cal["summary"])
            else:
                log.info("sync token expired for calendar %r; doing a full sync", cal["summary"])
            with conn:
                conn.execute("UPDATE google_calendars SET sync_token = NULL,"
                             " token_failures = ? WHERE id = ?", (failures, cal["id"]))
            fresh = conn.execute("SELECT * FROM google_calendars WHERE id = ?",
                                 (cal["id"],)).fetchone()
            return sync_calendar(session, conn, fresh, now, fallback_tz)
        raise

    account = conn.execute("SELECT email FROM google_account").fetchone()
    email = account["email"] if account else None
    with conn:
        if not token:
            conn.execute("DELETE FROM google_events WHERE calendar_id = ?", (cal["id"],))
        for item in items:
            _apply_item(conn, cal["id"], item, email)
        conn.execute(
            "UPDATE google_calendars SET sync_token = ?, last_synced_at = ?, last_error = NULL,"
            " token_failures = CASE WHEN ? THEN 0 ELSE token_failures END WHERE id = ?",
            (next_token if tokens_work else None, to_utc_str(now), bool(token), cal["id"]),
        )
    materialize(conn, cal["id"], now, cal["time_zone"] or fallback_tz)


def _apply_item(conn: sqlite3.Connection, calendar_id: str, item: dict[str, Any],
                account_email: str | None = None) -> None:
    status = item.get("status", "confirmed")
    if status == "cancelled" and not item.get("recurringEventId"):
        # A deleted one-off event or a whole deleted series (with its exceptions).
        conn.execute("DELETE FROM google_events WHERE calendar_id = ? AND"
                     " (event_id = ? OR recurring_event_id = ?)",
                     (calendar_id, item["id"], item["id"]))
        return
    original = item.get("originalStartTime")
    # Cancelled occurrences often carry only originalStartTime; keep them as exclusions.
    start = item.get("start") or original
    end = item.get("end") or start
    conn.execute(
        "INSERT OR REPLACE INTO google_events (calendar_id, event_id, status, summary,"
        " location, start_json, end_json, recurrence_json, recurring_event_id,"
        " original_start_json, etag, updated, color_id, declined)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (calendar_id, item["id"], status, item.get("summary"), item.get("location"),
         json.dumps(start), json.dumps(end),
         json.dumps(item["recurrence"]) if item.get("recurrence") else None,
         item.get("recurringEventId"), json.dumps(original) if original else None,
         item.get("etag"), item.get("updated"), item.get("colorId"),
         int(declined(item, account_email))),
    )


def declined(item: dict[str, Any], account_email: str | None) -> bool:
    """Whether the signed-in account, or the owner of the calendar this copy is on
    (Google's `self` attendee), said no to this invitation."""
    email = (account_email or "").lower()
    return any(
        a.get("responseStatus") == "declined"
        and (a.get("self") or (email and (a.get("email") or "").lower() == email))
        for a in item.get("attendees") or ()
    )


def materialize(conn: sqlite3.Connection, calendar_id: str, now: datetime, tz: str) -> int:
    """Rebuild this calendar's display rows in `events` from its raw Google events."""
    cal = conn.execute("SELECT member_id, google_color FROM google_calendars WHERE id = ?",
                       (calendar_id,)).fetchone()
    member_id = cal["member_id"] if cal else None
    # Color precedence: the event's own Google color, then the person's color (left NULL
    # here and resolved at display time), then the Google calendar's color.
    default_color = None if member_id else (cal["google_color"] if cal else None)
    rows = conn.execute("SELECT * FROM google_events WHERE calendar_id = ?",
                        (calendar_id,)).fetchall()
    window_start, window_end = now - WINDOW_PAST, now + WINDOW_FUTURE

    # Original start of every exception, per series: those occurrences are replaced.
    overridden: dict[str, set[str]] = defaultdict(set)
    for r in rows:
        if r["recurring_event_id"] and r["original_start_json"]:
            orig, _ = parse_time(json.loads(r["original_start_json"]), tz)
            overridden[r["recurring_event_id"]].add(instance_key(orig))

    out = []
    for r in rows:
        # A declined occurrence still replaces its series occurrence (above), so it's hidden.
        if r["status"] == "cancelled" or r["declined"]:
            continue
        start, start_tz = parse_time(json.loads(r["start_json"]), tz)
        end, _ = parse_time(json.loads(r["end_json"]), tz)
        if r["recurrence_json"]:
            try:
                occurrences = expand(json.loads(r["recurrence_json"]), start, end,
                                     start_tz, window_start, window_end)
            except (ValueError, KeyError) as e:
                log.warning("skipping a recurring event with an unreadable rule: %s", e)
                continue
            for occ in occurrences:
                key = instance_key(occ.start)
                if key not in overridden[r["event_id"]]:
                    instance_id = f"{r['event_id']}_{key}"
                    out.append(_event_row(r, instance_id, occ.start, occ.end, default_color,
                                          series_id=r["event_id"]))
        else:
            out.append(_event_row(r, r["event_id"], start, end, default_color,
                                  series_id=r["recurring_event_id"]))

    with conn:
        conn.execute("DELETE FROM events WHERE source = ? AND calendar_id = ?",
                     (SOURCE, calendar_id))
        conn.executemany(
            "INSERT INTO events (source, external_id, calendar_id, member_id, title, location,"
            " all_day, start_at, end_at, color, google_event_id, series_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(SOURCE, f"{calendar_id}|{ext_id}", calendar_id, member_id, *rest, ext_id, series)
             for ext_id, series, *rest in out],
        )
    return len(out)


def _event_row(r: sqlite3.Row, event_id: str, start: date | datetime, end: date | datetime,
               default_color: str | None, series_id: str | None):
    """(google event id, series id, title, location, all_day, start, end, color)"""
    all_day = not isinstance(start, datetime)
    fmt = (lambda d: d.isoformat()) if all_day else to_utc_str
    if end <= start:  # zero-length or bad data: show as a point in time / single day
        end = start + (timedelta(days=1) if all_day else timedelta(0))
    color = EVENT_COLORS.get(r["color_id"] or "", default_color)
    return (event_id, series_id, r["summary"] or "Busy", r["location"], int(all_day),
            fmt(start), fmt(end), color)


# ---------- orchestration ----------

def sync_all(
    conn: sqlite3.Connection, settings: Settings, transport: Transport = urllib_transport,
    now: datetime | None = None,
) -> bool:
    """Sync every selected calendar. Returns False if anything failed (already recorded)."""
    if conn.execute("SELECT 1 FROM google_account").fetchone() is None:
        return True
    with _lock:
        now = now or datetime.now(UTC)
        session = GoogleSession(conn, settings, transport, now)
        try:
            refresh_calendar_list(session, conn)
        except NeedsReconnect:
            return False
        except (GoogleError, OSError, ValueError) as e:
            log.warning("google calendar list failed: %s", e)
            return False

        ok = True
        cals = conn.execute("SELECT * FROM google_calendars WHERE selected = 1").fetchall()
        for cal in cals:
            try:
                sync_calendar(session, conn, cal, now, settings.app_timezone)
            except NeedsReconnect:
                return False
            except (GoogleError, OSError, ValueError, KeyError) as e:
                ok = False
                log.warning("google sync failed for one calendar: %s", e)
                with conn:
                    conn.execute("UPDATE google_calendars SET last_error = ? WHERE id = ?",
                                 (str(e)[:300], cal["id"]))
        if ok:
            log.info("google sync ok: %d calendars", len(cals))
        return ok


def set_selection(conn: sqlite3.Connection, choices: dict[str, tuple[bool, int | None]]) -> None:
    """Apply settings-page choices: calendar id -> (shown, member id or None for family)."""
    with conn:
        for cal_id, (selected, member_id) in choices.items():
            before = conn.execute("SELECT selected FROM google_calendars WHERE id = ?",
                                  (cal_id,)).fetchone()
            if before is None:
                continue
            conn.execute("UPDATE google_calendars SET selected = ?, member_id = ? WHERE id = ?",
                         (int(selected), member_id, cal_id))
            conn.execute("UPDATE events SET member_id = ? WHERE calendar_id = ?",
                         (member_id, cal_id))
            if not selected:
                # Forget its events entirely; re-selecting does a fresh full sync.
                conn.execute("DELETE FROM events WHERE calendar_id = ?", (cal_id,))
                conn.execute("DELETE FROM google_events WHERE calendar_id = ?", (cal_id,))
                conn.execute("UPDATE google_calendars SET sync_token = NULL, last_error = NULL,"
                             " last_synced_at = NULL, token_failures = 0 WHERE id = ?",
                             (cal_id,))


def _paginate(session: GoogleSession, path: str, params: dict[str, Any]) -> list[dict]:
    items, page = [], None
    while True:
        body = session.get(path, {**params, **({"pageToken": page} if page else {})})
        items.extend(body.get("items", []))
        page = body.get("nextPageToken")
        if not page:
            return items


def _paginate_events(
    session: GoogleSession, path: str, params: dict[str, Any]
) -> tuple[list[dict], str | None]:
    items, page = [], None
    while True:
        body = session.get(path, {**params, **({"pageToken": page} if page else {})})
        items.extend(body.get("items", []))
        page = body.get("nextPageToken")
        if not page:
            # Absent if Google won't issue one for this query; then every run is a full sync.
            return items, body.get("nextSyncToken")
