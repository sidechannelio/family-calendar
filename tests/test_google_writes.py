import re
from datetime import date, time, timedelta
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
import time_machine
from fastapi.testclient import TestClient

from app.google import auth, writes
from app.main import create_app
from app.models import ink_for
from app.sync import google
from tests.fake_google import FAMILY, PARENT, FakeGoogle
from tests.test_google import NOW, member_id, select, sync, timed


@pytest.fixture
def gsettings(tmp_path):
    from tests.conftest import make_settings
    return make_settings(tmp_path, google_client_id="cid", google_client_secret="secret",
                         seed_sample_data=False)


@pytest.fixture
def fake():
    return FakeGoogle()


@pytest.fixture
def gdb(db, gsettings, fake):
    auth.exchange_code(db, gsettings, "code", NOW, fake)
    google.refresh_calendar_list(auth.GoogleSession(db, gsettings, fake, NOW), db)
    select(db, **{FAMILY: None, PARENT: member_id(db, "Alpha")})
    return db


def ev(db, title):
    return db.execute("SELECT * FROM events WHERE title = ? ORDER BY start_at", (title,)
                      ).fetchone()


def all_rows(db, title=None):
    sql = "SELECT title, start_at, end_at, color FROM events WHERE source = 'google'"
    if title:
        return [dict(r) for r in db.execute(sql + " AND title = ? ORDER BY start_at", (title,))]
    return [dict(r) for r in db.execute(sql + " ORDER BY start_at")]


def writes_to(fake):
    return [(m, unquote(u).rsplit("/events", 1)[1]) for m, u, _ in fake.calls
            if m in ("POST", "PATCH", "DELETE") and "/events" in u]


def soccer_series(fake):
    fake.put(FAMILY, timed("s1", "Soccer", "2026-12-14T17:30:00-05:00",
                           "2026-12-14T19:00:00-05:00",
                           recurrence=["RRULE:FREQ=WEEKLY;BYDAY=MO;COUNT=3"]))


def inp(**kw):
    base = dict(title="Dentist", all_day=False, start_date=date(2026, 12, 15),
                end_date=date(2026, 12, 15), start_time=time(14, 15), end_time=time(15))
    return writes.EventInput(**{**base, **kw})


# ---------- colors ----------

def test_event_color_beats_person_and_calendar_colors(gdb, gsettings, fake):
    fake.put(PARENT, timed("a", "Colored", "2026-12-15T09:00:00-05:00",
                         "2026-12-15T10:00:00-05:00", colorId="5"))
    fake.put(PARENT, timed("b", "Plain", "2026-12-15T11:00:00-05:00", "2026-12-15T12:00:00-05:00"))
    fake.put(FAMILY, timed("c", "Shared", "2026-12-15T13:00:00-05:00",
                           "2026-12-15T14:00:00-05:00"))
    sync(gdb, gsettings, fake)
    colors = {r["title"]: r["color"] for r in all_rows(gdb)}
    assert colors["Colored"] == "#F6BF26"  # Google "Banana", overrides Alpha's orange
    assert colors["Plain"] is None         # falls back to the person's color at display time
    assert colors["Shared"] == "#16A3A3"   # unassigned calendar: the Google calendar color


def test_recurring_occurrences_inherit_series_color_and_exceptions_keep_their_own(
        gdb, gsettings, fake):
    soccer_series(fake)
    fake.put(FAMILY, timed("s1_20261221T223000Z", "Soccer", "2026-12-21T17:30:00-05:00",
                           "2026-12-21T19:00:00-05:00", recurringEventId="s1", colorId="11",
                           originalStartTime={"dateTime": "2026-12-21T22:30:00Z"}))
    events = fake.events[FAMILY]
    events["s1"] = (events["s1"][0], {**events["s1"][1], "colorId": "2"})
    sync(gdb, gsettings, fake)
    assert [r["color"] for r in all_rows(gdb, "Soccer")] == ["#33B679", "#D50000", "#33B679"]


def test_text_stays_readable_on_light_colors():
    assert ink_for("#F6BF26") == "#1F2328"  # Banana: dark text
    assert ink_for("#3F51B5") == "#FFFFFF"  # Blueberry: white text


# ---------- create ----------

def test_create_timed_event_with_color(gdb, gsettings, fake):
    writes.create(gdb, gsettings, fake, FAMILY, inp(color_id="7", location="Main St"), NOW)
    (method, _), = writes_to(fake)
    assert method == "POST"
    _, item = next(iter(fake.events[FAMILY].values()))
    assert item["start"] == {"dateTime": "2026-12-15T14:15:00-05:00",
                             "timeZone": "America/New_York"}
    assert all_rows(gdb) == [{"title": "Dentist", "start_at": "2026-12-15T19:15:00Z",
                              "end_at": "2026-12-15T20:00:00Z", "color": "#039BE5"}]


def test_create_all_day_uses_exclusive_end_date(gdb, gsettings, fake):
    writes.create(gdb, gsettings, fake, FAMILY,
                  inp(title="Trip", all_day=True, end_date=date(2026, 12, 17)), NOW)
    _, item = next(iter(fake.events[FAMILY].values()))
    assert item["start"] == {"date": "2026-12-15"} and item["end"] == {"date": "2026-12-18"}
    assert "colorId" not in item
    row = all_rows(gdb)[0]
    assert (row["start_at"], row["end_at"]) == ("2026-12-15", "2026-12-18")


