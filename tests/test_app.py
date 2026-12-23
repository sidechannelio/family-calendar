import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import parse_members
from app.db import connect
from app.main import create_app
from tests.conftest import make_settings


def test_healthz(client):
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "db": "ok"}


def test_root_redirects_to_week(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 307
    assert r.headers["location"] == "/week"


def test_week_renders_members_and_sample_events(client):
    r = client.get("/week")
    assert r.status_code == 200
    for text in ("Alpha", "Delta", "Soccer practice", "Homework"):
        assert text in r.text
    assert r.text.count('<section class="day') == 7


def test_week_start_is_normalized_to_sunday(client):
    r = client.get("/week?start=2026-12-16")  # a Wednesday
    assert "Dec 13 – 19, 2026" in r.text
    assert "start=2026-12-06" in r.text and "start=2026-12-20" in r.text


def test_bad_start_is_rejected(client):
    assert client.get("/week?start=not-a-date").status_code == 422


def test_api_docs_are_disabled(client):
    assert client.get("/docs").status_code == 404


def test_turning_off_sample_data_removes_it(tmp_path):
    with TestClient(create_app(make_settings(tmp_path))):
        pass
    with TestClient(create_app(make_settings(tmp_path, seed_sample_data=False))) as c:
        assert "Soccer practice" not in c.get("/week").text
    conn = connect(tmp_path / "calendar.db")
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0


def test_migrations_are_idempotent(tmp_path):
    for _ in range(2):
        with TestClient(create_app(make_settings(tmp_path))):
            pass


def test_parse_members():
    members = parse_members("Pat:orange, Sam:#3366ff ,")
    assert [(m.name, m.color) for m in members] == [("Pat", "#F28C28"), ("Sam", "#3366FF")]


@pytest.mark.parametrize("raw", ["Pat", "Pat:mauve", ":red"])
def test_parse_members_rejects_bad_entries(raw):
    with pytest.raises(ValueError):
        parse_members(raw)


def test_favicon(client):
    r = client.get("/favicon.ico")
    assert r.status_code == 200 and r.headers["content-type"] == "image/x-icon"
    assert client.get("/static/img/family_calendar.png").status_code == 200
    assert "family_calendar.png" in client.get("/week").text


def test_css_and_js_links_carry_a_version(client):
    page = client.get("/week").text
    assert re.search(r"/static/app\.css\?v=\d+", page)
    assert re.search(r"/static/app\.js\?v=\d+", page)


def test_no_template_puts_a_confirmation_in_inline_script():
    """A name with an apostrophe would break the script, and the form would go through
    without asking. Forms use data-confirm (app.js) instead."""
    templates = Path(__file__).parent.parent / "app" / "templates"
    bad = [p.name for p in templates.rglob("*.html") if "confirm(" in p.read_text()]
    assert bad == []
