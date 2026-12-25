"""Create, edit and delete Google Calendar events from the screen.

Recurring events: edits and deletes apply to the single occurrence (its instance id) unless
the caller explicitly passes scope="series", which targets the recurring master, or
scope="following", which splits the series at the occurrence (see _split_series).
After every write the affected calendar is re-synced, so the screen shows Google's result.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from app.config import Settings
from app.google.auth import GoogleError, GoogleSession, NeedsReconnect, calendar_path
from app.google.http import Transport
from app.google.split import Split, shifted, split
from app.services.recurrence import instance_key, parse_time
from app.services.timeutil import parse_utc_str
from app.sync import google as sync

Scope = Literal["one", "following", "series"]
WRITABLE_ROLES = ("owner", "writer")
# What a new series takes over from the one it continues, besides its times and rule.
_COPIED = ("summary", "location", "colorId", "description", "attendees", "reminders",
           "visibility", "transparency", "guestsCanInviteOthers", "guestsCanModify",
           "guestsCanSeeOtherGuests", "anyoneCanAddSelf", "extendedProperties", "source",
           "attachments", "conferenceData")
_ON_FORM = ("summary", "location", "colorId")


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
    if scope == "following" and event["series_id"]:
        _change_following(conn, settings, session, cal, event, inp)
        return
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
    if scope == "following" and event["series_id"]:
        _delete_following(conn, settings, session, cal, event)
        return
    target = event["series_id"] if scope == "series" and event["series_id"] \
        else event["google_event_id"]
    _call(session, "DELETE", calendar_path(cal["id"], f"/events/{target}"))
    _resync(conn, session, cal["id"], settings)


# ---------- this and following events ----------

@dataclass(frozen=True)
class _Exception:
    """An occurrence that was changed or deleted on its own."""
    event_id: str
    original: date | datetime
    cancelled: bool


@dataclass(frozen=True)
class _Series:
    path: str                       # the calendar's events
    master: dict[str, Any]          # as Google has it right now
    start: date | datetime
    tz_name: str | None             # None: all-day
    at: date | datetime             # original start of the occurrence to split at
    later: list[_Exception]         # exceptions from there on


def _load_series(conn: sqlite3.Connection, settings: Settings, session: GoogleSession,
                 cal: sqlite3.Row, event: sqlite3.Row) -> _Series:
    """Everything about the series, fresh from Google: a split based on stale data could
    lose a change made on a phone a minute ago."""
    try:
        with sync._lock:
            row = conn.execute("SELECT * FROM google_calendars WHERE id = ?",
                               (cal["id"],)).fetchone()
            sync.sync_calendar(session, conn, row, session.now, settings.app_timezone)
    except NeedsReconnect as e:
        raise WriteError("Google sign-in needs attention in Settings") from e
    except (GoogleError, OSError) as e:
        raise WriteError("Couldn't get the latest from Google, so nothing was changed") from e
    path = calendar_path(cal["id"], "/events")
    master = _call(session, "GET", f"{path}/{event['series_id']}")
    if master.get("status") == "cancelled" or not master.get("recurrence"):
        raise WriteError("That series has changed at Google; close this and try again")
    organizer = master.get("organizer")
    if organizer and not organizer.get("self"):
        raise WriteError("Only the calendar that organizes this series can change part of it")
    if master.get("eventType", "default") != "default":
        raise WriteError("This kind of event can't be split; change one event at a time")

    fallback = cal["time_zone"] or settings.app_timezone
    start, tz_name = parse_time(master["start"], fallback)
    exceptions = [
        _Exception(r["event_id"], parse_time(json.loads(r["original_start_json"]), fallback)[0],
                   r["status"] == "cancelled")
        for r in conn.execute(
            "SELECT event_id, original_start_json, status FROM google_events"
            " WHERE calendar_id = ? AND recurring_event_id = ?"
            " AND original_start_json IS NOT NULL", (cal["id"], event["series_id"]))]
    tapped = next((x for x in exceptions if x.event_id == event["google_event_id"]), None)
    if tapped and tapped.cancelled:
        raise WriteError("That event was already deleted")
    if tapped:
        at = tapped.original
    elif event["all_day"]:
        at = date.fromisoformat(event["start_at"])
    else:
        at = parse_utc_str(event["start_at"])
    if isinstance(at, datetime) != isinstance(start, datetime):
        raise WriteError("That series has changed at Google; close this and try again")
    return _Series(path, master, start, tz_name, at,
                   [x for x in exceptions
                    if type(x.original) is type(at) and x.original >= at])


def _split_rule(series: _Series, new_time: time | None) -> Split:
    try:
        return split(series.master["recurrence"], series.start, series.tz_name, series.at,
                     new_time, [x.original for x in series.later if x.cancelled])
    except ValueError as e:  # SplitError, or a rule that can't be read
        raise WriteError(f"This series can't be split here ({e}); change one event at a time"
                         ) from e


def _change_following(conn: sqlite3.Connection, settings: Settings, session: GoogleSession,
                      cal: sqlite3.Row, event: sqlite3.Row, inp: EventInput) -> None:
    """End the series before this occurrence and continue it as a new one with the changes.

    Google drops later one-off changes when a series is cut short, so they're put on the new
    series first. The old series is touched last: until then a failure just removes the new
    one again, and nothing is lost."""
    app_tz = ZoneInfo(settings.app_timezone)
    shown = (date.fromisoformat(event["start_at"]) if event["all_day"]
             else parse_utc_str(event["start_at"]).astimezone(app_tz).date())
    if inp.start_date != shown:
        raise WriteError("To move an event to another day, change one event at a time")
    series = _load_series(conn, settings, session, cal, event)
    timed = isinstance(series.start, datetime)
    if timed == inp.all_day:
        raise WriteError("To switch between all-day and timed, change one event at a time")

    if timed:
        tz = ZoneInfo(series.tz_name)
        begin = datetime.combine(series.at.astimezone(app_tz).date(), inp.start_time,
                                 app_tz).astimezone(tz)
        if begin.date() != series.at.astimezone(tz).date():
            raise WriteError("That time is a different day in the series' own time zone;"
                             " change one event at a time")
        length = (datetime.combine(inp.end_date, inp.end_time)
                  - datetime.combine(inp.start_date, inp.start_time))
        new_time = begin.time()
        start = {"dateTime": begin.isoformat(), "timeZone": series.tz_name}
        end = {"dateTime": (begin + length).isoformat(), "timeZone": series.tz_name}
    else:
        new_time = None
        days = inp.end_date - inp.start_date + timedelta(days=1)
        start = {"date": series.at.isoformat()}
        end = {"date": (series.at + days).isoformat()}
    halves = _split_rule(series, new_time)

    form = _body(inp, settings.app_timezone)
    copied = {k: series.master[k] for k in _COPIED if k in series.master}
    new_id = uuid.uuid4().hex  # ours, so it can be removed even if Google's answer is lost
    body = {**copied, **{k: form[k] for k in _ON_FORM}, "id": new_id,
            "start": start, "end": end, "recurrence": halves.after}
    body = {k: v for k, v in body.items() if v is not None}

    patches = []
    for x in series.later:
        if x.cancelled:
            continue
        own = _call(session, "GET", f"{series.path}/{x.event_id}")
        if own.get("status") == "cancelled":
            raise WriteError("That series has changed at Google; close this and try again")
        change = _own_changes(series, x, own, settings.app_timezone)
        if x.event_id == event["google_event_id"]:
            # The one being edited: the form decides, except that it stays on its own day.
            change = {k: v for k, v in change.items() if k not in (*_ON_FORM, "start", "end")}
            usual = (series.at.astimezone(app_tz).date() if timed else series.at)
            if shown != usual:
                change |= {"start": form["start"], "end": form["end"]}
        if change:
            key = instance_key(shifted(x.original, series.tz_name, new_time))
            patches.append((f"{series.path}/{new_id}_{key}", change))

    # Without these Google ignores video links and attachments.
    params = {"conferenceDataVersion": 1, "supportsAttachments": "true"}
    try:
        _call(session, "POST", series.path, json_body=body, params=params)
        for path, change in patches:
            _call(session, "PATCH", path, json_body=change, params=params)
    except WriteError as e:
        _undo(session, series, new_id, e)
    try:
        _end_series(session, series, halves)
    except WriteError as e:
        ended = _has_ended(session, series, halves)
        if ended is None:
            # Rather two copies than none.
            _resync(conn, session, cal["id"], settings)
            raise WriteError("Lost contact with Google partway. Later events may show twice;"
                             " if so, delete the old ones") from e
        if not ended:
            _undo(session, series, new_id, e)
    _forget_later(conn, session, cal, event, series)
    _resync(conn, session, cal["id"], settings)


def _delete_following(conn: sqlite3.Connection, settings: Settings, session: GoogleSession,
                      cal: sqlite3.Row, event: sqlite3.Row) -> None:
    """End the series before this occurrence. Later ones go, changed or not."""
    series = _load_series(conn, settings, session, cal, event)
    new_time = (series.at.astimezone(ZoneInfo(series.tz_name)).time()
                if isinstance(series.at, datetime) else None)
    _end_series(session, series, _split_rule(series, new_time))
    _forget_later(conn, session, cal, event, series)
    _resync(conn, session, cal["id"], settings)


def _own_changes(series: _Series, x: _Exception, own: dict[str, Any], fallback: str
                 ) -> dict[str, Any]:
    """What makes this occurrence different from its series. Anything it shares with the
    series follows the new series instead."""
    change = {k: own.get(k) for k in _COPIED if own.get(k) != series.master.get(k)}
    start, end = (parse_time(own[k], fallback)[0] for k in ("start", "end"))
    length = parse_time(series.master["end"], fallback)[0] - series.start
    same_kind = isinstance(start, datetime) == isinstance(x.original, datetime)
    if not same_kind or (start, end) != (x.original, x.original + length):
        # A patch merges, so when an all-day event got a time (or the reverse) the kind of
        # start the series has must be cleared.
        clear = {} if same_kind else (
            {"date": None} if isinstance(start, datetime)
            else {"dateTime": None, "timeZone": None})
        change |= {"start": {**clear, **own["start"]}, "end": {**clear, **own["end"]}}
    return change


def _end_series(session: GoogleSession, series: _Series, halves: Split) -> None:
    target = f"{series.path}/{series.master['id']}"
    if halves.before is None:
        _call(session, "DELETE", target)
    else:
        _call(session, "PATCH", target, json_body={"recurrence": halves.before})


def _has_ended(session: GoogleSession, series: _Series, halves: Split) -> bool | None:
    """After an error: did the old series end anyway? None if Google can't be asked."""
    try:
        master = session.get(f"{series.path}/{series.master['id']}")
    except GoogleError as e:
        return True if e.status in (404, 410) else None
    except (NeedsReconnect, OSError):
        return None
    if master.get("status") == "cancelled":
        return True
    return master.get("recurrence") != series.master["recurrence"]


