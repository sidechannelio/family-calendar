"""Load events and lay them out into local-time day columns."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo

from app.models import Event, Member
from app.services.timeutil import format_time, parse_utc_str


@dataclass
class DayItem:
    event: Event
    label: str  # "5:30 PM", "from 7 PM", "until 10 AM", or "" for plain all-day


@dataclass
class Day:
    date: date
    is_today: bool
    all_day: list[DayItem] = field(default_factory=list)
    timed: list[DayItem] = field(default_factory=list)


def load_members(conn: sqlite3.Connection) -> list[Member]:
    rows = conn.execute("SELECT id, name, color FROM members ORDER BY sort_order, name")
    return [Member(r["id"], r["name"], r["color"]) for r in rows]


def load_events(conn: sqlite3.Connection, first: date, last: date, tz: tzinfo) -> list[Event]:
    """Events touching local days first..last (inclusive)."""
    members = {m.id: m for m in load_members(conn)}
    # Stored values mix 'YYYY-MM-DD' and UTC timestamps, which still sort correctly as
    # strings; pad a day each side for UTC offsets, then filter exactly in Python.
    lo = (first - timedelta(days=1)).isoformat()
    hi = (last + timedelta(days=2)).isoformat()
    rows = conn.execute(
        "SELECT * FROM events WHERE start_at < ? AND end_at > ?", (hi, lo)
    ).fetchall()
    events = []
    for r in rows:
        all_day = bool(r["all_day"])
        if all_day:
            start, end = date.fromisoformat(r["start_at"]), date.fromisoformat(r["end_at"])
        else:
            start, end = parse_utc_str(r["start_at"]), parse_utc_str(r["end_at"])
        event = Event(
            id=r["id"],
            title=r["title"],
            member=members.get(r["member_id"]),
            all_day=all_day,
            start=start,
            end=end,
            location=r["location"],
            color_override=r["color"],
            source=r["source"],
            calendar_id=r["calendar_id"],
            google_event_id=r["google_event_id"],
            series_id=r["series_id"],
        )
        first_day, last_day = local_day_span(event, tz)
        if first_day <= last and last_day >= first:
            events.append(event)
    return events


def local_day_span(event: Event, tz: tzinfo) -> tuple[date, date]:
    """First and last local day (inclusive) an event occupies."""
    if event.all_day:
        assert isinstance(event.start, date) and isinstance(event.end, date)
        return event.start, max(event.start, event.end - timedelta(days=1))
    assert isinstance(event.start, datetime) and isinstance(event.end, datetime)
    start_day = event.start.astimezone(tz).date()
    if event.end <= event.start:
        return start_day, start_day
    # An event ending exactly at midnight doesn't spill into the next day.
    end_day = (event.end - timedelta(microseconds=1)).astimezone(tz).date()
    return start_day, end_day


def build_days(
    events: list[Event], first: date, num_days: int, today: date, tz: tzinfo
) -> list[Day]:
    days = [Day(first + timedelta(days=i), first + timedelta(days=i) == today)
            for i in range(num_days)]
    by_date = {d.date: d for d in days}

    for event in events:
        start_day, end_day = local_day_span(event, tz)
        multi_day = end_day > start_day
        d = max(start_day, first)
        while d <= end_day and d in by_date:
            day = by_date[d]
            if event.all_day:
                day.all_day.append(DayItem(event, ""))
            elif not multi_day:
                day.timed.append(DayItem(event, format_time(event.start, tz)))
            else:
                # Timed events spanning days sit in the all-day row with a hint.
                if d == start_day:
                    label = f"from {format_time(event.start, tz)}"
                elif d == end_day:
                    label = f"until {format_time(event.end, tz)}"
                else:
                    label = ""
                day.all_day.append(DayItem(event, label))
            d += timedelta(days=1)

    for day in days:
        day.all_day.sort(key=lambda i: (_sort_instant(i.event), i.event.title))
        day.timed.sort(key=lambda i: (_sort_instant(i.event), i.event.title))
    return days


def _sort_instant(event: Event) -> str:
    # Dates and UTC ISO strings sort together sensibly enough for in-day ordering.
    return event.start.isoformat()
