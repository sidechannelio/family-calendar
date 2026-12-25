"""This and following events: splitting a repeating Google series."""

from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from app.google import writes
from app.google.http import Response
from app.google.split import SplitError, split
from tests.fake_google import FAMILY
from tests.test_google import NOW, sync, timed
from tests.test_google_writes import fake, gdb, gsettings, inp, writes_to  # noqa: F401

TZ = "America/New_York"
NY = ZoneInfo(TZ)


def at(day, hour=17, minute=30):
    return datetime(2026, *day, hour, minute, tzinfo=NY).astimezone(UTC)


# ---------- rules ----------

def halves(rule, start, cut, new_time=time(17, 30), cancelled=(), extra=()):
    s = split([f"RRULE:{rule}", *extra], start, TZ, cut, new_time, list(cancelled))
    return s.before and s.before[0], s.after


def test_count_is_shared_out():
    before, after = halves("FREQ=WEEKLY;COUNT=10;BYDAY=MO,WE", at((9, 7)), at((9, 16)))
    assert before == "RRULE:FREQ=WEEKLY;BYDAY=MO,WE;UNTIL=20260916T212959Z"
    assert after == ["RRULE:FREQ=WEEKLY;BYDAY=MO,WE;COUNT=7"]


def test_until_keeps_the_last_day_when_the_time_moves_later():
    # Ends exactly at the last 5:30 PM event; at 8 PM that day still has to count.
    _, after = halves("FREQ=WEEKLY;UNTIL=20260928T213000Z", at((9, 7)), at((9, 14)), time(20))
    assert after == ["RRULE:FREQ=WEEKLY;UNTIL=20260929T035959Z"]


def test_across_the_clock_change_and_every_other_week():
    before, after = halves("FREQ=WEEKLY;INTERVAL=2;BYDAY=MO", at((10, 19)), at((11, 2)), time(18))
    assert before.endswith("UNTIL=20261102T222959Z")  # EST by then
    assert after == ["RRULE:FREQ=WEEKLY;INTERVAL=2;BYDAY=MO"]
    with pytest.raises(SplitError):  # an off week
        halves("FREQ=WEEKLY;INTERVAL=2;BYDAY=MO", at((10, 19)), at((10, 26)))


def test_skipped_days_stay_skipped_at_the_new_time():
    _, after = halves("FREQ=DAILY", at((9, 7)), at((9, 9)), time(18),
                      cancelled=[at((9, 11))], extra=["EXDATE;TZID=America/New_York:"
                                                      "20260908T173000,20260910T173000"])
    assert after == ["RRULE:FREQ=DAILY", "EXDATE:20260910T220000Z,20260911T220000Z"]


def test_all_day_and_month_end_rules():
    s = split(["RRULE:FREQ=MONTHLY;UNTIL=20261231"], date(2026, 8, 31), None,
              date(2026, 10, 31), None, [])
    assert s.before == ["RRULE:FREQ=MONTHLY;UNTIL=20261030"]
    assert s.after == ["RRULE:FREQ=MONTHLY;UNTIL=20261231"]


def test_first_occurrence_leaves_nothing_before():
    assert halves("FREQ=WEEKLY", at((9, 7)), at((9, 7)))[0] is None


@pytest.mark.parametrize("lines", [["RDATE:20260914T213000Z"],
                                   ["RRULE:FREQ=WEEKLY", "EXRULE:FREQ=MONTHLY"],
                                   ["RRULE:FREQ=WEEKLY", "RRULE:FREQ=DAILY"],
                                   ["RRULE:FREQ=HOURLY"]])
def test_unusual_rules_are_refused(lines):
    with pytest.raises(SplitError):
        split(lines, at((9, 7)), TZ, at((9, 14)), time(18), [])


# ---------- against Google ----------

def series(fake, **extra):  # noqa: F811
    """Mondays 5:30 PM, Dec 14 to Jan 18."""
    fake.put(FAMILY, timed("s1", "Soccer", "2026-12-14T17:30:00-05:00",
                           "2026-12-14T19:00:00-05:00", description="Bring water",
                           recurrence=["RRULE:FREQ=WEEKLY;BYDAY=MO;COUNT=6"], **extra))


def exception(fake, day, title="Soccer", start="17:30", end="19:00", on=None,  # noqa: F811
              **extra):
    fake.put(FAMILY, timed(
        f"s1_{day.replace('-', '')}T223000Z", title, f"{on or day}T{start}:00-05:00",
        f"{on or day}T{end}:00-05:00", recurringEventId="s1",
        originalStartTime={"dateTime": f"{day}T22:30:00Z"},
        **{"description": "Bring water", **extra}))


def shown(db):
    return [(r["title"], r["start_at"][5:16], r["location"]) for r in db.execute(
        "SELECT * FROM events WHERE source = 'google' ORDER BY start_at")]


def on(db, start):
    return db.execute("SELECT * FROM events WHERE start_at LIKE ?", (f"%{start}%",)).fetchone()


