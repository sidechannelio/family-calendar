from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.services.recurrence import expand, instance_key, parse_time

NY = ZoneInfo("America/New_York")
WIN_START = datetime(2026, 1, 1, tzinfo=UTC)
WIN_END = datetime(2027, 1, 1, tzinfo=UTC)


def ny(*args):
    return datetime(*args, tzinfo=NY).astimezone(UTC)


def local(occ):
    return [o.start.astimezone(NY).strftime("%Y-%m-%d %H:%M") for o in occ]


def test_parse_time_forms():
    assert parse_time({"date": "2026-12-14"}, "UTC") == (date(2026, 12, 14), None)
    assert parse_time(
        {"dateTime": "2026-12-14T09:00:00-05:00", "timeZone": "America/New_York"}, "UTC"
    ) == (datetime(2026, 12, 14, 14, tzinfo=UTC), "America/New_York")
    # No timeZone on the event: the calendar's zone is used.
    assert parse_time({"dateTime": "2026-07-01T09:00:00Z"}, "America/Chicago")[1] == (
        "America/Chicago"
    )


def test_weekly_keeps_wall_clock_across_dst():
    # Weekly Saturday 9 AM spanning the Nov 1 2026 fall-back.
    occ = expand(["RRULE:FREQ=WEEKLY;COUNT=3"], ny(2026, 10, 24, 9), ny(2026, 10, 24, 10),
                 "America/New_York", WIN_START, WIN_END)
    assert local(occ) == ["2026-10-24 09:00", "2026-10-31 09:00", "2026-11-07 09:00"]
    # Same wall time means a different UTC hour after the change.
    assert [o.start.hour for o in occ] == [13, 13, 14]
    assert all(o.end - o.start == timedelta(hours=1) for o in occ)


def test_until_in_utc():
    occ = expand(["RRULE:FREQ=DAILY;UNTIL=20261216T135959Z"], ny(2026, 12, 14, 9),
                 ny(2026, 12, 14, 9, 30), "America/New_York", WIN_START, WIN_END)
    # Dec 16 9 AM is 14:00 UTC, after UNTIL, so only two.
    assert local(occ) == ["2026-12-14 09:00", "2026-12-15 09:00"]


def test_date_only_until_on_timed_event_includes_that_day():
    occ = expand(["RRULE:FREQ=DAILY;UNTIL=20261216"], ny(2026, 12, 14, 18),
                 ny(2026, 12, 14, 19), "America/New_York", WIN_START, WIN_END)
    assert len(occ) == 3


def test_exdate_with_tzid_and_utc():
    occ = expand(
        ["RRULE:FREQ=DAILY;COUNT=5",
         "EXDATE;TZID=America/New_York:20261215T090000",
         "EXDATE:20261217T140000Z"],
        ny(2026, 12, 14, 9), ny(2026, 12, 14, 10), "America/New_York", WIN_START, WIN_END,
    )
    assert local(occ) == ["2026-12-14 09:00", "2026-12-16 09:00", "2026-12-18 09:00"]


def test_rdate_adds_extra_occurrence():
    occ = expand(["RRULE:FREQ=WEEKLY;COUNT=2", "RDATE;TZID=America/New_York:20261216T090000"],
                 ny(2026, 12, 14, 9), ny(2026, 12, 14, 10), "America/New_York",
                 WIN_START, WIN_END)
    assert local(occ) == ["2026-12-14 09:00", "2026-12-16 09:00", "2026-12-21 09:00"]


def test_all_day_yearly_birthday():
    occ = expand(["RRULE:FREQ=YEARLY"], date(2020, 3, 5), date(2020, 3, 6), None,
                 WIN_START, WIN_END)
    assert occ == [type(occ[0])(date(2026, 3, 5), date(2026, 3, 6))]


def test_all_day_multi_day_weekly_with_exdate():
    occ = expand(["RRULE:FREQ=WEEKLY;BYDAY=FR;COUNT=3", "EXDATE;VALUE=DATE:20261211"],
                 date(2026, 12, 4), date(2026, 12, 6), None, WIN_START, WIN_END)
    assert [(o.start, o.end) for o in occ] == [
        (date(2026, 12, 4), date(2026, 12, 6)),
        (date(2026, 12, 18), date(2026, 12, 20)),
    ]


def test_infinite_rule_is_limited_to_window():
    occ = expand(["RRULE:FREQ=DAILY"], ny(2020, 1, 1, 7), ny(2020, 1, 1, 8),
                 "America/New_York", datetime(2026, 12, 13, 5, tzinfo=UTC),
                 datetime(2026, 12, 20, 5, tzinfo=UTC))
    assert len(occ) == 7


def test_occurrence_overlapping_window_start_is_included():
    # A 3-day all-day event starting the day before the window still shows.
    occ = expand(["RRULE:FREQ=MONTHLY;COUNT=1"], date(2026, 12, 12), date(2026, 12, 15), None,
                 datetime(2026, 12, 13, tzinfo=UTC), WIN_END)
    assert len(occ) == 1


def test_monthly_on_31st_skips_short_months():
    occ = expand(["RRULE:FREQ=MONTHLY;BYMONTHDAY=31;COUNT=3"], ny(2026, 1, 31, 12),
                 ny(2026, 1, 31, 13), "America/New_York", WIN_START, WIN_END)
    assert local(occ) == ["2026-01-31 12:00", "2026-03-31 12:00", "2026-05-31 12:00"]


def test_instance_key_matches_google_format():
    assert instance_key(datetime(2026, 12, 14, 14, tzinfo=UTC)) == "20261214T140000Z"
    assert instance_key(date(2026, 12, 14)) == "20261214"
