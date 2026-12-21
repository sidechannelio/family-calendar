import re
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
import time_machine
from fastapi.testclient import TestClient

from app.db import connect
from app.main import create_app
from app.routes.parent import safe_next
from app.services import homework as hw
from tests.conftest import make_settings, student_feed

NY = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 14, 17, 0, tzinfo=UTC)  # Mon Dec 14, noon in New York
TODAY = date(2026, 12, 14)
FETCH = {"X-Requested-With": "fetch"}


def item(db, due, title="Poster"):
    member_id, _ = student_feed(db)
    item_id = hw.add_manual(db, member_id, title, None, due)
    return hw.get_item(db, item_id, NY)


def reload(db, it):
    return hw.get_item(db, it.id, NY)


def panel(db, overdue_days=7):
    return hw.load_panel(db, student_feed(db)[0], TODAY, NY, overdue_days=overdue_days,
                         upcoming_days=7)


def set_(db, it, status, parent=False, emailed=False, now=NOW):
    hw.set_status(db, it, status, today=TODAY, parent=parent, emailed_teacher=emailed, now=now)
    return reload(db, it)


# ---------- rules ----------

def test_student_submits_and_can_undo_until_a_parent_checks_it(db):
    it = set_(db, item(db, TODAY), hw.SUBMITTED)
    assert it.status == hw.SUBMITTED and it.status_label == "Waiting for review"
    it = set_(db, it, None)
    assert it.status is None
    it = set_(db, set_(db, it, hw.SUBMITTED), hw.COMPLETED, parent=True)
    assert it.done
    with pytest.raises(hw.StatusError, match="parent already"):
        set_(db, it, None)


def test_only_a_parent_marks_completed(db):
    with pytest.raises(hw.StatusError, match="Only a parent"):
        set_(db, item(db, TODAY), hw.COMPLETED)


@pytest.mark.parametrize("status", [hw.BLOCKED, hw.LOCKED, hw.EXPIRED])
def test_past_due_statuses_only_for_past_due_work(db, status):
    with pytest.raises(hw.StatusError, match="past-due"):
        set_(db, item(db, TODAY), status, emailed=True)


@pytest.mark.parametrize("status", [hw.BLOCKED, hw.LOCKED])
def test_blocked_and_locked_need_the_teacher_emailed(db, status):
    it = item(db, TODAY - timedelta(days=3))
    with pytest.raises(hw.StatusError, match="Email your teacher"):
        set_(db, it, status)
    it = set_(db, it, status, emailed=True)
    assert it.status == status and it.emailed_teacher


def test_emailed_flag_only_sticks_to_blocked_and_locked(db):
    it = set_(db, item(db, TODAY - timedelta(days=3)), hw.SUBMITTED, emailed=True)
    assert not it.emailed_teacher


def test_expired_drops_off_and_completed_drops_off(db):
    expired = item(db, TODAY - timedelta(days=2), "Gone")
    done = item(db, TODAY - timedelta(days=2), "Done")
    item(db, TODAY - timedelta(days=2), "Open")
    set_(db, expired, hw.EXPIRED)
    set_(db, done, hw.COMPLETED, parent=True)
    assert [i.title for i in panel(db).overdue] == ["Open"]


def test_waiting_items_stay_past_the_overdue_window(db):
    old = TODAY - timedelta(days=30)
    blocked = set_(db, item(db, old, "Blocked"), hw.BLOCKED, emailed=True)
    submitted = set_(db, item(db, old, "Submitted"), hw.SUBMITTED)
    item(db, old, "Forgotten")
    expired = set_(db, item(db, old, "Expired"), hw.EXPIRED)
    titles = [i.title for i in panel(db).overdue]
    assert titles == ["Blocked", "Submitted"]
    assert expired.status == hw.EXPIRED and blocked.emailed_teacher and submitted.status


