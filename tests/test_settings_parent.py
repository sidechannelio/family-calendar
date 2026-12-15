import re
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app import cli
from app.db import connect, migrate, seed_members
from app.main import create_app
from app.services import members as people
from app.services import parent, prefs
from tests.conftest import make_settings

FETCH = {"X-Requested-With": "fetch"}


def set_pin(client, pin="2468"):
    r = client.post("/settings/pin", data={"pin": pin, "confirm": pin}, follow_redirects=False)
    assert r.status_code == 303
    return r


# ---------- PIN hashing and sessions ----------

def test_pin_hash_round_trip():
    stored = parent.hash_pin("1234")
    assert "1234" not in stored
    assert parent.verify_pin("1234", stored)
    assert not parent.verify_pin("1235", stored)
    assert not parent.verify_pin("1234", "garbage")
    assert parent.hash_pin("1234") != stored  # salted


@pytest.mark.parametrize("pin", ["123", "123456789", "12a4", ""])
def test_pin_must_be_4_to_8_digits(db, pin):
    with pytest.raises(parent.PinError):
        parent.set_pin(db, pin)


def test_pin_confirmation_must_match(db):
    with pytest.raises(parent.PinError, match="match"):
        parent.set_pin(db, "1234", "4321")


def test_sessions_expire_when_idle_and_extend_on_use(db):
    parent.set_pin(db, "1234")
    sessions = parent.ParentSessions()
    t0 = datetime(2026, 12, 15, 12, tzinfo=UTC)
    idle = timedelta(minutes=5)
    token = sessions.unlock(db, "1234", idle, t0)
    assert sessions.check(token, idle, t0 + timedelta(minutes=4))
    assert sessions.check(token, idle, t0 + timedelta(minutes=8))  # extended at minute 4
    assert not sessions.check(token, idle, t0 + timedelta(minutes=14))
    assert not sessions.check(token, idle, t0 + timedelta(minutes=1))  # gone for good
    assert not sessions.check("forged", idle, t0)
    assert not sessions.check(None, idle, t0)


def test_wrong_pins_lock_out_for_a_minute(db):
    parent.set_pin(db, "1234")
    sessions = parent.ParentSessions()
    t0 = datetime(2026, 12, 15, 12, tzinfo=UTC)
    idle = timedelta(minutes=5)
    for _ in range(parent.MAX_FAILURES - 1):
        with pytest.raises(parent.PinError, match="Wrong PIN"):
            sessions.unlock(db, "0000", idle, t0)
    with pytest.raises(parent.PinError, match="Too many"):
        sessions.unlock(db, "0000", idle, t0)
    with pytest.raises(parent.PinError, match="Too many"):
        sessions.unlock(db, "1234", idle, t0 + timedelta(seconds=30))  # even the right one
    assert sessions.unlock(db, "1234", idle, t0 + timedelta(seconds=61))


# ---------- Parent mode over HTTP ----------

def test_without_a_pin_settings_are_open_with_a_warning(client):
    r = client.get("/settings")
    assert 'id="members"' in r.text and "No PIN yet" in r.text
    assert 'data-open="pin-sheet"' not in client.get("/week").text  # no lock button yet


def test_setting_a_pin_keeps_this_screen_unlocked_and_locks_others(client, settings):
    set_pin(client)
    assert client.cookies.get(parent.COOKIE)
    assert 'id="members"' in client.get("/settings").text
    assert "Lock parent mode" in client.get("/week").text

    other = TestClient(client.app)
    r = other.get("/settings")
    assert 'id="pin-form"' in r.text and 'id="members"' not in r.text
    assert 'data-open="pin-sheet"' in other.get("/week").text
    # Every parent-only action is refused without the PIN.
    for path, data in [("/settings/members", {"name": "Eve", "color": "green"}),
                       ("/settings/options", {"ics_refresh_minutes": "60"}),
                       ("/settings/pin/clear", {}),
                       ("/settings/google/sync", {})]:
        r = other.post(path, data=data, follow_redirects=False)
        assert r.status_code == 303, path
        assert r.headers["location"] == "/parent/unlock?next=/settings", path
    r = other.post("/settings/members", data={"name": "Eve"}, headers=FETCH)
    assert r.status_code == 403 and r.headers["X-Reload"]
    r = other.get("/auth/google/start", follow_redirects=False)
    assert r.headers["location"] == "/parent/unlock?next=/auth/google/start"
    assert "Eve" not in [m.name for m in people.list_all(connect(settings.db_path))]


