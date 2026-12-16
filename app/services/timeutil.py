"""Time helpers. Rule of thumb: store UTC, compute days in the display time zone."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, tzinfo


def week_start(d: date) -> date:
    """The Sunday on or before d."""
    return d - timedelta(days=(d.weekday() + 1) % 7)


def month_start(d: date) -> date:
    return d.replace(day=1)


def add_months(d: date, n: int) -> date:
    """The first of the month n months after d's month."""
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    return date(y, m + 1, 1)


def local_today(tz: tzinfo, now: datetime | None = None) -> date:
    return (now or datetime.now(UTC)).astimezone(tz).date()


def to_utc_str(dt: datetime) -> str:
    if dt.tzinfo is None:
        raise ValueError("naive datetime; attach a time zone before storing")
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc_str(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def local_midnight_utc(d: date, tz: tzinfo) -> datetime:
    """UTC instant of local midnight starting day d (DST-safe via zoneinfo)."""
    return datetime(d.year, d.month, d.day, tzinfo=tz).astimezone(UTC)


def format_time(dt: datetime, tz: tzinfo) -> str:
    """'7 PM' / '5:30 PM' in local time."""
    local = dt.astimezone(tz)
    hour = local.strftime("%I").lstrip("0")
    minutes = "" if local.minute == 0 else f":{local.minute:02d}"
    return f"{hour}{minutes} {local.strftime('%p')}"
