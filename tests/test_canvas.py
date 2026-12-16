from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app.services.homework import load_panel, sync_info
from app.sync.canvas import (
    FeedError,
    item_link,
    parse_feed,
    short_course,
    split_summary,
    sync_feed,
)
from tests.conftest import student_feed, toggle_done

NY = ZoneInfo("America/New_York")
FEED = (Path(__file__).parent / "fixtures" / "canvas_feed.ics").read_bytes()
URL = "https://school.example.com/feeds/calendars/user_SECRETTOKEN123.ics"
NOW = datetime(2026, 12, 14, 17, 0, tzinfo=UTC)  # Mon Dec 14, noon in New York
TODAY = date(2026, 12, 14)


def items_by_key():
    return {i.item_key: i for i in parse_feed(FEED, NY)}


def panel(db, today=TODAY):
    member_id, _ = student_feed(db)
    return load_panel(db, member_id, today, NY, overdue_days=7, upcoming_days=7)


def feed_without(*uids):
    """The fixture with whole VEVENTs removed, as if Canvas dropped them."""
    text = FEED.decode()
    for uid in uids:
        start = text.index(f"UID:{uid}")
        block_start = text.rindex("BEGIN:VEVENT", 0, start)
        block_end = text.index("END:VEVENT\r\n", start) + len("END:VEVENT\r\n")
        text = text[:block_start] + text[block_end:]
    return text.encode()


# ---------- parsing ----------

def test_only_assignments_become_homework():
    keys = set(items_by_key())
    assert "canvas:assignment-1001" in keys
    assert not any("9001" in k for k in keys)  # course calendar event skipped
    assert len(keys) == 6


def test_override_is_keyed_on_assignment_id_not_uid():
    item = items_by_key()["canvas:assignment-1002"]
    assert item.uid == "event-assignment-override-5001"


def test_date_only_items_are_due_end_of_day():
    item = items_by_key()["canvas:assignment-1001"]
    assert item.due_date == date(2026, 12, 14)
    assert item.due_at is None


def test_timed_items_use_local_date():
    # 03:30 UTC Dec 16 is 10:30 PM Dec 15 in New York.
    item = items_by_key()["canvas:assignment-1007"]
    assert item.due_at == datetime(2026, 12, 16, 3, 30, tzinfo=UTC)
    assert item.due_date == date(2026, 12, 15)


def test_summary_unfolded_and_unescaped():
    items = items_by_key()
    assert items["canvas:assignment-1003"].title == "Cells, Plants, and Energy Test Review"
    assert items["canvas:assignment-1002"].course == "Sign Language 1 - Teacher B - p06 - s006"
    assert items["canvas:assignment-1008"].course is None


@pytest.mark.parametrize(
    ("summary", "title", "course"),
    [
        ("Quiz [Geometry - A ]", "Quiz", "Geometry - A"),
        ("No course here", "No course here", None),
        ("Lab [part 2] [Biology]", "Lab [part 2]", "Biology"),
        ("[Biology]", "[Biology]", None),
    ],
)
def test_split_summary(summary, title, course):
    assert split_summary(summary) == (title, course)


def test_short_course():
    assert short_course("Band 1 - Hoey - p03 - s003") == "Band 1"
    assert short_course("Biology 26-27 Hussey") == "Biology 26-27 Hussey"


@pytest.mark.parametrize("url, link", [
    ("https://school.example.com/calendar?include_contexts=course_100&month=12&year=2026"
     "#assignment_1001", "https://school.example.com/courses/100/assignments/1001"),
    # Several contexts, in any order.
    ("https://school.example.com/calendar?include_contexts=user_9,course_200#assignment_7",
     "https://school.example.com/courses/200/assignments/7"),
    # No assignment id: the course's grades.
    ("https://school.example.com/calendar?include_contexts=course_100#calendar_event_5",
     "https://school.example.com/courses/100/grades"),
    ("https://school.example.com/calendar?include_contexts=course_100",
     "https://school.example.com/courses/100/grades"),
    # No course: keep what the feed gave.
    ("https://school.example.com/calendar#assignment_1001",
     "https://school.example.com/calendar#assignment_1001"),
    ("javascript:alert(1)//?include_contexts=course_1", None),
    (None, None),
])
def test_item_link(url, link):
    assert item_link(url) == link


@pytest.mark.parametrize("body", [b"<html>Please log in</html>", b"", b"BEGIN:VCALENDAR\r\nBROKEN"])
def test_bad_feeds_raise(body):
    with pytest.raises(FeedError):
        parse_feed(body, NY)


