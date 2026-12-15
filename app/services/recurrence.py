"""Expand Google recurring events (RFC 5545 RRULE/EXDATE/RDATE) into occurrences.

Expansion happens in the event's own wall-clock time zone, so a 9 AM weekly event stays at
9 AM across DST changes, then each occurrence is converted to UTC.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

from dateutil.rrule import rruleset, rrulestr

GoogleTime = dict  # {"date": "YYYY-MM-DD"} or {"dateTime": "...", "timeZone": "..."}


@dataclass(frozen=True)
class Occurrence:
    start: date | datetime  # all-day: date; timed: aware UTC datetime
    end: date | datetime


def parse_time(value: GoogleTime, fallback_tz: str) -> tuple[date | datetime, str | None]:
    """Google start/end -> (date or UTC datetime, the event's IANA zone for timed events)."""
    if "date" in value:
        return date.fromisoformat(value["date"]), None
    tz_name = value.get("timeZone") or fallback_tz
    dt = datetime.fromisoformat(value["dateTime"])
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo(tz_name))
    return dt.astimezone(UTC), tz_name


def instance_key(start: date | datetime) -> str:
    """Google's instance-id suffix for an occurrence's original start."""
    if isinstance(start, datetime):
        return start.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    return start.strftime("%Y%m%d")


def expand(
    recurrence: list[str],
    start: date | datetime,
    end: date | datetime,
    tz_name: str | None,
    window_start: datetime,
    window_end: datetime,
) -> list[Occurrence]:
    """Occurrences overlapping [window_start, window_end) (aware datetimes)."""
    duration = end - start
    if isinstance(start, datetime):
        assert isinstance(end, datetime) and tz_name
        tz = ZoneInfo(tz_name)
        dtstart = start.astimezone(tz).replace(tzinfo=None)
        lo = (window_start - duration).astimezone(tz).replace(tzinfo=None)
        hi = window_end.astimezone(tz).replace(tzinfo=None)
    else:
        tz = None
        dtstart = datetime.combine(start, time())
        lo = datetime.combine(window_start.date() - duration, time())
        hi = datetime.combine(window_end.date(), time())

    rules, exdates, rdates = _normalize(recurrence, tz)
    rset = rruleset()
    for rule in rules:
        rset.rrule(rrulestr(rule, dtstart=dtstart))
    for d in exdates:
        rset.exdate(d)
    for d in rdates:
        rset.rdate(d)
    if not rules:
        rset.rdate(dtstart)

    occurrences = []
    for naive in rset.between(lo, hi, inc=True):
        if tz is None:
            s = naive.date()
            occurrences.append(Occurrence(s, s + duration))
        else:
            s = naive.replace(tzinfo=tz).astimezone(UTC)
            occurrences.append(Occurrence(s, s + duration))
    return occurrences


def _normalize(
    lines: list[str], tz: ZoneInfo | None
) -> tuple[list[str], list[datetime], list[datetime]]:
    """Rewrite all date values as naive wall-clock times in the event's zone, which is
    what dateutil needs to mix them with a naive DTSTART."""
    rules: list[str] = []
    exdates: list[datetime] = []
    rdates: list[datetime] = []
    for line in lines:
        head, _, value = line.partition(":")
        name, *raw_params = head.split(";")
        params = dict(p.split("=", 1) for p in raw_params if "=" in p)
        name = name.upper()
        if name == "RRULE":
            parts = []
            for part in value.split(";"):
                key, _, val = part.partition("=")
                if key.upper() == "UNTIL":
                    val = _local(val, None, tz, until=True).strftime("%Y%m%dT%H%M%S")
                parts.append(f"{key}={val}")
            rules.append(";".join(parts))
        elif name in ("EXDATE", "RDATE"):
            target = exdates if name == "EXDATE" else rdates
            target.extend(_local(v, params.get("TZID"), tz) for v in value.split(",") if v)
    return rules, exdates, rdates


def _local(value: str, tzid: str | None, tz: ZoneInfo | None, until: bool = False) -> datetime:
    value = value.strip()
    if len(value) == 8:  # a DATE
        d = datetime.strptime(value, "%Y%m%d")
        # A date-only UNTIL on a timed event includes that whole day.
        return d.replace(hour=23, minute=59, second=59) if until and tz else d
    utc = value.endswith("Z")
    dt = datetime.strptime(value.rstrip("Z"), "%Y%m%dT%H%M%S")
    if tz is None:  # all-day event: compare by wall date/time, zones don't matter
        return dt
    if utc:
        return dt.replace(tzinfo=UTC).astimezone(tz).replace(tzinfo=None)
    if tzid:
        return dt.replace(tzinfo=ZoneInfo(tzid)).astimezone(tz).replace(tzinfo=None)
    return dt  # floating time
