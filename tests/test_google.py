from datetime import UTC, date, datetime, timedelta
from urllib.parse import parse_qs, unquote, urlsplit
from zoneinfo import ZoneInfo

import pytest
import time_machine
from fastapi.testclient import TestClient

from app.google import auth
from app.main import create_app
from app.routes.settings import google_status
from app.sync import google
from tests.conftest import make_settings
from tests.fake_google import FAMILY, PARENT, FakeGoogle

NY = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 14, 17, 0, tzinfo=UTC)


@pytest.fixture
def gsettings(tmp_path):
    return make_settings(tmp_path, google_client_id="cid", google_client_secret="secret",
                         seed_sample_data=False)


@pytest.fixture
def fake():
    return FakeGoogle()


@pytest.fixture
def gdb(db, gsettings, fake):
    """A database with a connected account and both calendars listed."""
    auth.exchange_code(db, gsettings, "code", NOW, fake)
    google.refresh_calendar_list(auth.GoogleSession(db, gsettings, fake, NOW), db)
    return db


def member_id(db, name):
    return db.execute("SELECT id FROM members WHERE name = ?", (name,)).fetchone()[0]


def select(db, **cals):
    google.set_selection(db, {cal: (True, member) for cal, member in cals.items()})


def events(db, cal=None):
    sql = "SELECT title, all_day, start_at, end_at, member_id FROM events WHERE source='google'"
    args = ()
    if cal:
        sql += " AND calendar_id = ?"
        args = (cal,)
    return [dict(r) for r in db.execute(sql + " ORDER BY start_at, title", args)]


def titles(db, cal=None):
    return [e["title"] for e in events(db, cal)]


def timed(id, title, start, end, **extra):
    return {"id": id, "summary": title,
            "start": {"dateTime": start, "timeZone": "America/New_York"},
            "end": {"dateTime": end, "timeZone": "America/New_York"}, **extra}


def sync(db, settings, fake, now=NOW):
    return google.sync_all(db, settings, fake, now)


# ---------- OAuth ----------

def test_auth_url_requests_offline_calendar_access(gsettings):
    q = parse_qs(urlsplit(auth.auth_url(gsettings, "st")).query)
    assert q["access_type"] == ["offline"] and q["prompt"] == ["consent"]
    assert q["scope"] == ["https://www.googleapis.com/auth/calendar"]
    assert q["redirect_uri"] == ["http://localhost:8765/auth/google/callback"]
    assert q["state"] == ["st"]


def test_state_is_single_use_and_expires(db):
    s = auth.new_state(db, NOW)
    assert auth.consume_state(db, s, NOW)
    assert not auth.consume_state(db, s, NOW)
    old = auth.new_state(db, NOW)
    assert not auth.consume_state(db, old, NOW + timedelta(minutes=11))
    assert not auth.consume_state(db, "forged", NOW)


def test_calendar_list_and_account_email(gdb):
    rows = gdb.execute("SELECT id, summary, is_primary FROM google_calendars ORDER BY id")
    assert [tuple(r) for r in rows] == [(FAMILY, "Family", 0), (PARENT, "Parent A", 1)]
    assert gdb.execute("SELECT email FROM google_account").fetchone()[0] == PARENT


def test_access_token_refreshes_when_expired(gdb, gsettings, fake):
    later = NOW + timedelta(hours=2)
    token = auth.GoogleSession(gdb, gsettings, fake, later).access_token()
    assert token != "at-1"
    stored = gdb.execute("SELECT access_token FROM google_account").fetchone()[0]
    assert stored == token


def test_revoked_grant_needs_reconnect(gdb, gsettings, fake):
    fake.refresh_ok = False
    later = NOW + timedelta(hours=2)
    with pytest.raises(auth.NeedsReconnect):
        auth.GoogleSession(gdb, gsettings, fake, later).access_token()
    assert not sync(gdb, gsettings, fake, later)
    assert google_status(gdb, gsettings, later) == "Google sign-in needs attention (Settings)"


