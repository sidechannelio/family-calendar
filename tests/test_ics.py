from datetime import UTC, datetime, timedelta
from urllib.parse import unquote
from zoneinfo import ZoneInfo

import pytest
import time_machine
from fastapi.testclient import TestClient

from app.main import create_app
from app.routes.settings import sync_warnings
from app.sync import ics
from tests.conftest import make_settings

NY = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 14, 17, 0, tzinfo=UTC)
LINK = "https://college.example.edu/feeds/student_SECRET42.ics"

CLASSES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//College//EN
BEGIN:VTIMEZONE
TZID:Central Standard Time
BEGIN:STANDARD
DTSTART:16010101T020000
TZOFFSETFROM:-0500
TZOFFSETTO:-0600
RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU
END:STANDARD
BEGIN:DAYLIGHT
DTSTART:16010101T020000
TZOFFSETFROM:-0600
TZOFFSETTO:-0500
RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU
END:DAYLIGHT
END:VTIMEZONE
BEGIN:VEVENT
UID:calc@college
DTSTART;TZID=Central Standard Time:20261214T090000
DTEND;TZID=Central Standard Time:20261214T101500
RRULE:FREQ=WEEKLY;BYDAY=MO,WE;UNTIL=20261231T235959Z
EXDATE;TZID=Central Standard Time:20261221T090000
SUMMARY:Calculus I
LOCATION:Room 101
END:VEVENT
BEGIN:VEVENT
UID:calc@college
RECURRENCE-ID;TZID=Central Standard Time:20261216T090000
DTSTART;TZID=Central Standard Time:20261216T130000
DTEND;TZID=Central Standard Time:20261216T141500
SUMMARY:Calculus I (review session)
END:VEVENT
BEGIN:VEVENT
UID:finals@college
DTSTART;VALUE=DATE:20261218
DURATION:P3D
SUMMARY:Finals
END:VEVENT
BEGIN:VEVENT
UID:floating@college
DTSTART:20261215T180000
DTEND:20261215T190000
SUMMARY:Study group
END:VEVENT
BEGIN:VEVENT
UID:gone@college
DTSTART:20261217T150000Z
DTEND:20261217T160000Z
STATUS:CANCELLED
SUMMARY:Cancelled lab
END:VEVENT
END:VCALENDAR
""".replace("\n", "\r\n").encode()


def rows(db, cal_id):
    return [dict(r) for r in db.execute(
        "SELECT title, all_day, start_at, end_at, member_id FROM events WHERE calendar_id = ?"
        " ORDER BY start_at, title", (ics.calendar_key(cal_id),))]


def add_link(db, fetcher=lambda _u: CLASSES, **kw):
    return ics.add(db, kw.pop("name", "Alex – classes"), kw.pop("member", None), NY,
                   url=LINK, fetcher=fetcher, now=NOW, **kw)


# ---------- parsing / expansion ----------

def test_expands_recurring_with_windows_timezone_exdate_and_override(db):
    cal_id = add_link(db)
    got = [(r["title"], r["start_at"]) for r in rows(db, cal_id)]
    assert got == [
        # 9 AM Central = 15:00 UTC; Dec 21 excluded; Dec 16 moved to 1 PM.
        ("Calculus I", "2026-12-14T15:00:00Z"),
        ("Study group", "2026-12-15T23:00:00Z"),  # floating 6 PM read as New York time
        ("Calculus I (review session)", "2026-12-16T19:00:00Z"),
        ("Finals", "2026-12-18"),
        ("Calculus I", "2026-12-23T15:00:00Z"),
        ("Calculus I", "2026-12-28T15:00:00Z"),
        ("Calculus I", "2026-12-30T15:00:00Z"),
    ]
    finals = next(r for r in rows(db, cal_id) if r["title"] == "Finals")
    assert (finals["all_day"], finals["end_at"]) == (1, "2026-12-21")  # DURATION P3D


@pytest.mark.parametrize(("raw", "expected"), [
    ("webcal://example.com/cal.ics", "https://example.com/cal.ics"),
    ("  https://example.com/a.ics ", "https://example.com/a.ics"),
])
def test_normalize_url(raw, expected):
    assert ics.normalize_url(raw) == expected


@pytest.mark.parametrize("raw", ["file:///etc/passwd", "ftp://x/y.ics", "not a url", ""])
def test_rejects_non_http_links(raw):
    with pytest.raises(ics.IcsError):
        ics.normalize_url(raw)


def test_rejects_non_calendar_content(db):
    with pytest.raises(ics.IcsError, match="isn't an iCalendar"):
        add_link(db, fetcher=lambda _u: b"<html>Sign in</html>")
    with pytest.raises(ics.IcsError):
        ics.add(db, "x", None, NY, content=b"hello", now=NOW)
    assert db.execute("SELECT COUNT(*) FROM ics_calendars").fetchone()[0] == 0


def test_needs_exactly_one_source_and_a_name(db):
    with pytest.raises(ics.IcsError):
        ics.add(db, "x", None, NY, now=NOW)
    with pytest.raises(ics.IcsError):
        ics.add(db, "x", None, NY, url=LINK, content=CLASSES, now=NOW)
    with pytest.raises(ics.IcsError, match="name"):
        ics.add(db, "   ", None, NY, content=CLASSES, now=NOW)


def test_source_description_hides_the_link():
    assert ics.describe_source(LINK) == "Link · college.example.edu"
    assert ics.describe_source(None) == "Uploaded file"


# ---------- refresh behaviour ----------

def test_uploaded_file(db):
    cal_id = ics.add(db, "Exported", None, NY, content=CLASSES, now=NOW)
    assert len(rows(db, cal_id)) == 7
    assert ics.refresh(db, cal_id, NY, fetcher=lambda _u: pytest.fail("no download"), now=NOW)


def test_refresh_picks_up_changes(db):
    cal_id = add_link(db)
    changed = CLASSES.replace(b"SUMMARY:Finals", b"SUMMARY:Final exams")
    assert ics.refresh(db, cal_id, NY, fetcher=lambda _u: changed, now=NOW)
    assert "Final exams" in [r["title"] for r in rows(db, cal_id)]


def test_failed_refresh_keeps_events_and_hides_link(db, settings, caplog):
    cal_id = add_link(db)

    def boom(url):
        raise OSError(f"connection refused for {url}")

    later = NOW + timedelta(hours=3)
    assert not ics.refresh(db, cal_id, NY, fetcher=boom, now=later)
    assert len(rows(db, cal_id)) == 7
    error = db.execute("SELECT last_error FROM ics_calendars").fetchone()[0]
    assert "SECRET42" not in error and "SECRET42" not in caplog.text
    assert sync_warnings(db, settings, later) == ["Alex – classes updated 3 h ago"]


def test_garbage_refresh_keeps_last_good_copy(db):
    cal_id = add_link(db)
    assert not ics.refresh(db, cal_id, NY, fetcher=lambda _u: b"<html/>", now=NOW)
    assert len(rows(db, cal_id)) == 7


def test_window_slides_without_download(db):
    cal_id = ics.add(db, "Exported", None, NY, content=CLASSES, now=NOW)
    much_later = NOW + timedelta(days=200)
    ics.refresh(db, cal_id, NY, now=much_later)
    assert rows(db, cal_id) == []  # all events are now older than the 90-day window


def test_person_change_and_remove(db):
    cal_id = add_link(db)
    member = db.execute("SELECT id FROM members WHERE name = 'Charlie'").fetchone()[0]
    ics.update(db, cal_id, "Alex – college", member)
    assert {r["member_id"] for r in rows(db, cal_id)} == {member}
    assert db.execute("SELECT name FROM ics_calendars").fetchone()[0] == "Alex – college"
    ics.remove(db, cal_id)
    assert rows(db, cal_id) == []


# ---------- routes ----------

@time_machine.travel(NOW, tick=False)
def test_add_by_upload_and_link_through_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(ics, "fetch", lambda url, timeout=30: CLASSES)
    with TestClient(create_app(make_settings(tmp_path, seed_sample_data=False))) as c:
        r = c.post("/settings/ics", data={"name": "Exported", "member": "3"},
                   files={"file": ("cal.ics", CLASSES, "text/calendar")},
                   follow_redirects=False)
        assert "Added" in unquote(r.headers["location"])
        r = c.post("/settings/ics", data={"name": "College", "url": LINK},
                   follow_redirects=False)
        assert "Added" in unquote(r.headers["location"])
        page = c.get("/settings").text
        assert "Link · college.example.edu" in page and "Uploaded file" in page
        assert "SECRET42" not in page
        week = c.get("/week").text
        assert "Calculus I" in week and "#2E86DE" in week  # member 3 = Charlie (blue)


@time_machine.travel(NOW, tick=False)
def test_add_errors_are_shown(tmp_path, monkeypatch):
    monkeypatch.setattr(ics, "fetch", lambda url, timeout=30: b"<html/>")
    with TestClient(create_app(make_settings(tmp_path))) as c:
        r = c.post("/settings/ics", data={"name": "Bad", "url": LINK}, follow_redirects=False)
        assert "Couldn't add the calendar" in unquote(r.headers["location"])
        assert c.post("/settings/ics/99/delete").status_code == 404
