import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
import time_machine

from app.db import connect
from app.sync import canvas

FEED = (Path(__file__).parent / "fixtures" / "canvas_feed.ics").read_bytes()
URL = "https://school.example.com/feeds/calendars/user_SECRETTOKEN123.ics"
NOW = datetime(2026, 12, 14, 17, 0, tzinfo=UTC)


@pytest.fixture
def fetched(monkeypatch):
    """Canvas downloads return the fixture feed; the list records which URLs were fetched."""
    urls = []

    def fake(url, timeout=30):
        urls.append(url)
        return FEED

    monkeypatch.setattr(canvas, "fetch", fake)
    return urls


def member_id(settings, name):
    conn = connect(settings.db_path)
    return conn.execute("SELECT id FROM members WHERE name = ?", (name,)).fetchone()[0]


def make_student(client, settings, name="Delta"):
    mid = member_id(settings, name)
    color = connect(settings.db_path).execute("SELECT color FROM members WHERE id = ?",
                                              (mid,)).fetchone()[0]
    client.post(f"/settings/members/{mid}", data={"name": name, "color": color, "student": "1"})
    return mid


@time_machine.travel(NOW, tick=False)
def test_add_feed_for_a_student_fills_their_tab(client, settings, fetched):
    delta = make_student(client, settings)
    r = client.post("/settings/feeds", data={"member": delta, "name": "", "url": URL})
    assert "Homework feed added" in r.text
    assert fetched == [URL]
    # The link is a secret: Settings shows only where it points.
    assert "SECRETTOKEN" not in r.text and "Link · school.example.com" in r.text
    count = len(canvas.parse_feed(FEED, canvas.UTC))
    assert f"{count} assignments · updated just now" in r.text
    page = client.get(f"/homework?student={delta}").text
    assert "Bellwork 1-1" in page


def test_webcal_links_are_accepted(client, settings, fetched):
    delta = make_student(client, settings)
    client.post("/settings/feeds", data={"member": delta, "url": URL.replace("https", "webcal")})
    assert fetched == [URL]


def test_feed_must_belong_to_a_student(client, settings, fetched):
    alpha = member_id(settings, "Alpha")
    r = client.post("/settings/feeds", data={"member": alpha, "url": URL})
    assert "Pick which student" in r.text and fetched == []


def test_settings_says_to_mark_a_student_first(client):
    assert "Mark someone as a <strong>Student</strong>" in client.get("/settings").text


@pytest.mark.parametrize("url, error", [
    ("ftp://x.example/feed.ics", "starting with https://"),
    ("not a link", "starting with https://"),
])
def test_bad_links_are_rejected(client, settings, fetched, url, error):
    delta = make_student(client, settings)
    r = client.post("/settings/feeds", data={"member": delta, "url": url})
    assert error in r.text and fetched == []


def test_link_that_isnt_a_feed_is_rejected(client, settings, monkeypatch):
    monkeypatch.setattr(canvas, "fetch", lambda url, timeout=30: b"<html>Log in</html>")
    delta = make_student(client, settings)
    r = client.post("/settings/feeds", data={"member": delta, "url": URL})
    assert "didn" in r.text and "calendar feed" in r.text
    feeds = connect(settings.db_path).execute("SELECT COUNT(*) FROM homework_feeds").fetchone()
    assert feeds[0] == 0


def test_download_errors_never_show_the_link(client, settings, monkeypatch):
    def boom(url, timeout=30):
        raise OSError(f"failed to open {url}")

    monkeypatch.setattr(canvas, "fetch", boom)
    delta = make_student(client, settings)
    r = client.post("/settings/feeds", data={"member": delta, "url": URL})
    assert "Couldn" in r.text and "SECRETTOKEN" not in r.text


@time_machine.travel(NOW, tick=False)
def test_refresh_and_remove_feed(client, settings, fetched):
    delta = make_student(client, settings)
    r = client.post("/settings/feeds", data={"member": delta, "url": URL})
    feed_id = re.search(r'action="/settings/feeds/(\d+)/refresh"', r.text)[1]
    assert "Updated" in client.post(f"/settings/feeds/{feed_id}/refresh").text
    assert len(fetched) == 2
    r = client.post(f"/settings/feeds/{feed_id}/delete")
    assert "Homework feed removed" in r.text
    assert "Bellwork" not in client.get(f"/homework?student={delta}").text
    assert client.post(f"/settings/feeds/{feed_id}/refresh").status_code == 404


@time_machine.travel(NOW, tick=False)
def test_removing_a_student_removes_their_feed_and_homework(client, settings, fetched):
    delta = make_student(client, settings)
    client.post("/settings/feeds", data={"member": delta, "url": URL})
    client.post(f"/settings/members/{delta}/delete")
    conn = connect(settings.db_path)
    assert conn.execute("SELECT COUNT(*) FROM homework_feeds").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM homework").fetchone()[0] == 0


@time_machine.travel(NOW, tick=False)
def test_two_students_in_the_same_class_keep_separate_check_marks(db):
    """The same Canvas assignment in two students' feeds is two items."""
    from tests.conftest import student_feed

    charlie, charlie_feed = student_feed(db, "Charlie", url=URL + "?c")
    delta, delta_feed = student_feed(db, "Delta", url=URL + "?d")
    for feed_id in (charlie_feed, delta_feed):
        assert canvas.sync_feed(db, feed_id, canvas.UTC, NOW, lambda _u: FEED)
    from app.services import homework as hw

    item = db.execute("SELECT id FROM homework WHERE member_id = ? AND item_key ="
                      " 'canvas:assignment-1001'", (charlie,)).fetchone()[0]
    hw.toggle_done(db, item, NOW)
    done = dict(db.execute("SELECT member_id, COUNT(*) FROM homework_done GROUP BY member_id"))
    assert done == {charlie: 1}
    assert db.execute("SELECT COUNT(*) FROM homework WHERE item_key = 'canvas:assignment-1001'"
                      ).fetchone()[0] == 2
