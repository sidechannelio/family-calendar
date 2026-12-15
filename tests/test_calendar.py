from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from app.models import Event
from app.services.calendar import build_days, load_events, local_day_span

NY = ZoneInfo("America/New_York")
SUNDAY = date(2026, 12, 13)


def timed(title, start, end, id=1):
    return Event(id=id, title=title, member=None, all_day=False, start=start, end=end)


def all_day(title, start, end, id=1):
    return Event(id=id, title=title, member=None, all_day=True, start=start, end=end)


def ny(*args):
    return datetime(*args, tzinfo=NY).astimezone(UTC)


def week(events, today=SUNDAY):
    return build_days(events, SUNDAY, 7, today, NY)


def test_all_day_end_date_is_exclusive():
    e = all_day("Field trip", date(2026, 12, 14), date(2026, 12, 15))
    assert local_day_span(e, NY) == (date(2026, 12, 14), date(2026, 12, 14))
    days = week([e])
    assert [len(d.all_day) for d in days] == [0, 1, 0, 0, 0, 0, 0]


def test_multi_day_all_day_event_fills_each_day():
    e = all_day("Work trip", date(2026, 12, 16), date(2026, 12, 19))
    assert [len(d.all_day) for d in week([e])] == [0, 0, 0, 1, 1, 1, 0]


def test_event_starting_before_the_week_is_clipped():
    e = all_day("Visit", date(2026, 12, 10), date(2026, 12, 15))
    assert [len(d.all_day) for d in week([e])] == [1, 1, 0, 0, 0, 0, 0]


def test_late_evening_event_stays_on_its_local_day():
    # 10 PM Monday EST is 03:00 UTC Tuesday; it must show on Monday.
    e = timed("Late call", ny(2026, 12, 14, 22), ny(2026, 12, 14, 23, 30))
    days = week([e])
    assert [len(d.timed) for d in days] == [0, 1, 0, 0, 0, 0, 0]
    assert days[1].timed[0].label == "10 PM"


def test_event_ending_at_midnight_does_not_spill_over():
    e = timed("Party", ny(2026, 12, 19, 20), ny(2026, 12, 20, 0))
    assert local_day_span(e, NY) == (date(2026, 12, 19), date(2026, 12, 19))


def test_overnight_event_goes_in_all_day_row_with_hints():
    e = timed("Sleepover", ny(2026, 12, 18, 19), ny(2026, 12, 19, 11))
    days = week([e])
    assert [d.timed for d in days] == [[]] * 7
    assert days[5].all_day[0].label == "from 7 PM"
    assert days[6].all_day[0].label == "until 11 AM"


def test_timed_events_sorted_by_start():
    late = timed("Late", ny(2026, 12, 14, 18), ny(2026, 12, 14, 19), id=1)
    early = timed("Early", ny(2026, 12, 14, 8), ny(2026, 12, 14, 9), id=2)
    assert [i.event.title for i in week([late, early])[1].timed] == ["Early", "Late"]


def test_dst_week_keeps_wall_clock_times():
    # Week of the spring-forward change: 9 AM stays 9 AM on both sides of it.
    sunday = date(2026, 3, 8)
    before = timed("Before", ny(2026, 3, 7, 9), ny(2026, 3, 7, 10), id=1)
    after = timed("After", ny(2026, 3, 9, 9), ny(2026, 3, 9, 10), id=2)
    days = build_days([before, after], sunday, 7, sunday, NY)
    assert days[1].timed[0].label == "9 AM"
    prev = build_days([before], date(2026, 3, 1), 7, sunday, NY)
    assert prev[6].timed[0].label == "9 AM"


def test_today_flag():
    days = week([], today=date(2026, 12, 16))
    assert [d.is_today for d in days] == [False, False, False, True, False, False, False]


def test_load_events_filters_to_range(db):
    rows = [
        ("in-week", 0, "2026-12-15T14:00:00Z", "2026-12-15T15:00:00Z"),
        ("late-sat", 0, "2026-12-20T03:00:00Z", "2026-12-20T04:00:00Z"),  # Sat 10 PM local
        ("next-sun", 0, "2026-12-20T15:00:00Z", "2026-12-20T16:00:00Z"),
        ("before", 1, "2026-12-11", "2026-12-12"),
        ("spans-in", 1, "2026-12-11", "2026-12-14"),
    ]
    with db:
        db.executemany(
            "INSERT INTO events (source, external_id, title, all_day, start_at, end_at)"
            " VALUES ('test', ?, ?, ?, ?, ?)",
            [(r[0], r[0], r[1], r[2], r[3]) for r in rows],
        )
    titles = {e.title for e in load_events(db, SUNDAY, date(2026, 12, 19), NY)}
    assert titles == {"in-week", "late-sat", "spans-in"}
