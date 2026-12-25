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
    assert "Homework feed added" in r.text and "Already done?" in r.text
    assert fetched == [URL]
    r = client.get("/settings")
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
    client.post("/settings/feeds", data={"member": delta, "url": URL})
    r = client.get("/settings")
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
    from tests.conftest import student_feed, toggle_done

    charlie, charlie_feed = student_feed(db, "Charlie", url=URL + "?c")
    delta, delta_feed = student_feed(db, "Delta", url=URL + "?d")
    for feed_id in (charlie_feed, delta_feed):
        assert canvas.sync_feed(db, feed_id, canvas.UTC, NOW, lambda _u: FEED)

    item = db.execute("SELECT id FROM homework WHERE member_id = ? AND item_key ="
                      " 'canvas:assignment-1001'", (charlie,)).fetchone()[0]
    toggle_done(db, item, NOW)
    done = dict(db.execute("SELECT member_id, COUNT(*) FROM homework_status GROUP BY member_id"))
    assert done == {charlie: 1}
    assert db.execute("SELECT COUNT(*) FROM homework WHERE item_key = 'canvas:assignment-1001'"
                      ).fetchone()[0] == 2


# ---------- "Already done?" ----------

def ics(*items):
    """A feed with (id, title, 'YYYYMMDD') assignments."""
    events = "".join(
        f"BEGIN:VEVENT\r\nUID:event-assignment-{i}\r\nDTSTART;VALUE=DATE:{day}\r\n"
        f"SUMMARY:{title} [Art - T]\r\nURL:https://school.example.com/calendar#assignment_{i}\r\n"
        "END:VEVENT\r\n" for i, title, day in items)
    return f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\n{events}END:VCALENDAR\r\n".encode()


PAST = ics((1, "Ancient", "20261120"), (2, "Essay", "20261209"), (3, "Poster", "20261211"),
           (4, "Quiz", "20261214"), (5, "Lab", "20261216"))


def tab(settings, delta):
    from app.services import homework as hw

    conn = connect(settings.db_path)
    today = datetime.now(UTC).date()
    [t] = [t for t in hw.student_tabs(conn, today, overdue_days=7) if t.member.id == delta]
    panel = hw.load_panel(conn, delta, today, UTC, overdue_days=7, upcoming_days=7)
    return t.due, [i.title for i in panel.overdue], [c.count for c in panel.catch_up]


def test_new_feed_asks_once_what_was_already_done(client, settings, monkeypatch):
    monkeypatch.setattr(canvas, "fetch", lambda url, timeout=30: PAST)
    with time_machine.travel(NOW, tick=False) as clock:
        delta = make_student(client, settings)
        r = client.post("/settings/feeds", data={"member": delta, "url": URL, "review": "1"})
        # Straight to the list: past due within the Overdue window, all ticked.
        assert "Homework feed added" in r.text
        rows = dict(re.findall(r'name="done" value="(\d+)" checked>.*?hw-title">(\w+)<',
                               r.text, re.S))
        assert list(rows.values()) == ["Poster", "Essay"]
        assert tab(settings, delta) == (1, [], [2])  # only today's quiz counts as due
        page = client.get(f"/homework?student={delta}").text
        assert "2 older assignments" in page and "Nothing overdue" not in page
        assert "Already done? 2 to check" in client.get("/settings").text

        # Work that comes due after the feed was added is overdue as usual.
        clock.shift(24 * 3600)
        assert tab(settings, delta) == (1, ["Quiz"], [2])

        url = re.search(r'action="(/homework/catch-up\?feed=\d+)"', r.text)[1]
        ids = {title: i for i, title in rows.items()}
        r = client.post(url, data={"shown": list(rows), "done": [ids["Poster"]]})
        assert r.url.path == "/homework" and "older assignment" not in r.text
        assert tab(settings, delta) == (2, ["Essay", "Quiz"], [])
        conn = connect(settings.db_path)
        assert [tuple(r) for r in conn.execute(
            "SELECT item_key, status, updated_by FROM homework_status")
        ] == [("canvas:assignment-3", "completed", "parent")]

        # Answered for good: a refresh or a second press doesn't bring it back.
        assert canvas.sync_all(conn, UTC)
        client.post(url, data={"shown": list(rows), "done": list(rows)})
        assert tab(settings, delta) == (2, ["Essay", "Quiz"], [])
        assert "Nothing left to check" in client.get(url).text
        assert client.get("/homework/catch-up?feed=999").status_code == 404


@time_machine.travel(NOW, tick=False)
def test_nothing_done_yet_and_no_past_work(client, settings, monkeypatch):
    delta = make_student(client, settings)
    monkeypatch.setattr(canvas, "fetch", lambda url, timeout=30: ics((9, "Later", "20261220")))
    r = client.post("/settings/feeds", data={"member": delta, "url": URL})
    assert r.url.path == "/settings" and "Homework feed added" in r.text

    monkeypatch.setattr(canvas, "fetch", lambda url, timeout=30: PAST)
    r = client.post("/settings/feeds", data={"member": delta, "url": URL + "?2"})
    url = re.search(r'action="(/homework/catch-up\?feed=\d+)"', r.text)[1]
    client.post(url, data={"shown": re.findall(r'name="shown" value="(\d+)"', r.text)})
    assert tab(settings, delta) == (3, ["Essay", "Poster"], [])  # all unticked


@time_machine.travel(NOW, tick=False)
def test_already_done_list_needs_the_parent_pin(client, settings, monkeypatch):
    monkeypatch.setattr(canvas, "fetch", lambda url, timeout=30: PAST)
    delta = make_student(client, settings)
    r = client.post("/settings/feeds", data={"member": delta, "url": URL})
    url = re.search(r'action="(/homework/catch-up\?feed=\d+)"', r.text)[1]
    client.post("/settings/pin", data={"pin": "2468", "confirm": "2468"})
    client.post("/parent/lock")
    r = client.get(url)
    assert r.url.path == "/parent/unlock" and "Already done?" in r.text and "Essay" not in r.text
    client.post(url, data={"shown": ["1"], "done": ["1"]})
    assert tab(settings, delta)[2] == [2]


def test_feeds_from_before_the_list_are_left_alone(tmp_path):
    from app.db import migrate

    conn = connect(tmp_path / "old.db")
    migrate(conn, until="015")
    with conn:
        conn.execute("INSERT INTO members (id, name, color, is_student) VALUES (1, 'D', 'red', 1)")
        conn.execute("INSERT INTO homework_feeds (member_id, name, url) VALUES (1, 'C', 'x')")
    migrate(conn)
    assert conn.execute("SELECT catch_up_before FROM homework_feeds").fetchone()[0] is None
    conn.close()