@pytest.mark.parametrize(("change", "message"), [
    ({"title": "  "}, "title"),
    ({"end_time": time(14)}, "end after"),
    ({"all_day": True, "end_date": date(2026, 12, 14)}, "before the start"),
    ({"color_id": "99"}, "color"),
])
def test_invalid_input_never_reaches_google(gdb, gsettings, fake, change, message):
    with pytest.raises(writes.WriteError, match=message):
        writes.create(gdb, gsettings, fake, FAMILY, inp(**change), NOW)
    assert writes_to(fake) == []


def test_read_only_calendar_is_refused(gdb, gsettings, fake):
    gdb.execute("UPDATE google_calendars SET access_role = 'reader' WHERE id = ?", (FAMILY,))
    with pytest.raises(writes.WriteError, match="read-only"):
        writes.create(gdb, gsettings, fake, FAMILY, inp(), NOW)


def test_google_refusal_is_reported(gdb, gsettings, fake):
    fake.read_only.add(FAMILY)
    with pytest.raises(writes.WriteError, match="permission"):
        writes.create(gdb, gsettings, fake, FAMILY, inp(), NOW)


# ---------- edit / delete one-off ----------

def test_edit_one_off_event(gdb, gsettings, fake):
    fake.put(FAMILY, timed("e1", "Dentist", "2026-12-15T14:15:00-05:00",
                           "2026-12-15T15:00:00-05:00", colorId="4"))
    sync(gdb, gsettings, fake)
    writes.update(gdb, gsettings, fake, ev(gdb, "Dentist"),
                  inp(title="Dentist (moved)", start_time=time(16), end_time=time(17)), now=NOW)
    assert writes_to(fake) == [("PATCH", "/e1")]
    assert all_rows(gdb) == [{"title": "Dentist (moved)", "start_at": "2026-12-15T21:00:00Z",
                              "end_at": "2026-12-15T22:00:00Z", "color": "#16A3A3"}]


def test_delete_one_off_event(gdb, gsettings, fake):
    fake.put(FAMILY, timed("e1", "Dentist", "2026-12-15T14:15:00-05:00",
                           "2026-12-15T15:00:00-05:00"))
    sync(gdb, gsettings, fake)
    writes.delete(gdb, gsettings, fake, ev(gdb, "Dentist"), now=NOW)
    assert writes_to(fake) == [("DELETE", "/e1")] and all_rows(gdb) == []


def test_deleting_something_already_gone_is_fine(gdb, gsettings, fake):
    fake.put(FAMILY, timed("e1", "Dentist", "2026-12-15T14:15:00-05:00",
                           "2026-12-15T15:00:00-05:00"))
    sync(gdb, gsettings, fake)
    row = ev(gdb, "Dentist")
    del fake.events[FAMILY]["e1"]
    writes.delete(gdb, gsettings, fake, row, now=NOW)


# ---------- recurring: one occurrence by default ----------

def test_editing_one_occurrence_leaves_the_series_alone(gdb, gsettings, fake):
    soccer_series(fake)
    sync(gdb, gsettings, fake)
    second = gdb.execute("SELECT * FROM events WHERE title = 'Soccer' ORDER BY start_at"
                         " LIMIT 1 OFFSET 1").fetchone()
    writes.update(gdb, gsettings, fake, second,
                  inp(title="Soccer (field 3)", start_date=date(2026, 12, 21),
                      end_date=date(2026, 12, 21), start_time=time(18), end_time=time(19, 30)),
                  now=NOW)
    assert writes_to(fake) == [("PATCH", "/s1_20261221T223000Z")]
    assert [(r["title"], r["start_at"]) for r in all_rows(gdb)] == [
        ("Soccer", "2026-12-14T22:30:00Z"),
        ("Soccer (field 3)", "2026-12-21T23:00:00Z"),
        ("Soccer", "2026-12-28T22:30:00Z"),
    ]


def test_scope_defaults_to_one_event(gdb, gsettings, fake):
    soccer_series(fake)
    sync(gdb, gsettings, fake)
    writes.update(gdb, gsettings, fake, ev(gdb, "Soccer"),
                  inp(title="Changed", start_date=date(2026, 12, 14),
                      end_date=date(2026, 12, 14), start_time=time(17, 30),
                      end_time=time(19)), now=NOW)
    assert writes_to(fake)[0][1] != "/s1"
    assert len(all_rows(gdb, "Soccer")) == 2