def test_tab_counts_only_items_nobody_has_acted_on(db):
    member_id, _ = student_feed(db)
    set_(db, item(db, TODAY, "Today done"), hw.SUBMITTED)
    item(db, TODAY, "Today open")
    set_(db, item(db, TODAY - timedelta(days=1), "Late blocked"), hw.BLOCKED, emailed=True)
    item(db, TODAY - timedelta(days=1), "Late open")
    (tab,) = [t for t in hw.student_tabs(db, TODAY, overdue_days=7) if t.member.id == member_id]
    assert (tab.due, tab.overdue) == (2, 1)


def test_history_records_who_did_what(db):
    it = item(db, TODAY - timedelta(days=1))
    it = set_(db, it, hw.LOCKED, emailed=True, now=NOW)
    it = set_(db, it, hw.SUBMITTED, now=NOW + timedelta(hours=1))
    it = set_(db, it, None, parent=True, now=NOW + timedelta(hours=2))
    entries = hw.history(db, it)
    assert [(e.label, e.by, e.emailed_teacher) for e in entries] == [
        ("Sent back", "parent", False),
        ("Submitted", "student", False),
        ("Locked", "student", True),
    ]


def test_review_queue_groups_by_student(db):
    submitted = set_(db, item(db, TODAY, "A"), hw.SUBMITTED)
    set_(db, item(db, TODAY - timedelta(days=1), "B"), hw.LOCKED, emailed=True)
    set_(db, item(db, TODAY - timedelta(days=1), "C"), hw.EXPIRED)
    set_(db, item(db, TODAY - timedelta(days=1), "D"), hw.EXPIRED, now=NOW - timedelta(days=20))
    item(db, TODAY, "E")
    ((member, groups),) = hw.review_queue(db, NY, NOW)
    assert member.id == submitted.member_id
    assert {k: [i.title for i in v] for k, v in groups.items()} == {
        "submitted": ["A"], "stuck": ["B"], "expired": ["C"]}
    assert hw.review_count(db) == 2


# ---------- routes ----------

PIN = "2468"


@pytest.fixture
def setup(tmp_path):
    """App with a PIN, a student and a parent screen; returns (parent, kiosk, student id)."""
    with TestClient(create_app(make_settings(tmp_path))) as parent:
        conn = connect(tmp_path / "calendar.db")
        with conn:
            conn.execute("UPDATE members SET is_student = 1 WHERE name = 'Delta'")
        student = conn.execute("SELECT id FROM members WHERE name = 'Delta'").fetchone()[0]
        parent.post("/settings/pin", data={"pin": PIN, "confirm": PIN})
        yield parent, TestClient(parent.app), student


def add(client, student, title, due):
    r = client.post("/homework", data={"title": title, "due_date": due, "member": student})
    return re.findall(r'/homework/(\d+)/(?:toggle|status)"', r.text)[-1]


@time_machine.travel(NOW, tick=False)
def test_overdue_item_opens_status_sheet_with_student_choices(setup):
    _, kiosk, student = setup
    item_id = add(kiosk, student, "Late", "2026-12-10")
    page = kiosk.get(f"/homework?student={student}").text
    assert f'data-load="/homework/{item_id}/status"' in page
    sheet = kiosk.get(f"/homework/{item_id}/status").text
    for value in ("submitted", "blocked", "locked", "expired"):
        assert f'value="{value}"' in sheet
    assert 'value="completed"' not in sheet and "I emailed my teacher" in sheet


@time_machine.travel(NOW, tick=False)
def test_blocked_without_email_keeps_sheet_open_with_message(setup):
    _, kiosk, student = setup
    item_id = add(kiosk, student, "Late", "2026-12-10")
    r = kiosk.post(f"/homework/{item_id}/status", data={"status": "blocked"})
    assert 'id="status-form"' in r.text and "Email your teacher first" in r.text
    assert 'value="blocked" checked' in r.text  # the choice survives the error
    r = kiosk.post(f"/homework/{item_id}/status", data={"status": "blocked", "emailed": "1"})
    assert 'id="homework"' in r.text and "Blocked · teacher emailed" in r.text
    assert "Review <span" in r.text  # waiting count on the Review button