def test_connect_flow_through_routes(gsettings, fake):
    app = create_app(gsettings)
    app.state.google_transport = fake
    with TestClient(app) as c:
        r = c.get("/auth/google/start", follow_redirects=False)
        state = parse_qs(urlsplit(r.headers["location"]).query)["state"][0]
        r = c.get(f"/auth/google/callback?state={state}&code=abc", follow_redirects=False)
        assert "Connected" in unquote(r.headers["location"])
        page = c.get("/settings").text
        assert "Connected as" in page and PARENT in page and "Family" in page
        # Replaying the callback with the same state is refused.
        r = c.get(f"/auth/google/callback?state={state}&code=abc", follow_redirects=False)
        assert "expired" in unquote(r.headers["location"])


def test_callback_reports_denied_consent(gsettings, fake):
    app = create_app(gsettings)
    app.state.google_transport = fake
    with TestClient(app) as c:
        r = c.get("/auth/google/start", follow_redirects=False)
        state = parse_qs(urlsplit(r.headers["location"]).query)["state"][0]
        r = c.get(f"/auth/google/callback?state={state}&error=access_denied",
                  follow_redirects=False)
        assert "not completed" in unquote(r.headers["location"])
        assert "Connect Google account" in c.get("/settings").text


# ---------- event sync ----------

def test_one_off_timed_and_all_day_events(gdb, gsettings, fake):
    fake.put(PARENT, timed("e1", "Dentist", "2026-12-15T14:15:00-05:00",
                         "2026-12-15T15:00:00-05:00"))
    fake.put(PARENT, {"id": "e2", "summary": "Day off", "start": {"date": "2026-12-18"},
                    "end": {"date": "2026-12-19"}})
    select(gdb, **{PARENT: member_id(gdb, "Alpha")})
    assert sync(gdb, gsettings, fake)
    assert events(gdb) == [
        {"title": "Dentist", "all_day": 0, "start_at": "2026-12-15T19:15:00Z",
         "end_at": "2026-12-15T20:00:00Z", "member_id": member_id(gdb, "Alpha")},
        {"title": "Day off", "all_day": 1, "start_at": "2026-12-18", "end_at": "2026-12-19",
         "member_id": member_id(gdb, "Alpha")},
    ]


def test_unselected_calendars_are_not_fetched(gdb, gsettings, fake):
    fake.put(FAMILY, timed("f1", "Party", "2026-12-19T18:00:00-05:00",
                           "2026-12-19T21:00:00-05:00"))
    select(gdb, **{PARENT: None})
    sync(gdb, gsettings, fake)
    assert titles(gdb) == []
    assert not any(FAMILY in unquote(u) for _, u, _ in fake.calls if "/events" in u)


def test_recurring_series_with_moved_and_cancelled_instances(gdb, gsettings, fake):
    fake.put(FAMILY, timed("s1", "Soccer", "2026-12-01T17:30:00-05:00",
                           "2026-12-01T19:00:00-05:00",
                           recurrence=["RRULE:FREQ=WEEKLY;BYDAY=TU,TH;COUNT=8"]))
    # Thu Dec 10 moved to Fri Dec 11; Tue Dec 15 cancelled.
    fake.put(FAMILY, timed("s1_20261210T223000Z", "Soccer (moved)",
                           "2026-12-11T17:30:00-05:00", "2026-12-11T19:00:00-05:00",
                           recurringEventId="s1",
                           originalStartTime={"dateTime": "2026-12-10T17:30:00-05:00",
                                              "timeZone": "America/New_York"}))
    fake.put(FAMILY, {"id": "s1_20261215T223000Z", "status": "cancelled",
                      "recurringEventId": "s1",
                      "originalStartTime": {"dateTime": "2026-12-15T17:30:00-05:00"}})
    select(gdb, **{FAMILY: None})
    sync(gdb, gsettings, fake)
    starts = [(e["title"], e["start_at"]) for e in events(gdb)]
    assert starts == [
        ("Soccer", "2026-12-01T22:30:00Z"),
        ("Soccer", "2026-12-03T22:30:00Z"),
        ("Soccer", "2026-12-08T22:30:00Z"),
        ("Soccer (moved)", "2026-12-11T22:30:00Z"),
        ("Soccer", "2026-12-17T22:30:00Z"),
        ("Soccer", "2026-12-22T22:30:00Z"),
        ("Soccer", "2026-12-24T22:30:00Z"),
    ]