def test_editing_the_whole_series_keeps_its_dates(gdb, gsettings, fake):
    soccer_series(fake)
    sync(gdb, gsettings, fake)
    third = gdb.execute("SELECT * FROM events WHERE title = 'Soccer' ORDER BY start_at DESC"
                        ).fetchone()
    # Edited from the Dec 28 occurrence: new name and 6–7:30 PM for every week.
    writes.update(gdb, gsettings, fake, third,
                  inp(title="Soccer practice", start_date=date(2026, 12, 28),
                      end_date=date(2026, 12, 28), start_time=time(18), end_time=time(19, 30),
                      color_id="10"),
                  scope="series", now=NOW)
    assert writes_to(fake) == [("PATCH", "/s1")]
    assert [(r["title"], r["start_at"], r["color"]) for r in all_rows(gdb)] == [
        ("Soccer practice", "2026-12-14T23:00:00Z", "#0B8043"),
        ("Soccer practice", "2026-12-21T23:00:00Z", "#0B8043"),
        ("Soccer practice", "2026-12-28T23:00:00Z", "#0B8043"),
    ]


def test_series_cannot_switch_between_all_day_and_timed(gdb, gsettings, fake):
    soccer_series(fake)
    sync(gdb, gsettings, fake)
    with pytest.raises(writes.WriteError, match="one event at a time"):
        writes.update(gdb, gsettings, fake, ev(gdb, "Soccer"), inp(all_day=True),
                      scope="series", now=NOW)


def test_deleting_one_occurrence(gdb, gsettings, fake):
    soccer_series(fake)
    sync(gdb, gsettings, fake)
    writes.delete(gdb, gsettings, fake, ev(gdb, "Soccer"), now=NOW)
    assert writes_to(fake) == [("DELETE", "/s1_20261214T223000Z")]
    assert [r["start_at"] for r in all_rows(gdb)] == ["2026-12-21T22:30:00Z",
                                                       "2026-12-28T22:30:00Z"]


def test_deleting_the_whole_series(gdb, gsettings, fake):
    soccer_series(fake)
    sync(gdb, gsettings, fake)
    writes.delete(gdb, gsettings, fake, ev(gdb, "Soccer"), scope="series", now=NOW)
    assert writes_to(fake) == [("DELETE", "/s1")] and all_rows(gdb) == []


def test_resetting_color_sends_null(gdb, gsettings, fake):
    fake.put(FAMILY, timed("e1", "Dentist", "2026-12-15T14:15:00-05:00",
                           "2026-12-15T15:00:00-05:00", colorId="4"))
    sync(gdb, gsettings, fake)
    writes.update(gdb, gsettings, fake, ev(gdb, "Dentist"), inp(color_id=None), now=NOW)
    assert "colorId" not in fake.events[FAMILY]["e1"][1]


# ---------- routes ----------

def connect(c):
    r = c.get("/auth/google/start", follow_redirects=False)
    state = parse_qs(urlsplit(r.headers["location"]).query)["state"][0]
    c.get(f"/auth/google/callback?state={state}&code=abc")
    c.post("/settings/calendars", data={"calendar": [PARENT, FAMILY], "show": [PARENT, FAMILY],
                                        f"member:{PARENT}": "1", f"member:{FAMILY}": ""})


@time_machine.travel(NOW + timedelta(seconds=1), tick=False)
def test_sheet_routes(gsettings, fake):
    soccer_series(fake)
    app = create_app(gsettings)
    app.state.google_transport = fake
    with TestClient(app) as c:
        connect(c)
        week = c.get("/week").text
        event_id = re.search(r'data-load="/events/(\d+)"', week)[1]

        detail = c.get(f"/events/{event_id}").text
        assert "Repeating event" in detail and "Delete this one" in detail

        form = c.get(f"/events/{event_id}/edit").text
        assert 'name="scope" value="one" checked' in form
        assert 'value="following"' in form and "Delete this and following" in detail

        bad = c.post(f"/events/{event_id}", data={
            "title": "Soccer", "start_date": "2026-12-14", "end_date": "2026-12-14",
            "start_time": "19:00", "end_time": "18:00", "scope": "following"})
        assert 'value="following" checked' in bad.text  # keeps the choice
        assert "X-Reload" not in bad.headers and "has to end after" in bad.text

        ok = c.post(f"/events/{event_id}", data={
            "title": "Soccer!", "start_date": "2026-12-14", "end_date": "2026-12-14",
            "start_time": "17:30", "end_time": "19:00", "scope": "one", "color": "6"})
        assert ok.headers.get("X-Reload") == "1"
        assert "Soccer!" in c.get("/week").text

        new = c.get("/events/new?date=2026-12-16").text
        assert 'value="2026-12-16"' in new and "Family" in new
        created = c.post("/events", data={
            "title": "Haircut", "calendar_id": PARENT, "start_date": "2026-12-16",
            "end_date": "2026-12-16", "start_time": "12:00", "end_time": "12:30"})
        assert created.headers.get("X-Reload") == "1"
        assert "Haircut" in c.get("/week").text


@time_machine.travel(NOW, tick=False)
def test_read_only_events_have_no_edit_buttons(tmp_path):
    from tests.conftest import make_settings
    with TestClient(create_app(make_settings(tmp_path))) as c:  # sample data only
        week = c.get("/week").text
        event_id = re.search(r'data-load="/events/(\d+)"', week)[1]
        detail = c.get(f"/events/{event_id}").text
        assert "read-only here" in detail and "Edit" not in detail
        assert "Connect Google Calendar" in c.get("/events/new").text