@time_machine.travel(NOW, tick=False)
def test_kiosk_cannot_approve(setup):
    _, kiosk, student = setup
    item_id = add(kiosk, student, "Poster", "2026-12-14")
    kiosk.post(f"/homework/{item_id}/toggle")
    r = kiosk.post(f"/homework/{item_id}/status", data={"status": "completed"})
    assert "Only a parent" in r.text
    r = kiosk.post(f"/homework/{item_id}/review?action=approve", headers=FETCH)
    assert r.status_code == 403 and r.headers["X-Reload"]
    assert "Waiting for review" in kiosk.get(f"/homework?student={student}").text


@time_machine.travel(NOW, tick=False)
def test_review_page_needs_pin_then_returns_there(setup):
    _, kiosk, _ = setup
    r = kiosk.get("/homework/review", follow_redirects=False)
    assert r.headers["location"] == "/parent/unlock?next=/homework/review"
    page = kiosk.get(r.headers["location"]).text
    assert "Homework review is for parents" in page
    assert 'name="next" value="/homework/review"' in page
    r = kiosk.post("/parent/unlock", data={"pin": "0000", "next": "/homework/review"},
                   headers=FETCH)
    assert "Wrong PIN" in r.text and 'name="next" value="/homework/review"' in r.text
    r = kiosk.post("/parent/unlock", data={"pin": PIN, "next": "/homework/review"},
                   headers=FETCH)
    assert r.status_code == 204 and r.headers["X-Location"] == "/homework/review"
    assert "Nothing to review" in kiosk.get("/homework/review").text
    # Already unlocked: the PIN page just passes through.
    r = kiosk.get("/parent/unlock?next=/homework/review", follow_redirects=False)
    assert r.headers["location"] == "/homework/review"


@time_machine.travel(NOW, tick=False)
def test_parent_approves_sends_back_and_expires(setup):
    parent, kiosk, student = setup
    poster = add(kiosk, student, "Poster", "2026-12-14")
    late = add(kiosk, student, "Late lab", "2026-12-10")
    kiosk.post(f"/homework/{poster}/toggle")
    kiosk.post(f"/homework/{late}/status", data={"status": "locked", "emailed": "1"})

    page = parent.get("/homework/review").text
    assert "Waiting for review · 1" in page and "Blocked or locked · 1" in page
    assert "Locked · teacher emailed" in page

    r = parent.post(f"/homework/{poster}/review?action=approve", headers=FETCH)
    assert 'id="review"' in r.text and "Poster" not in r.text
    r = parent.post(f"/homework/{late}/review?action=expire", headers=FETCH)
    assert "Marked expired" in r.text and "Late lab" in r.text
    r = parent.post(f"/homework/{late}/review?action=send_back", headers=FETCH)
    assert "Nothing to review" in r.text

    panel = kiosk.get(f"/homework?student={student}").text
    assert "Late lab" in panel  # back on the overdue list
    sheet = kiosk.get(f"/homework/{late}/status").text
    assert "Sent back · parent" in sheet and "Locked · emailed teacher · student" in sheet
    assert "Poster" in kiosk.get(f"/homework/completed?student={student}").text
    assert parent.post(f"/homework/{late}/review?action=nope").status_code == 422


@time_machine.travel(NOW, tick=False)
def test_completed_sheet_send_back_only_for_parents(setup):
    parent, kiosk, student = setup
    poster = add(kiosk, student, "Poster", "2026-12-14")
    kiosk.post(f"/homework/{poster}/toggle")
    parent.post(f"/homework/{poster}/review?action=approve")
    assert "Send back" not in kiosk.get(f"/homework/completed?student={student}").text
    assert "Send back" in parent.get(f"/homework/completed?student={student}").text
    # The quick check box can't undo a parent's check.
    r = kiosk.post(f"/homework/{poster}/toggle")
    assert 'class="hw-item status-completed done"' in r.text