def later(**kw):
    """Edit the Dec 28 one: new name, 6 to 7:30 PM."""
    return inp(**{"title": "Practice", "start_date": date(2026, 12, 28),
                  "end_date": date(2026, 12, 28), "start_time": time(18),
                  "end_time": time(19, 30), **kw})


def test_following_events_change_and_earlier_ones_stay(gdb, gsettings, fake):  # noqa: F811
    series(fake)
    sync(gdb, gsettings, fake)
    writes.update(gdb, gsettings, fake, on(gdb, "12-28"), later(location="Gym"),
                  scope="following", now=NOW)
    assert shown(gdb) == [
        ("Soccer", "12-14T22:30", None), ("Soccer", "12-21T22:30", None),
        ("Practice", "12-28T23:00", "Gym"), ("Practice", "01-04T23:00", "Gym"),
        ("Practice", "01-11T23:00", "Gym"), ("Practice", "01-18T23:00", "Gym")]
    [new] = [i for _, i in fake.events[FAMILY].values() if i.get("summary") == "Practice"]
    assert new["description"] == "Bring water"  # not on the form, but not lost


def test_later_changes_are_kept(gdb, gsettings, fake):  # noqa: F811
    series(fake)
    exception(fake, "2026-12-21", title="Early game")                    # before the split
    exception(fake, "2027-01-04", start="16:00", end="17:00", on="2027-01-05")  # moved
    exception(fake, "2027-01-11", location="Field 3", description="Bring snacks")
    exception(fake, "2027-01-18")
    fake.delete(FAMILY, "s1_20270118T223000Z")                           # cancelled
    sync(gdb, gsettings, fake)
    writes.update(gdb, gsettings, fake, on(gdb, "12-28"), later(), scope="following", now=NOW)
    assert shown(gdb) == [
        ("Soccer", "12-14T22:30", None), ("Early game", "12-21T22:30", None),
        ("Practice", "12-28T23:00", ""),
        ("Practice", "01-05T21:00", ""),          # still moved; the name follows the series
        ("Practice", "01-11T23:00", "Field 3")]   # still at Field 3; the time follows
    [snacks] = [i for _, i in fake.events[FAMILY].values() if i.get("location") == "Field 3"]
    assert snacks["description"] == "Bring snacks"
    # The same after starting over from Google, so nothing lingers there either.
    gdb.execute("UPDATE google_calendars SET sync_token = NULL")
    gdb.commit()
    sync(gdb, gsettings, fake)
    assert len(shown(gdb)) == 5


def test_changes_made_elsewhere_since_the_last_sync_are_kept_too(
        gdb, gsettings, fake):  # noqa: F811
    series(fake)
    sync(gdb, gsettings, fake)
    row = on(gdb, "12-28")
    exception(fake, "2027-01-11", location="Field 3")
    writes.update(gdb, gsettings, fake, row, later(), scope="following", now=NOW)
    assert ("Practice", "01-11T23:00", "Field 3") in shown(gdb)


def test_splitting_at_an_occurrence_that_was_moved(gdb, gsettings, fake):  # noqa: F811
    series(fake)
    exception(fake, "2026-12-28", on="2026-12-30", location="Away")
    sync(gdb, gsettings, fake)
    writes.update(gdb, gsettings, fake, on(gdb, "12-30"),
                  later(start_date=date(2026, 12, 30), end_date=date(2026, 12, 30)),
                  scope="following", now=NOW)
    # It stays on its Wednesday; the rest are still Mondays.
    assert [s for _, s, _ in shown(gdb)][2:4] == ["12-30T23:00", "01-04T23:00"]
    assert len(shown(gdb)) == 6


def test_from_the_first_event_replaces_the_whole_series(gdb, gsettings, fake):  # noqa: F811
    series(fake)
    exception(fake, "2027-01-11", location="Field 3")
    sync(gdb, gsettings, fake)
    writes.update(gdb, gsettings, fake, on(gdb, "12-14"),
                  later(start_date=date(2026, 12, 14), end_date=date(2026, 12, 14)),
                  scope="following", now=NOW)
    assert {t for t, _, _ in shown(gdb)} == {"Practice"} and len(shown(gdb)) == 6
    assert ("Practice", "01-11T23:00", "Field 3") in shown(gdb)


def test_deleting_this_and_following(gdb, gsettings, fake):  # noqa: F811
    series(fake)
    exception(fake, "2027-01-11", location="Field 3")
    sync(gdb, gsettings, fake)
    writes.delete(gdb, gsettings, fake, on(gdb, "12-28"), scope="following", now=NOW)
    assert [s for _, s, _ in shown(gdb)] == ["12-14T22:30", "12-21T22:30"]
    writes.delete(gdb, gsettings, fake, on(gdb, "12-14"), scope="following", now=NOW)
    assert shown(gdb) == []


