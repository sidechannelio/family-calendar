from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest

from app.services.timeutil import (
    format_time,
    local_midnight_utc,
    local_today,
    parse_utc_str,
    to_utc_str,
    week_start,
)

NY = ZoneInfo("America/New_York")


@pytest.mark.parametrize(
    ("day", "sunday"),
    [
        (date(2026, 12, 13), date(2026, 12, 13)),  # Sunday stays put
        (date(2026, 12, 14), date(2026, 12, 13)),  # Monday
        (date(2026, 12, 19), date(2026, 12, 13)),  # Saturday
        (date(2027, 1, 1), date(2026, 12, 27)),  # across the year boundary
    ],
)
def test_week_starts_on_sunday(day, sunday):
    assert week_start(day) == sunday


def test_local_midnight_across_dst():
    # Spring forward (Mar 8 2026): midnight is still EST, UTC-5.
    assert local_midnight_utc(date(2026, 3, 8), NY) == datetime(2026, 3, 8, 5, tzinfo=UTC)
    assert local_midnight_utc(date(2026, 3, 9), NY) == datetime(2026, 3, 9, 4, tzinfo=UTC)
    # Fall back (Nov 1 2026): midnight is still EDT, UTC-4.
    assert local_midnight_utc(date(2026, 11, 1), NY) == datetime(2026, 11, 1, 4, tzinfo=UTC)
    assert local_midnight_utc(date(2026, 11, 2), NY) == datetime(2026, 11, 2, 5, tzinfo=UTC)


def test_local_today_uses_display_zone_not_utc():
    # 02:30 UTC Dec 15 is still the evening of Dec 14 in New York.
    assert local_today(NY, datetime(2026, 12, 15, 2, 30, tzinfo=UTC)) == date(2026, 12, 14)


def test_utc_round_trip():
    dt = datetime(2026, 7, 4, 21, 15, tzinfo=NY)
    s = to_utc_str(dt)
    assert s == "2026-07-05T01:15:00Z"
    assert parse_utc_str(s) == dt


def test_naive_datetimes_are_rejected():
    with pytest.raises(ValueError):
        to_utc_str(datetime(2026, 7, 4, 12))


@pytest.mark.parametrize(
    ("utc", "label"),
    [
        (datetime(2026, 12, 14, 23, 30, tzinfo=UTC), "6:30 PM"),
        (datetime(2026, 7, 14, 23, 0, tzinfo=UTC), "7 PM"),  # EDT
        (datetime(2026, 12, 14, 5, 0, tzinfo=UTC), "12 AM"),
        (datetime(2026, 12, 14, 17, 0, tzinfo=UTC), "12 PM"),
    ],
)
def test_format_time(utc, label):
    assert format_time(utc, NY) == label