@pytest.mark.parametrize("raw, expected", [
    ("/homework/review", "/homework/review"),
    ("//evil.example/x", "/settings"),
    ("https://evil.example/", "/settings"),
    ("/\\evil.example", "/settings"),
    ("", "/settings"),
])
def test_unlock_only_returns_to_this_site(raw, expected):
    assert safe_next(raw) == expected


def test_fresh_install_starts_with_no_family(tmp_path):
    settings = make_settings(tmp_path, family_members="")
    with TestClient(create_app(settings)) as c:
        assert "No family members yet" in c.get("/settings").text


# ---------- feeds without parent review ----------

def no_review(db):
    member_id, feed_id = student_feed(db)
    with db:
        db.execute("UPDATE homework_feeds SET needs_review = 0 WHERE id = ?", (feed_id,))
    return member_id, feed_id


def test_without_review_checking_completes_and_can_be_undone(db):
    no_review(db)
    it = item(db, TODAY - timedelta(days=3))  # hand-added: follows the student's feeds
    assert not it.needs_review
    assert hw.allowed_statuses(it, TODAY, parent=False) == (hw.COMPLETED,)
    it = set_(db, it, hw.COMPLETED)
    assert it.done
    assert panel(db).overdue == []
    assert hw.review_count(db) == 0 and hw.review_queue(db, NY, NOW) == []
    it = set_(db, it, None)  # the student can undo their own check
    assert it.status is None
    with pytest.raises(hw.StatusError):
        set_(db, it, hw.BLOCKED, emailed=True)


def test_review_follows_each_feed(db):
    member_id, reviewed_feed = student_feed(db)
    with db:
        quiet_feed = db.execute(
            "INSERT INTO homework_feeds (member_id, name, url, needs_review)"
            " VALUES (?, 'College', 'https://college.example/f.ics', 0)", (member_id,)
        ).lastrowid
        for feed_id, key in ((reviewed_feed, "canvas:a"), (quiet_feed, "canvas:b")):
            db.execute("INSERT INTO homework (member_id, feed_id, item_key, source, title,"
                       " due_date) VALUES (?, ?, ?, 'canvas', ?, '2026-12-14')",
                       (member_id, feed_id, key, key))
    rows = {i.title: i.needs_review for i in panel(db).today}
    assert rows == {"canvas:a": True, "canvas:b": False}
    # Hand-added items stay reviewed while any of the student's feeds is.
    assert item(db, TODAY).needs_review


def test_student_without_feeds_is_reviewed(db):
    alpha = db.execute("SELECT id FROM members WHERE name = 'Alpha'").fetchone()[0]
    item_id = hw.add_manual(db, alpha, "Essay", None, TODAY)
    assert hw.get_item(db, item_id, NY).needs_review


@time_machine.travel(NOW, tick=False)
def test_routes_without_review(setup, tmp_path):
    parent, kiosk, student = setup
    conn = connect(tmp_path / "calendar.db")
    with conn:
        conn.execute("INSERT INTO homework_feeds (member_id, name, url, needs_review)"
                     " VALUES (?, 'College', 'https://college.example/f.ics', 0)", (student,))
    late = add(kiosk, student, "Late lab", "2026-12-10")
    page = kiosk.get(f"/homework?student={student}").text
    assert f'data-post="/homework/{late}/toggle"' in page  # no status sheet
    r = kiosk.post(f"/homework/{late}/toggle")
    assert "Late lab" not in r.text.split('class="hw-columns"')[1]  # done: off the list
    assert "Review <span" not in r.text
    sheet = kiosk.get(f"/homework/completed?student={student}").text
    assert "Late lab" in sheet and f"/homework/{late}/toggle?view=completed" in sheet
    r = kiosk.post(f"/homework/{late}/toggle?view=completed")
    sheet, panel = r.text.split('<div id="homework"')
    assert "Late lab" not in sheet and "Late lab" in panel