def test_assignment_and_its_override_dedupe_to_override():
    text = FEED.decode().replace(
        "UID:event-assignment-1003", "UID:event-assignment-override-7003"
    )
    # Add the plain assignment version of 1003 back in after the override.
    uid_at = text.index("UID:event-assignment-override-7003")
    plain = text[text.rindex("BEGIN:VEVENT", 0, uid_at):]
    plain = plain[: plain.index("END:VEVENT") + len("END:VEVENT\r\n")]
    plain = plain.replace("override-7003", "1003").replace("20261216", "20261218")
    text = text.replace("END:VCALENDAR", plain + "END:VCALENDAR")
    items = [i for i in parse_feed(text.encode(), NY) if i.item_key == "canvas:assignment-1003"]
    assert len(items) == 1
    assert items[0].due_date == date(2026, 12, 16)


# ---------- syncing ----------

def sync(db, body=FEED, now=NOW):
    _, feed_id = student_feed(db, url=URL)
    return sync_feed(db, feed_id, NY, now=now, fetcher=lambda _url: body)


def item_id(db, key):
    return db.execute("SELECT id FROM homework WHERE item_key = ?", (key,)).fetchone()[0]


def test_check_marks_survive_refresh(db):
    assert sync(db)
    toggle_done(db, item_id(db, "canvas:assignment-1001"), NOW)
    assert sync(db, now=NOW + timedelta(minutes=30))
    assert [i.done for i in panel(db).today] == [True]


def test_check_marks_survive_uid_change(db):
    sync(db)
    toggle_done(db, item_id(db, "canvas:assignment-1003"), NOW)
    # Teacher adds an override: same assignment, new UID.
    changed = FEED.replace(b"UID:event-assignment-1003", b"UID:event-assignment-override-8888")
    sync(db, changed)
    (_, items), *_ = [g for g in panel(db).upcoming if g[0] == date(2026, 12, 16)]
    assert items[0].done


def test_items_dropped_from_feed_hide_and_come_back_with_state(db):
    sync(db)
    toggle_done(db, item_id(db, "canvas:assignment-1001"), NOW)
    sync(db, feed_without("event-assignment-1001"))
    assert panel(db).today == []
    sync(db)
    assert [i.done for i in panel(db).today] == [True]


def test_due_date_changes_are_picked_up(db):
    sync(db)
    sync(db, FEED.replace(b"DATE:20261214", b"DATE:20261217"))
    assert panel(db).today == []
    assert date(2026, 12, 17) in dict(panel(db).upcoming)


def test_failed_fetch_keeps_last_good_data_and_reports_age(db):
    sync(db)

    def boom(url):
        raise ConnectionError("network down")

    later = NOW + timedelta(hours=2)
    _, feed_id = student_feed(db)
    assert not sync_feed(db, feed_id, NY, now=later, fetcher=boom)
    assert len(panel(db).today) == 1
    info = sync_info(db, student_feed(db)[0], later, 30)
    assert info.warning
    assert info.label == "Couldn't reach Canvas · showing data from 2 h ago"


def test_garbage_response_keeps_last_good_data(db):
    sync(db)
    assert not sync(db, b"<html>Maintenance</html>")
    assert len(panel(db).today) == 1


def test_errors_never_record_the_feed_url(db, caplog):
    def leaky(url):
        raise ValueError(f"unknown url type: {url}")

    _, feed_id = student_feed(db, url=URL)
    sync_feed(db, feed_id, NY, now=NOW, fetcher=leaky)
    error = db.execute("SELECT last_error FROM homework_feeds").fetchone()[0]
    assert "SECRETTOKEN" not in error and "<feed url>" in error
    assert "SECRETTOKEN" not in caplog.text


def test_sync_info_states(db):
    alpha = db.execute("SELECT id FROM members WHERE name = 'Alpha'").fetchone()[0]
    assert sync_info(db, alpha, NOW, 30).label == "No homework feed (add one in Settings)"
    member_id, _ = student_feed(db)
    assert sync_info(db, member_id, NOW, 30).label == "Waiting for first Canvas sync"
    sync(db)
    fresh = sync_info(db, member_id, NOW + timedelta(minutes=5), 30)
    assert (fresh.label, fresh.warning) == ("Updated 5 min ago", False)
    # No successful sync in over two intervals: flag it even without a recorded error.
    assert sync_info(db, member_id, NOW + timedelta(hours=3), 30).warning
