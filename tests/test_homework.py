import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import time_machine

from app.services.homework import (
    add_manual,
    delete_manual,
    load_completed,
    load_panel,
    toggle_done,
)
from app.sync import canvas
from tests.conftest import make_settings

NY = ZoneInfo("America/New_York")
FEED = (Path(__file__).parent / "fixtures" / "canvas_feed.ics").read_bytes()
NOW = datetime(2026, 12, 14, 17, 0, tzinfo=UTC)
TODAY = date(2026, 12, 14)


def load(db, today=TODAY, overdue_days=7):
    canvas.sync_once(db, "https://x.example/feed.ics", NY, now=NOW, fetcher=lambda _u: FEED)
    return load_panel(db, today, NY, overdue_days=overdue_days, upcoming_days=7)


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
    item_id = add_manual(db, "Science poster", "Biology", date(2026, 12, 14))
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
    done = load_completed(db, NY)
    assert [i.id for i in done] == [today.id, overdue.id]
    assert done[0].done_at == NOW + timedelta(minutes=5)


def test_unchecking_from_completed_restores_overdue_item(db):
    item = load(db).overdue[0]
    toggle_done(db, item.id, NOW)
    assert load(db).overdue == []
    toggle_done(db, item.id, NOW)
    assert load_completed(db, NY) == []
    assert [i.id for i in load(db).overdue] == [item.id]


def test_completed_survives_feed_refresh(db):
    item = load(db).today[0]
    toggle_done(db, item.id, NOW)
    load(db)  # syncs the feed again
    assert [i.id for i in load_completed(db, NY)] == [item.id]


# ---------- routes ----------

def test_homework_has_its_own_page(client):
    week = client.get("/week").text
    assert 'id="homework"' not in week and 'href="/homework"' in week
    page = client.get("/homework").text
    assert 'id="homework"' in page and 'aria-current="page"' in page


@time_machine.travel(NOW, tick=False)
def test_tab_badge_counts_open_items_and_updates_on_toggle(client):
    r = client.post("/homework", data={"title": "Poster", "due_date": "2026-12-14"})
    assert '<span class="badge">1 due</span>' in r.text  # tabs come back with the list
    assert '<span class="badge">1 due</span>' in client.get("/week").text
    item_id = re.search(r'data-post="/homework/(\d+)/toggle"', r.text)[1]
    r = client.post(f"/homework/{item_id}/toggle")
    assert 'class="badge' not in r.text
    client.post("/homework", data={"title": "Late", "due_date": "2026-12-10"})
    assert '<span class="badge warn">1 due</span>' in client.get("/week").text


@time_machine.travel(NOW, tick=False)
def test_add_toggle_delete_through_routes(client):
    r = client.post("/homework", data={"title": "  Poster  ", "due_date": "2026-12-14"})
    assert r.status_code == 200 and "Poster" in r.text
    item_id = re.search(r'data-post="/homework/(\d+)/toggle"', r.text)[1]
    r = client.post(f"/homework/{item_id}/toggle")
    assert 'aria-pressed="true"' in r.text
    r = client.post(f"/homework/{item_id}/delete")
    assert "Poster" not in r.text


@time_machine.travel(NOW, tick=False)
def test_completed_routes(client):
    r = client.post("/homework", data={"title": "Poster", "due_date": "2026-12-10"})
    item_id = re.search(r'data-post="/homework/(\d+)/toggle"', r.text)[1]
    client.post(f"/homework/{item_id}/toggle")

    r = client.get("/homework/completed")
    assert 'id="completed"' in r.text and "Poster" in r.text
    assert "checked Mon Dec 14, 12:00 PM" in r.text

    # Un-checking from the sheet returns both fragments: sheet without it, panel with it.
    r = client.post(f"/homework/{item_id}/toggle?view=completed")
    sheet, panel = r.text.split('<div id="homework"')
    assert "Poster" not in sheet and "Nothing checked off yet" in sheet
    assert "Poster" in panel


def test_blank_title_rejected(client):
    r = client.post("/homework", data={"title": "   ", "due_date": "2026-12-14"})
    assert r.status_code == 422


def test_unknown_item_404(client):
    assert client.post("/homework/999/toggle").status_code == 404


@time_machine.travel(NOW, tick=False)
def test_refresh_route_syncs(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import create_app

    monkeypatch.setattr(canvas, "fetch", lambda url, timeout=30: FEED)
    monkeypatch.setattr("app.main.run_periodically", _no_background_job)
    settings = make_settings(tmp_path, canvas_ics_url="https://x.example/feed.ics",
                             homework_member="Delta")
    with TestClient(create_app(settings)) as c:
        r = c.post("/homework/refresh")
    assert "Bellwork 1-1" in r.text
    assert "Delta’s homework" in r.text
    assert "Updated just now" in r.text


async def _no_background_job(*args, **kwargs):
    return None