def test_settings_feed_review_switch(client, settings, monkeypatch):
    from app.sync import canvas
    from tests.test_feeds import FEED, URL

    monkeypatch.setattr(canvas, "fetch", lambda url, timeout=30: FEED)
    conn = connect(settings.db_path)
    with conn:
        conn.execute("UPDATE members SET is_student = 1 WHERE name = 'Delta'")
    delta = conn.execute("SELECT id FROM members WHERE name = 'Delta'").fetchone()[0]
    r = client.post("/settings/feeds", data={"member": delta, "url": URL})  # box unticked
    assert 'aria-checked="false"' in r.text
    assert conn.execute("SELECT needs_review FROM homework_feeds").fetchone()[0] == 0
    feed_id = re.search(r'action="/settings/feeds/(\d+)/review"', r.text)[1]
    r = client.post(f"/settings/feeds/{feed_id}/review", data={"review": "1"})
    assert "Parent review turned on" in r.text and 'role="switch" aria-checked="true"' in r.text
    assert conn.execute("SELECT needs_review FROM homework_feeds").fetchone()[0] == 1
    client.post(f"/settings/feeds/{feed_id}/review")
    assert conn.execute("SELECT needs_review FROM homework_feeds").fetchone()[0] == 0
    client.post("/settings/feeds", data={"member": delta, "url": URL + "?2", "review": "1"})
    assert [r[0] for r in conn.execute("SELECT needs_review FROM homework_feeds ORDER BY id")
            ] == [0, 1]


def test_turning_review_off_counts_waiting_work_as_done(db):
    member_id, feed_id = student_feed(db)
    with db:
        db.execute("INSERT INTO homework (member_id, feed_id, item_key, source, title, due_date)"
                   " VALUES (?, ?, 'canvas:x', 'canvas', 'Lab', '2026-12-14')",
                   (member_id, feed_id))
    (lab,) = panel(db).today
    set_(db, lab, hw.SUBMITTED)
    assert hw.review_count(db) == 1
    hw.set_feed_review(db, feed_id, False, NOW)
    lab = reload(db, lab)
    assert lab.done and not lab.needs_review and hw.review_count(db) == 0
    assert hw.history(db, lab)[0].by == "parent"
    hw.set_feed_review(db, feed_id, True, NOW)
    assert reload(db, lab).needs_review and reload(db, lab).done


@time_machine.travel(NOW, tick=False)
def test_canvas_items_link_to_the_assignment(setup, tmp_path):
    parent, kiosk, student = setup
    conn = connect(tmp_path / "calendar.db")
    with conn:
        item_id = conn.execute(
            "INSERT INTO homework (member_id, item_key, source, title, url, due_date)"
            " VALUES (?, 'canvas:assignment-1001', 'canvas', 'Bellwork', ?, '2026-12-14')",
            (student, "https://school.example.com/calendar?include_contexts=course_100"
                      "&month=12&year=2026#assignment_1001")).lastrowid
    link = 'href="https://school.example.com/courses/100/assignments/1001"'
    # The student's list and the month view's day sheet link to it too.
    assert link in kiosk.get(f"/homework?student={student}").text
    assert link in kiosk.get(f"/homework/day?student={student}&date=2026-12-14").text
    kiosk.post(f"/homework/{item_id}/toggle")
    page = parent.get("/homework/review").text
    assert link in page and "/calendar?" not in page
    # Hand-added items have no link.
    add(kiosk, student, "Poster", "2026-12-14")
    assert kiosk.get(f"/homework?student={student}").text.count('class="hw-link"') == 1


# ---------- homework month view: the day sheet ----------

def day_rows(html):
    """{title: 'toggle' | 'status'} for each row of the day sheet."""
    return {t: a for a, t in re.findall(
        r'/homework/\d+/(toggle|status)\?view=month[^>]*>.*?class="hw-title">([^<]+)<',
        html, re.S)}