def test_unlock_with_pin_then_lock(client):
    set_pin(client)
    kiosk = TestClient(client.app)
    r = kiosk.post("/parent/unlock", data={"pin": "1111"}, headers=FETCH)
    assert r.status_code == 200 and "Wrong PIN" in r.text and 'id="pin-form"' in r.text
    r = kiosk.post("/parent/unlock", data={"pin": "2468"}, headers=FETCH)
    assert r.status_code == 204 and r.headers["X-Reload"]
    assert 'id="members"' in kiosk.get("/settings").text

    r = kiosk.post("/parent/lock", headers=FETCH)
    assert r.status_code == 204 and r.headers["X-Reload"]
    assert 'id="pin-form"' in kiosk.get("/settings").text


def test_parent_cookie_is_http_only(client):
    r = set_pin(client)
    cookie = r.headers["set-cookie"]
    assert "HttpOnly" in cookie and "samesite=lax" in cookie.lower()


def test_changing_the_pin_signs_out_other_screens(client):
    set_pin(client)
    kiosk = TestClient(client.app)
    kiosk.post("/parent/unlock", data={"pin": "2468"})
    set_pin(client, "13579")
    assert 'id="pin-form"' in kiosk.get("/settings").text
    assert 'id="members"' in client.get("/settings").text


def test_removing_the_pin_opens_settings_again(client):
    set_pin(client)
    client.post("/settings/pin/clear")
    assert 'id="members"' in TestClient(client.app).get("/settings").text