def test_declined_invitations_are_hidden(gdb, gsettings, fake):
    def att(email, response, **extra):
        return {"email": email, "responseStatus": response, **extra}

    fake.put(PARENT, timed("d1", "Declined by me", "2026-12-15T09:00:00-05:00",
                         "2026-12-15T10:00:00-05:00",
                         attendees=[att("boss@example.com", "accepted"),
                                    att(PARENT.upper(), "declined", self=True)]))
    fake.put(PARENT, timed("d2", "Accepted", "2026-12-15T11:00:00-05:00",
                         "2026-12-15T12:00:00-05:00",
                         attendees=[att(PARENT, "accepted", self=True),
                                    att("x@example.com", "declined")]))
    # On another calendar: the signed-in account declined, or that calendar's owner did.
    fake.put(FAMILY, timed("d3", "Parent A said no", "2026-12-16T09:00:00-05:00",
                           "2026-12-16T10:00:00-05:00", attendees=[att(PARENT, "declined")]))
    fake.put(FAMILY, timed("d4", "Owner said no", "2026-12-16T11:00:00-05:00",
                           "2026-12-16T12:00:00-05:00",
                           attendees=[att(FAMILY, "declined", self=True)]))
    # A declined series, except one occurrence that was accepted.
    fake.put(PARENT, timed("s2", "Weekly sync", "2026-12-01T13:00:00-05:00",
                         "2026-12-01T13:30:00-05:00",
                         recurrence=["RRULE:FREQ=WEEKLY;COUNT=3"],
                         attendees=[att(PARENT, "declined", self=True)]))
    fake.put(PARENT, timed("s2_20261208T180000Z", "Weekly sync", "2026-12-08T13:00:00-05:00",
                         "2026-12-08T13:30:00-05:00", recurringEventId="s2",
                         originalStartTime={"dateTime": "2026-12-08T13:00:00-05:00",
                                            "timeZone": "America/New_York"},
                         attendees=[att(PARENT, "accepted", self=True)]))
    select(gdb, **{PARENT: None, FAMILY: None})
    sync(gdb, gsettings, fake)
    assert [(e["title"], e["start_at"][:10]) for e in events(gdb)] == [
        ("Weekly sync", "2026-12-08"), ("Accepted", "2026-12-15")]

    # Changing a reply later shows the event again.
    fake.put(PARENT, timed("d1", "Declined by me", "2026-12-15T09:00:00-05:00",
                         "2026-12-15T10:00:00-05:00", attendees=[att(PARENT, "accepted")]))
    sync(gdb, gsettings, fake)
    assert "Declined by me" in titles(gdb)


def test_incremental_sync_applies_changes_only(gdb, gsettings, fake):
    fake.put(PARENT, timed("a", "Standup", "2026-12-15T09:00:00-05:00",
                         "2026-12-15T09:30:00-05:00"))
    fake.put(PARENT, timed("b", "Haircut", "2026-12-16T12:00:00-05:00",
                         "2026-12-16T12:30:00-05:00"))
    select(gdb, **{PARENT: None})
    sync(gdb, gsettings, fake)

    fake.put(PARENT, timed("a", "Standup (renamed)", "2026-12-15T09:00:00-05:00",
                         "2026-12-15T09:30:00-05:00"))
    fake.delete(PARENT, "b")
    fake.put(PARENT, timed("c", "Lunch", "2026-12-17T12:00:00-05:00",
                         "2026-12-17T13:00:00-05:00"))
    sync(gdb, gsettings, fake, NOW + timedelta(minutes=5))

    last_events_call = [p for _, u, p in fake.calls if "/events" in u][-1]
    assert "syncToken" in last_events_call and "timeMin" not in last_events_call
    assert titles(gdb) == ["Standup (renamed)", "Lunch"]