def chip(html, title):
    return re.search(r'class="mhw hw-st-(\w+)">' + re.escape(title) + "<", html).group(1)


@time_machine.travel(NOW, tick=False)
def test_day_sheet_checks_off_and_redraws_the_month(setup):
    _, kiosk, student = setup
    soon = add(kiosk, student, "Poster", "2026-12-18")
    add(kiosk, student, "Old essay", "2026-12-10")
    day = f"/homework/day?student={student}&date=2026-12-18&start=2026-12-01"
    assert day_rows(kiosk.get(day).text) == {"Poster": "toggle"}
    late = kiosk.get(f"/homework/day?student={student}&date=2026-12-10&start=2026-12-01")
    assert day_rows(late.text) == {"Old essay": "status"}  # past due: pick a status

    r = kiosk.post(f"/homework/{soon}/toggle?view=month&start=2026-12-01")
    assert 'id="hw-day-body"' in r.text and 'id="homework"' in r.text
    assert "student-tab" in r.text and 'class="hw-columns"' not in r.text  # month, not List
    assert chip(r.text, "Poster") == "submitted"
    assert "Waiting for review" in r.text.split('id="homework"')[0]  # the day sheet too
    # Submitted can still be un-checked by the student.
    assert day_rows(r.text) == {"Poster": "toggle"}
    r = kiosk.post(f"/homework/{soon}/toggle?view=month&start=2026-12-01")
    assert chip(r.text, "Poster") == "todo"


@time_machine.travel(NOW, tick=False)
def test_day_sheet_status_sheet_returns_to_the_month(setup):
    _, kiosk, student = setup
    late = add(kiosk, student, "Old essay", "2026-12-10")
    sheet = kiosk.get(f"/homework/{late}/status?view=month&start=2026-12-01")
    action = f'action="/homework/{late}/status?view=month&amp;start=2026-12-01"'
    assert action in sheet.text
    assert 'action="/homework/' in kiosk.get(f"/homework/{late}/status").text  # List: as before
    assert "view=month" not in kiosk.get(f"/homework/{late}/status").text

    r = kiosk.post(f"/homework/{late}/status?view=month&start=2026-12-01",
                   data={"status": "blocked", "emailed": "1"})
    assert "December 2026" in r.text and chip(r.text, "Old essay") == "blocked"
    assert "teacher emailed" in r.text
    # A student can't complete it; the sheet comes back with the error and the month query.
    r = kiosk.post(f"/homework/{late}/status?view=month&start=2026-12-01",
                   data={"status": "completed"})
    assert "Only a parent" in r.text and action in r.text


@time_machine.travel(NOW, tick=False)
def test_parent_approves_and_sends_back_from_the_day_sheet(setup):
    parent, kiosk, student = setup
    item = add(kiosk, student, "Poster", "2026-12-18")
    kiosk.post(f"/homework/{item}/toggle")  # submitted
    day = f"/homework/day?student={student}&date=2026-12-18&start=2026-12-01"
    assert day_rows(kiosk.get(day).text) == {"Poster": "toggle"}
    assert day_rows(parent.get(day).text) == {"Poster": "status"}  # parent: always the sheet
    assert "completed" in parent.get(f"/homework/{item}/status?view=month&start=2026-12-01").text

    r = parent.post(f"/homework/{item}/status?view=month&start=2026-12-01",
                    data={"status": "completed"})
    assert chip(r.text, "Poster") == "completed"
    # The student now gets the sheet, which says only a parent can change it.
    assert day_rows(kiosk.get(day).text) == {"Poster": "status"}
    assert "Only a parent can change it" in kiosk.get(f"/homework/{item}/status").text
    r = parent.post(f"/homework/{item}/status?view=month&start=2026-12-01",
                    data={"status": ""})  # send back
    assert chip(r.text, "Poster") == "todo"
