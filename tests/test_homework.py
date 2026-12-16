import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import time_machine

from app.db import connect, migrate
from app.services.homework import (
    add_manual,
    delete_manual,
    load_completed,
    load_panel,
)
from app.sync import canvas
from tests.conftest import make_settings, student_feed, toggle_done

NY = ZoneInfo("America/New_York")
FEED = (Path(__file__).parent / "fixtures" / "canvas_feed.ics").read_bytes()
NOW = datetime(2026, 12, 14, 17, 0, tzinfo=UTC)
TODAY = date(2026, 12, 14)


def load(db, today=TODAY, overdue_days=7):
    member_id, feed_id = student_feed(db)
    canvas.sync_feed(db, feed_id, NY, now=NOW, fetcher=lambda _u: FEED)
    return load_panel(db, member_id, today, NY, overdue_days=overdue_days, upcoming_days=7)


def delta(db):
    return student_feed(db)[0]


def titles(items):
    return [i.title for i in items]


def test_grouping(db):
    p = load(db)
    assert titles(p.overdue) == ["Reading Log"]
    assert titles(p.today) == ["Bellwork 1-1"]
    upcoming = {d: titles(items) for d, items in p.upcoming}
    assert upcoming == {
        date(2026, 12, 15): ["Unit 1 Review (4th Period)", "Late-night Discussion Post"],
        date(2026, 12, 16): ["Cells, Plants, and Energy Test Review"],
    }


def test_timed_items_show_due_time_and_short_course(db):
    item = dict(load(db).upcoming)[date(2026, 12, 15)][0]
    assert item.due_time == "10:02 AM"
    assert item.course == "Sign Language 1"


def test_checked_overdue_items_drop_off(db):
    p = load(db)
    toggle_done(db, p.overdue[0].id, NOW)
    assert load(db).overdue == []


def test_toggle_twice_unchecks(db):
    item = load(db).today[0]
    toggle_done(db, item.id, NOW)
    toggle_done(db, item.id, NOW)
    assert not load(db).today[0].done


def test_overdue_window(db):
    assert load(db, overdue_days=3).overdue == []  # due Dec 10, four days ago


def test_far_future_items_are_not_shown(db):
    p = load(db)
    assert all(d <= date(2026, 12, 21) for d, _ in p.upcoming)


def test_manual_items(db):
    item_id = add_manual(db, delta(db), "Science poster", "Biology", date(2026, 12, 14))
    assert "Science poster" in titles(load(db).today)
    assert delete_manual(db, item_id)
    assert "Science poster" not in titles(load(db).today)


def test_canvas_items_cannot_be_deleted(db):
    item = load(db).today[0]
    assert not delete_manual(db, item.id)


def test_completed_lists_checked_items_newest_first(db):
    p = load(db)
    overdue, today = p.overdue[0], p.today[0]
    toggle_done(db, overdue.id, NOW)
    toggle_done(db, today.id, NOW + timedelta(minutes=5))
    done = load_completed(db, delta(db), NY)
    assert [i.id for i in done] == [today.id, overdue.id]
    assert done[0].status_at == NOW + timedelta(minutes=5)


def test_unchecking_from_completed_restores_overdue_item(db):
    item = load(db).overdue[0]
    toggle_done(db, item.id, NOW)
    assert load(db).overdue == []
    toggle_done(db, item.id, NOW)
    assert load_completed(db, delta(db), NY) == []
    assert [i.id for i in load(db).overdue] == [item.id]


def test_completed_survives_feed_refresh(db):
    item = load(db).today[0]
    toggle_done(db, item.id, NOW)
    load(db)  # syncs the feed again
    assert [i.id for i in load_completed(db, delta(db), NY)] == [item.id]


# ---------- routes ----------

def students(settings, *names):
    """Mark members as students in the app's database; returns their ids."""
    conn = connect(settings.db_path)
    ids = []
    with conn:
        for name in names:
            conn.execute("UPDATE members SET is_student = 1 WHERE name = ?", (name,))
            ids.append(conn.execute("SELECT id FROM members WHERE name = ?", (name,)).fetchone()[0])
    return ids


def add(client, student, title, due):
    return client.post("/homework", data={"title": title, "due_date": due, "member": student})


def test_homework_has_its_own_page(client, settings):
    students(settings, "Delta")
    week = client.get("/week").text
    assert 'id="homework"' not in week and 'href="/homework"' in week
    page = client.get("/homework").text
    assert 'id="homework"' in page and 'aria-current="page"' in page


def test_no_students_explains_what_to_do(client):
    page = client.get("/homework").text
    assert "No students yet" in page and "/settings#members" in page


@time_machine.travel(NOW, tick=False)
def test_one_tab_per_student_with_its_own_count(client, settings):
    charlie, delta = students(settings, "Charlie", "Delta")
    add(client, delta, "Poster", "2026-12-14")
    add(client, delta, "Late", "2026-12-10")
    add(client, charlie, "Essay", "2026-12-16")
    page = client.get("/homework").text  # first student (Charlie) by default
    assert f'href="/homework?student={charlie}"' in page
    assert f'href="/homework?student={delta}"' in page
    assert "Essay" in page and "Poster" not in page
    tabs = page.split('class="student-tabs"')[1].split("</nav>")[0]
    assert tabs.count('class="badge') == 1 and '<span class="badge warn">2 due</span>' in tabs
    page = client.get(f"/homework?student={delta}").text
    assert "Poster" in page and "Late" in page and "Essay" not in page
    # The main Homework tab no longer carries a count.
    assert 'class="badge' not in client.get("/week").text