def test_deleting_a_series_removes_all_its_occurrences(gdb, gsettings, fake):
    fake.put(PARENT, timed("s", "Yoga", "2026-12-14T06:30:00-05:00",
                         "2026-12-14T07:30:00-05:00", recurrence=["RRULE:FREQ=DAILY;COUNT=5"]))
    fake.put(PARENT, timed("s_20261215T113000Z", "Yoga (late)", "2026-12-15T08:00:00-05:00",
                         "2026-12-15T09:00:00-05:00", recurringEventId="s",
                         originalStartTime={"dateTime": "2026-12-15T06:30:00-05:00"}))
    select(gdb, **{PARENT: None})
    sync(gdb, gsettings, fake)
    assert len(titles(gdb)) == 5
    fake.delete(PARENT, "s")
    sync(gdb, gsettings, fake, NOW + timedelta(minutes=5))
    assert titles(gdb) == []
    assert gdb.execute("SELECT COUNT(*) FROM google_events").fetchone()[0] == 0


def test_expired_sync_token_triggers_full_resync(gdb, gsettings, fake):
    fake.put(PARENT, timed("a", "Standup", "2026-12-15T09:00:00-05:00",
                         "2026-12-15T09:30:00-05:00"))
    select(gdb, **{PARENT: None})
    sync(gdb, gsettings, fake)
    fake.expire_tokens()
    fake.put(PARENT, timed("b", "Lunch", "2026-12-17T12:00:00-05:00",
                         "2026-12-17T13:00:00-05:00"))
    assert sync(gdb, gsettings, fake, NOW + timedelta(minutes=5))
    assert titles(gdb) == ["Standup", "Lunch"]


def test_works_without_sync_tokens(gdb, gsettings, fake):
    fake.issue_sync_tokens = False
    fake.put(PARENT, timed("a", "Standup", "2026-12-15T09:00:00-05:00",
                         "2026-12-15T09:30:00-05:00"))
    select(gdb, **{PARENT: None})
    sync(gdb, gsettings, fake)
    fake.delete(PARENT, "a")
    sync(gdb, gsettings, fake, NOW + timedelta(minutes=5))
    assert titles(gdb) == []


def test_failed_sync_keeps_events_and_reports(gdb, gsettings, fake):
    fake.put(PARENT, timed("a", "Standup", "2026-12-15T09:00:00-05:00",
                         "2026-12-15T09:30:00-05:00"))
    select(gdb, **{PARENT: None})
    sync(gdb, gsettings, fake)
    fake.fail_events = True
    later = NOW + timedelta(minutes=30)
    assert not sync(gdb, gsettings, fake, later)
    assert titles(gdb) == ["Standup"]
    assert google_status(gdb, gsettings, later) == "Google Calendar updated 30 min ago"


def test_changing_person_recolors_and_deselecting_clears(gdb, gsettings, fake):
    fake.put(FAMILY, timed("f", "Party", "2026-12-19T18:00:00-05:00",
                           "2026-12-19T21:00:00-05:00"))
    select(gdb, **{FAMILY: None})
    sync(gdb, gsettings, fake)
    select(gdb, **{FAMILY: member_id(gdb, "Bravo")})
    assert events(gdb)[0]["member_id"] == member_id(gdb, "Bravo")
    google.set_selection(gdb, {FAMILY: (False, None)})
    assert titles(gdb) == []
    # Re-selecting starts with a fresh full sync.
    select(gdb, **{FAMILY: None})
    sync(gdb, gsettings, fake, NOW + timedelta(minutes=5))
    assert titles(gdb) == ["Party"]


