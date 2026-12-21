import re
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest
import time_machine
from fastapi.testclient import TestClient

from app.db import connect
from app.main import create_app
from app.routes.views import month_range
from app.services import homework as hw
from app.services.timeutil import add_months
from tests.conftest import make_settings, student_feed

NY = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 14, 17, 0, tzinfo=UTC)  # Mon Dec 14, noon in New York


@pytest.mark.parametrize("first, expected", [
    (date(2026, 12, 1), (date(2026, 11, 29), date(2027, 1, 2))),   # 5 weeks
    (date(2027, 1, 1), (date(2026, 12, 27), date(2027, 2, 6))),    # 6 weeks
    (date(2026, 2, 1), (date(2026, 2, 1), date(2026, 2, 28))),     # exactly 4 weeks
])
def test_month_range_is_whole_weeks(first, expected):
    assert month_range(first) == expected


def test_add_months_wraps_years():
    assert add_months(date(2026, 12, 1), 1) == date(2027, 1, 1)
    assert add_months(date(2026, 1, 15), -1) == date(2025, 12, 1)


@pytest.fixture
def mclient(tmp_path):
    with time_machine.travel(NOW, tick=False), \
            TestClient(create_app(make_settings(tmp_path, seed_sample_data=False))) as c:
        yield c


def add_event(client, title, start, end, all_day=False):
    db = connect(client.app.state.settings.db_path)
    with db:
        db.execute("INSERT INTO events (source, external_id, title, all_day, start_at, end_at)"
                   " VALUES ('test', ?, ?, ?, ?, ?)",
                   (title, title, int(all_day), start, end))
    db.close()


def test_month_grid_and_navigation(mclient):
    add_event(mclient, "Dentist", "2026-12-15T19:15:00Z", "2026-12-15T20:00:00Z")
    add_event(mclient, "Ski trip", "2026-12-26", "2026-12-29", all_day=True)
    r = mclient.get("/month?start=2026-12-20")  # normalized to the 1st
    assert r.status_code == 200
    assert "December 2026" in r.text
    assert r.text.count('class="mday ') + r.text.count('class="mday"') == 35
    assert r.text.count("other-month") == 4  # Nov 29, 30, Jan 1, 2
    assert "start=2026-11-01" in r.text and "start=2027-01-01" in r.text
    assert "2:15 PM</span> Dentist" in r.text
    assert r.text.count(">Ski trip<") == 3  # Dec 26, 27, 28
    # The Week button goes to this week, since this is the current month.
    assert 'href="/week?start=2026-12-13"' in r.text


def test_week_and_month_link_to_each_other(mclient):
    r = mclient.get("/week?start=2026-11-29")  # Nov 29 – Dec 5: mostly December
    assert 'href="/month?start=2026-12-01">Month' in r.text
    r = mclient.get("/week?start=2027-01-31")  # Jan 31 – Feb 6: mostly February
    assert 'href="/month?start=2027-02-01">Month' in r.text
    r = mclient.get("/month?start=2027-01-01")  # not this month: its first week
    assert 'href="/week?start=2026-12-27">Week' in r.text


def test_busy_day_shows_more(mclient):
    for i in range(6):
        add_event(mclient, f"Thing {i}", f"2026-12-17T1{i}:00:00Z", f"2026-12-17T1{i}:30:00Z")
    r = mclient.get("/month")
    assert "+3 more" in r.text and "Thing 2" in r.text and "Thing 3" not in r.text
    detail = mclient.get("/day?date=2026-12-17")
    assert len(re.findall(r'data-get="/events/\d+"', detail.text)) == 6
    assert 'href="/week?start=2026-12-13"' in detail.text
    assert "/events/new?date=2026-12-17" in detail.text


def test_empty_day_detail(mclient):
    r = mclient.get("/day?date=2026-12-18")
    assert r.status_code == 200 and "Nothing on this day" in r.text
    assert mclient.get("/day?date=nope").status_code == 422


def test_homework_month_colors_items_by_status(mclient):
    db = connect(mclient.app.state.settings.db_path)
    student, _ = student_feed(db)
    ids = {t: hw.add_manual(db, student, t, None, d) for t, d in [
        ("Old essay", date(2026, 12, 10)),
        ("Lab report", date(2026, 12, 11)),
        ("Poster", date(2026, 12, 18)),
        ("Next year", date(2027, 1, 5)),
    ]}
    hw.set_status(db, hw.get_item(db, ids["Lab report"], NY), hw.COMPLETED,
                  today=date(2026, 12, 14), parent=True, now=NOW)
    db.close()

    r = mclient.get(f"/homework/month?student={student}")
    assert r.status_code == 200 and "December 2026" in r.text
    chips = dict((t, s) for s, t in re.findall(r'class="mhw hw-st-(\w+)">([^<]+)<', r.text))
    assert chips == {"Old essay": "late", "Lab report": "completed", "Poster": "todo"}
    # Student tabs keep the month view.
    assert f'href="/homework/month?start=2026-12-01&amp;student={student}"' in r.text

    r = mclient.get(f"/homework/month?student={student}&start=2027-01-01")
    assert "Next year" in r.text and "Poster" not in r.text  # grid starts Dec 27
    day = mclient.get(f"/homework/day?student={student}&date=2026-12-11")
    assert "Lab report" in day.text and "Completed" in day.text


def test_homework_remembers_the_last_student(mclient):
    db = connect(mclient.app.state.settings.db_path)
    first, _ = student_feed(db, "Charlie")
    second, _ = student_feed(db, "Delta", url="https://school.example.com/feeds/d.ics")
    db.close()

    def current(r):
        return re.search(r'class="student-tab active"[^>]*>\s*(\w+)', r.text).group(1)

    assert current(mclient.get("/homework")) == "Charlie"  # nothing remembered: the first
    assert current(mclient.get(f"/homework?student={second}")) == "Delta"
    assert current(mclient.get("/homework")) == "Delta"
    assert current(mclient.get("/homework/month")) == "Delta"  # List and Month share it
    assert current(mclient.get(f"/homework/month?student={first}")) == "Charlie"
    assert current(mclient.get("/homework")) == "Charlie"

    mclient.cookies.clear()
    mclient.cookies.set("hw_student", "999")  # a student removed since: fall back
    assert current(mclient.get("/homework")) == "Charlie"
    mclient.cookies.clear()
    mclient.cookies.set("hw_student", "nonsense")
    assert current(mclient.get("/homework")) == "Charlie"