@time_machine.travel(NOW, tick=False)
def test_columns_are_today_coming_up_overdue(client, settings):
    (delta,) = students(settings, "Delta")
    page = client.get(f"/homework?student={delta}").text
    assert page.index("Due today") < page.index("Coming up") < page.index("Overdue")


@time_machine.travel(NOW, tick=False)
def test_checking_an_item_submits_it_and_clears_the_badge(client, settings):
    (delta,) = students(settings, "Delta")
    r = add(client, delta, "Poster", "2026-12-14")
    assert '<span class="badge">1 due</span>' in r.text  # tabs come back with the list
    item_id = re.search(r'data-post="/homework/(\d+)/toggle"', r.text)[1]
    r = client.post(f"/homework/{item_id}/toggle")
    assert 'class="badge' not in r.text.split("hw-actions")[0]
    assert "Waiting for review" in r.text and 'aria-pressed="true"' in r.text
    # Tapping again un-submits (until a parent has checked it).
    r = client.post(f"/homework/{item_id}/toggle")
    assert "Waiting for review" not in r.text and '<span class="badge">1 due</span>' in r.text


@time_machine.travel(NOW, tick=False)
def test_add_and_delete_through_routes(client, settings):
    (delta,) = students(settings, "Delta")
    r = add(client, delta, "  Poster  ", "2026-12-14")
    assert r.status_code == 200 and "Poster" in r.text
    item_id = re.search(r'data-post="/homework/(\d+)/toggle"', r.text)[1]
    r = client.post(f"/homework/{item_id}/delete")
    assert "Poster" not in r.text


def test_only_students_get_homework(client, settings):
    alpha = connect(settings.db_path).execute(
        "SELECT id FROM members WHERE name = 'Alpha'").fetchone()[0]
    assert add(client, alpha, "Poster", "2026-12-14").status_code == 422


@time_machine.travel(NOW, tick=False)
def test_completed_sheet_and_send_back(client, settings):
    charlie, delta = students(settings, "Charlie", "Delta")
    r = add(client, delta, "Poster", "2026-12-14")
    item_id = re.search(r'data-post="/homework/(\d+)/toggle"', r.text)[1]
    client.post(f"/homework/{item_id}/toggle")
    client.post(f"/homework/{item_id}/review?action=approve")  # no PIN set: open

    r = client.get(f"/homework/completed?student={delta}")
    assert 'id="completed"' in r.text and "Poster" in r.text
    assert "checked Mon Dec 14, 12:00 PM" in r.text
    assert "Poster" not in client.get(f"/homework/completed?student={charlie}").text

    # Sending back from the sheet returns both fragments: sheet without it, panel with it.
    r = client.post(f"/homework/{item_id}/review?action=send_back&view=completed")
    sheet, panel = r.text.split('<div id="homework"')
    assert "Poster" not in sheet and "Nothing completed yet" in sheet
    assert "Poster" in panel and "Waiting for review" not in panel


def test_blank_title_rejected(client, settings):
    (delta,) = students(settings, "Delta")
    assert add(client, delta, "   ", "2026-12-14").status_code == 422


def test_unknown_item_404(client):
    assert client.post("/homework/999/toggle").status_code == 404


@time_machine.travel(NOW, tick=False)
def test_env_feed_moves_to_first_student_with_its_check_marks(tmp_path, monkeypatch):
    """Upgrading from one CANVAS_ICS_URL: existing homework and check marks carry over."""
    from fastapi.testclient import TestClient

    from app.main import create_app

    monkeypatch.setattr(canvas, "fetch", lambda url, timeout=30: FEED)
    monkeypatch.setattr("app.main.run_periodically", _no_background_job)
    # A database from before feeds had students (migrations up to 007).
    conn = connect(tmp_path / "calendar.db")
    migrate(conn, until="008")
    with conn:
        conn.execute("INSERT INTO homework (item_key, source, title, due_date)"
                     " VALUES ('canvas:assignment-1001', 'canvas', 'Old', '2026-12-14')")
        conn.execute("INSERT INTO homework_done (item_key, done_at)"
                     " VALUES ('canvas:assignment-1001', '2026-12-14T12:00:00Z')")
    migrate(conn, until="009")  # 008 only: 009 turns check marks into statuses
    settings = make_settings(tmp_path, canvas_ics_url="https://x.example/feed.ics",
                             homework_member="Delta")
    with TestClient(create_app(settings)) as c:
        delta = conn.execute("SELECT id FROM members WHERE name = 'Delta'").fetchone()[0]
        feed = conn.execute("SELECT member_id, url FROM homework_feeds").fetchone()
        assert tuple(feed) == (delta, "https://x.example/feed.ics")
        r = c.post(f"/homework/refresh?student={delta}")
        assert "Bellwork 1-1" in r.text and "Updated just now" in r.text
        assert re.search(r'aria-current="page">\s*Delta', r.text)
        done = conn.execute("SELECT member_id, status FROM homework_status").fetchall()
        assert [tuple(d) for d in done] == [(delta, "completed")]
        assert 'aria-pressed="true"' in r.text  # the old check mark still applies
    with TestClient(create_app(settings)):
        assert conn.execute("SELECT COUNT(*) FROM homework_feeds").fetchone()[0] == 1


async def _no_background_job(*args, **kwargs):
    return None