def test_events_without_titles_show_as_busy(gdb, gsettings, fake):
    fake.put(PARENT, {"id": "x", "start": {"date": "2026-12-16"}, "end": {"date": "2026-12-17"}})
    select(gdb, **{PARENT: None})
    sync(gdb, gsettings, fake)
    assert titles(gdb) == ["Busy"]


def test_disconnect_forgets_everything(gdb, gsettings, fake):
    fake.put(PARENT, timed("a", "Standup", "2026-12-15T09:00:00-05:00",
                         "2026-12-15T09:30:00-05:00"))
    select(gdb, **{PARENT: None})
    sync(gdb, gsettings, fake)
    auth.disconnect(gdb, fake)
    assert titles(gdb) == []
    assert gdb.execute("SELECT COUNT(*) FROM google_account").fetchone()[0] == 0
    assert any(u == auth.REVOKE_URL for _, u, _ in fake.calls)


@time_machine.travel(NOW, tick=False)
def test_week_view_and_settings_save(gsettings, fake):
    app = create_app(gsettings)
    app.state.google_transport = fake
    fake.put(PARENT, timed("e1", "Dentist", "2026-12-15T14:15:00-05:00",
                         "2026-12-15T15:00:00-05:00"))
    with TestClient(app) as c:
        r = c.get("/auth/google/start", follow_redirects=False)
        state = parse_qs(urlsplit(r.headers["location"]).query)["state"][0]
        c.get(f"/auth/google/callback?state={state}&code=abc")
        # Alpha is member id 1 in the test FAMILY_MEMBERS.
        r = c.post("/settings/calendars",
                   data={"calendar": [PARENT, FAMILY], "show": [PARENT], f"member:{PARENT}": "1",
                         f"member:{FAMILY}": ""},
                   follow_redirects=False)
        assert "Saved and synced" in unquote(r.headers["location"])
        page = c.get("/week").text
        assert "Dentist" in page and "#F28C28" in page  # Alpha's orange
        assert "Synced just now" in c.get("/settings").text


def test_all_day_dates_do_not_shift_with_timezone(gdb, gsettings, fake):
    # All-day events are dates, not instants: no UTC conversion may move them.
    fake.put(PARENT, {"id": "bday", "summary": "Birthday", "start": {"date": "2026-12-20"},
                    "end": {"date": "2026-12-21"}, "recurrence": ["RRULE:FREQ=YEARLY"]})
    select(gdb, **{PARENT: None})
    sync(gdb, gsettings, fake)
    rows = events(gdb)
    assert rows[0]["start_at"] == "2026-12-20" and rows[0]["end_at"] == "2026-12-21"
    assert date.fromisoformat(rows[-1]["start_at"]) <= date(2028, 1, 1)


def test_calendar_that_always_rejects_tokens_falls_back_to_full_syncs(gdb, gsettings, fake):
    fake.reject_tokens_for.add(PARENT)
    fake.put(PARENT, timed("h", "Holiday", "2026-12-25T00:00:00-05:00",
                         "2026-12-25T01:00:00-05:00"))
    select(gdb, **{PARENT: None})
    for i in range(4):
        assert sync(gdb, gsettings, fake, NOW + timedelta(minutes=5 * i))
    event_calls = [p for _, u, p in fake.calls if "/events" in u]
    # full, (token -> 410, full), (token -> 410, full), then full syncs only.
    assert sum("syncToken" in p for p in event_calls) == 2
    assert event_calls[-1].get("syncToken") is None
    assert titles(gdb) == ["Holiday"]


def test_access_log_redacts_oauth_query():
    import logging

    from app.main import _RedactAuthQueries

    rec = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, "%s - %s %s", (
        "127.0.0.1", "GET", "/auth/google/callback?code=SECRET&state=x", "1.1", 303), None)
    _RedactAuthQueries().filter(rec)
    assert "SECRET" not in str(rec.args)
    assert rec.args[2] == "/auth/google/callback?<redacted>"