def test_all_day_series(gdb, gsettings, fake):  # noqa: F811
    fake.put(FAMILY, {"id": "s1", "summary": "Trash", "start": {"date": "2026-12-15"},
                      "end": {"date": "2026-12-16"}, "recurrence": ["RRULE:FREQ=WEEKLY;COUNT=4"]})
    fake.put(FAMILY, timed("s1_20270105", "Trash", "2027-01-05T07:00:00-05:00",
                           "2027-01-05T08:00:00-05:00", recurringEventId="s1",
                           originalStartTime={"date": "2027-01-05"}))
    sync(gdb, gsettings, fake)
    writes.update(gdb, gsettings, fake, on(gdb, "12-22"), inp(
        title="Recycling", all_day=True, start_date=date(2026, 12, 22),
        end_date=date(2026, 12, 22)), scope="following", now=NOW)
    assert [(t, s) for t, s, _ in shown(gdb)] == [
        ("Trash", "12-15"), ("Recycling", "12-22"), ("Recycling", "12-29"),
        ("Recycling", "01-05T12:00")]  # this one had been given a time


@pytest.mark.parametrize(("change", "message"), [
    ({"start_date": date(2026, 12, 29), "end_date": date(2026, 12, 29)}, "another day"),
    ({"all_day": True}, "all-day and timed"),
])
def test_what_cannot_be_done_to_following_events(
        gdb, gsettings, fake, change, message):  # noqa: F811
    series(fake)
    sync(gdb, gsettings, fake)
    with pytest.raises(writes.WriteError, match=message):
        writes.update(gdb, gsettings, fake, on(gdb, "12-28"), later(**change),
                      scope="following", now=NOW)
    assert writes_to(fake) == []


def test_someone_elses_series_is_refused(gdb, gsettings, fake):  # noqa: F811
    series(fake, organizer={"email": "coach@example.com"})
    sync(gdb, gsettings, fake)
    for act in (lambda e: writes.update(gdb, gsettings, fake, e, later(), "following", NOW),
                lambda e: writes.delete(gdb, gsettings, fake, e, "following", NOW)):
        with pytest.raises(writes.WriteError, match="organizes"):
            act(on(gdb, "12-28"))
    assert writes_to(fake) == []


# ---------- failures partway ----------

class Flaky:
    """Passes requests on until `when(method, url)` says to fail, `times` times. With
    `applied`, Google makes the change but the answer is lost."""

    def __init__(self, google, when, times=1, applied=False, error=None):
        self.google, self.when, self.times = google, when, times
        self.applied, self.error = applied, error

    def __call__(self, method, url, **kw):
        if self.times and self.when(method, url):
            self.times -= 1
            if self.applied:
                self.google(method, url, **kw)
            if self.error:
                return Response(self.error, {"error": {"message": "no"}})
            raise OSError("connection lost")
        return self.google(method, url, **kw)


def ends_old(method, url):
    return method == "PATCH" and url.endswith("/s1")


@pytest.mark.parametrize("when", [
    lambda m, u: m == "POST" and u.endswith("/events"),
    lambda m, u: m == "PATCH" and not u.endswith("/s1"),
    ends_old,
])
@pytest.mark.parametrize("error", [None, 500])
def test_a_failure_partway_leaves_the_series_as_it_was(
        gdb, gsettings, fake, when, error):  # noqa: F811
    series(fake)
    exception(fake, "2027-01-11", location="Field 3")
    sync(gdb, gsettings, fake)
    before = shown(gdb)
    with pytest.raises(writes.WriteError):
        writes.update(gdb, gsettings, Flaky(fake, when, error=error), on(gdb, "12-28"), later(),
                      scope="following", now=NOW)
    sync(gdb, gsettings, fake)
    assert shown(gdb) == before


def test_lost_answers_do_not_lose_or_double_events(gdb, gsettings, fake):  # noqa: F811
    series(fake)
    sync(gdb, gsettings, fake)
    before = shown(gdb)
    # Created, but the answer never came: the copy is removed again.
    created = Flaky(fake, lambda m, u: m == "POST" and u.endswith("/events"), applied=True)
    with pytest.raises(writes.WriteError):
        writes.update(gdb, gsettings, created, on(gdb, "12-28"), later(), "following", NOW)
    sync(gdb, gsettings, fake)
    assert shown(gdb) == before
    # The old series did end: that's a success.
    writes.update(gdb, gsettings, Flaky(fake, ends_old, applied=True), on(gdb, "12-28"),
                  later(), "following", NOW)
    assert [t for t, _, _ in shown(gdb)] == ["Soccer"] * 2 + ["Practice"] * 4


def test_offline_at_the_last_step_keeps_both_and_says_so(gdb, gsettings, fake):  # noqa: F811
    series(fake)
    sync(gdb, gsettings, fake)
    gone = []

    def offline(method, url):
        if ends_old(method, url):
            gone.append(1)
        return bool(gone)

    with pytest.raises(writes.WriteError, match="show twice"):
        writes.update(gdb, gsettings, Flaky(fake, offline, times=99), on(gdb, "12-28"),
                      later(), "following", NOW)
    sync(gdb, gsettings, fake)
    titles = [t for t, _, _ in shown(gdb)]
    assert titles.count("Soccer") == 6 and titles.count("Practice") == 4