def test_cli_clears_and_sets_the_pin(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    conn = connect(tmp_path / "calendar.db")
    migrate(conn)
    parent.set_pin(conn, "1234")
    assert cli.main(["clear-pin"]) == 0
    assert parent.pin_hash(conn) is None
    answers = iter(["8642", "8642"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": next(answers))
    assert cli.main(["set-pin"]) == 0
    assert parent.verify_pin("8642", parent.pin_hash(conn))
    assert cli.main([]) == 2


# ---------- Family members ----------

def member_names(client):
    return re.findall(r'name="name" value="([^"]+)"', client.get("/settings").text)


def test_add_rename_recolor_and_flag_student(client, settings):
    r = client.post("/settings/members", data={"name": "  Echo  ", "color": "#00aa00",
                                               "student": "1"}, follow_redirects=False)
    assert "at=members" in r.headers["location"]
    conn = connect(settings.db_path)
    echo = next(m for m in people.list_all(conn) if m.name == "Echo")
    assert echo.color == "#00AA00" and echo.is_student
    client.post(f"/settings/members/{echo.id}", data={"name": "Foxtrot", "color": "purple"})
    fox = next(m for m in people.list_all(conn) if m.id == echo.id)
    assert (fox.name, fox.color, fox.is_student) == ("Foxtrot", "#8E44AD", False)
    assert "Foxtrot" in client.get("/week").text  # legend uses the new name


def test_member_validation(client, settings):
    for data, error in [({"name": "", "color": "red"}, "Enter a name"),
                        ({"name": "alpha", "color": "red"}, "already someone"),
                        ({"name": "Zed", "color": "plaid"}, "Pick a color")]:
        r = client.post("/settings/members", data=data)
        assert error in r.text, data
    r = client.post("/settings/members/999", data={"name": "X", "color": "red"})
    assert r.status_code == 404


def test_reorder_members(client):
    assert member_names(client) == ["Alpha", "Bravo", "Charlie", "Delta"]
    ids = re.findall(r'action="/settings/members/(\d+)/move"', client.get("/settings").text)[::2]
    client.post(f"/settings/members/{ids[2]}/move", data={"step": "-1"})
    assert member_names(client) == ["Alpha", "Charlie", "Bravo", "Delta"]
    client.post(f"/settings/members/{ids[0]}/move", data={"step": "-1"})  # already first
    assert member_names(client) == ["Alpha", "Charlie", "Bravo", "Delta"]


def test_removing_a_member_moves_their_events_to_family(client, settings):
    conn = connect(settings.db_path)
    alpha = next(m for m in people.list_all(conn) if m.name == "Alpha")
    before = conn.execute("SELECT COUNT(*) FROM events WHERE member_id = ?",
                          (alpha.id,)).fetchone()[0]
    assert before > 0  # sample events
    client.post(f"/settings/members/{alpha.id}/delete")
    assert "Alpha" not in member_names(client)
    family = conn.execute("SELECT COUNT(*) FROM events WHERE member_id IS NULL").fetchone()[0]
    assert family >= before


def test_env_members_seed_only_once(tmp_path):
    settings = make_settings(tmp_path, homework_member="Delta")
    with TestClient(create_app(settings)) as c:
        ids = re.findall(r'action="/settings/members/(\d+)/delete"', c.get("/settings").text)
        for member_id in ids:
            c.post(f"/settings/members/{member_id}/delete")
    with TestClient(create_app(settings)) as c:
        assert member_names(c) == []  # removing everyone sticks across restarts


def test_homework_member_is_flagged_as_student(tmp_path):
    conn = connect(tmp_path / "calendar.db")
    migrate(conn)
    settings = make_settings(tmp_path)
    assert seed_members(conn, settings.members, "Delta")
    assert [m.name for m in people.list_all(conn) if m.is_student] == ["Delta"]
    assert not seed_members(conn, settings.members, "Delta")


def test_existing_members_are_kept_and_not_overwritten_by_env(tmp_path):
    with TestClient(create_app(make_settings(tmp_path))) as c:
        conn = connect(tmp_path / "calendar.db")
        alpha = next(m for m in people.list_all(conn) if m.name == "Alpha")
        c.post(f"/settings/members/{alpha.id}", data={"name": "Alpha", "color": "teal"})
    with TestClient(create_app(make_settings(tmp_path))) as c:
        assert next(m for m in people.list_all(conn) if m.name == "Alpha").color == "#16A3A3"


# ---------- Options ----------

def test_saving_options_applies_now_and_after_restart(tmp_path):
    with TestClient(create_app(make_settings(tmp_path))) as c:
        r = c.post("/settings/options", data={"section": "sync", "ics_refresh_minutes": "45",
                                              "homework_overdue_days": "10"},
                   follow_redirects=False)
        assert "msg=Saved" in r.headers["location"]
        assert c.app.state.settings.ics_refresh_minutes == 45
        assert c.app.state.settings.homework_overdue_days == 10
        assert c.app.state.base_settings.ics_refresh_minutes == 30  # .env value untouched
        assert "every 45 minutes" in c.get("/settings").text
    with TestClient(create_app(make_settings(tmp_path))) as c:
        assert c.app.state.settings.ics_refresh_minutes == 45


def test_invalid_options_are_rejected(client):
    r = client.post("/settings/options", data={"section": "sync", "ics_refresh_minutes": "1"})
    assert "Check .ics links every" in r.text and "greater than or equal to 5" in r.text
    r = client.post("/settings/options", data={"section": "sync", "google_refresh_minutes": "x"})
    assert "Check Google every" in r.text
    assert client.app.state.settings.ics_refresh_minutes == 30
    # Keys that aren't Settings-page options are ignored.
    client.post("/settings/options", data={"data_dir": "/etc", "app_timezone": "UTC"})
    assert client.app.state.settings.app_timezone == "America/New_York"


def test_google_client_from_settings_and_secret_is_write_only(client):
    assert not client.app.state.settings.google_configured
    client.post("/settings/options", data={"section": "google", "google_client_id": "cid.apps",
                                           "google_client_secret": "s3cret-value"})
    assert client.app.state.settings.google_configured
    page = client.get("/settings").text
    assert "s3cret-value" not in page and "Saved (hidden)" in page and "cid.apps" in page
    # A blank secret keeps the saved one.
    client.post("/settings/options", data={"google_client_id": "cid2", "google_client_secret": ""})
    assert client.app.state.settings.google_client_secret.get_secret_value() == "s3cret-value"
    r = client.get("/auth/google/start", follow_redirects=False)
    assert r.headers["location"].startswith("https://accounts.google.com/")
    assert "client_id=cid2" in r.headers["location"]


def test_stored_option_that_no_longer_validates_falls_back(db, settings):
    with db:
        db.execute("INSERT INTO app_settings (key, value) VALUES ('ics_refresh_minutes', '2')")
    assert prefs.load(db, settings).ics_refresh_minutes == 30