def _undo(session: GoogleSession, series: _Series, new_id: str, cause: WriteError) -> None:
    """Take the new series away again and report why; the old one is untouched."""
    try:
        _call(session, "DELETE", f"{series.path}/{new_id}")
    except WriteError as e:
        raise WriteError(f"{cause}. Later events may show twice; if so, delete the new ones"
                         ) from e
    raise cause


def _forget_later(conn: sqlite3.Connection, session: GoogleSession, cal: sqlite3.Row,
                  event: sqlite3.Row, series: _Series) -> None:
    """Make sure one-off changes past the old series' end don't linger beside the new one."""
    for x in series.later:
        if not x.cancelled:
            try:
                session.request("DELETE", f"{series.path}/{x.event_id}")
            except (GoogleError, NeedsReconnect, OSError):
                pass  # normally Google has dropped it already
    with conn:
        conn.executemany("DELETE FROM google_events WHERE calendar_id = ? AND event_id = ?",
                         [(cal["id"], x.event_id) for x in series.later])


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
        except (GoogleError, NeedsReconnect, OSError) as e:
            # The change went through; the screen catches up on the next sync.
            with conn:
                conn.execute("UPDATE google_calendars SET last_error = ? WHERE id = ?",
                             (str(e)[:300], calendar_id))
