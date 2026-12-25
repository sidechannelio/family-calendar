"""Settings page: family members, parent PIN, options, Google sign-in and calendars, and
calendars added from .ics links/files.

Everything here except the page itself and the Google callback needs parent mode; the page
shows the PIN pad instead when it's locked.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse

from app.config import PALETTE, Settings
from app.deps import get_db, get_settings, parent_state, require_parent, templates
from app.google import auth
from app.google.http import Transport
from app.routes.parent import set_parent_cookie
from app.services import homework as hw
from app.services import members as people
from app.services import parent, prefs, sayings, weather
from app.services.calendar import load_members
from app.services.homework import ago
from app.services.timeutil import local_today, parse_utc_str
from app.sync import canvas, google, ics

log = logging.getLogger(__name__)
page_router = APIRouter()
router = APIRouter(dependencies=[Depends(require_parent)])


def get_transport(request: Request) -> Transport:
    return request.app.state.google_transport


@page_router.get("/settings", response_class=HTMLResponse)
def settings_page(
    request: Request,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    state = parent_state(request, db)
    common = {
        "parent": state,
        "message": request.query_params.get("msg"),
        "message_at": request.query_params.get("at", ""),
        "timezone": settings.app_timezone,
    }
    if not state["unlocked"]:
        return templates.TemplateResponse(request, "locked.html",
                                          {**common, "heading": "Settings"})
    now = datetime.now(UTC)
    account = db.execute("SELECT email, last_error, connected_at FROM google_account").fetchone()
    calendars = db.execute(
        "SELECT * FROM google_calendars ORDER BY is_primary DESC, selected DESC, summary"
    ).fetchall()
    return templates.TemplateResponse(request, "settings.html", {
        **common,
        "configured": settings.google_configured,
        "account": account,
        "calendars": calendars,
        "members": load_members(db),
        "people": people.list_all(db),
        "palette": PALETTE,
        "options": prefs.OPTIONS,
        "values": prefs.display_values(settings),
        "synced_ago": {c["id"]: ago(now - parse_utc_str(c["last_synced_at"]))
                       for c in calendars if c["last_synced_at"]},
        "ics_calendars": [
            {**dict(c), "source": ics.describe_source(c["url"]),
             "updated": ago(now - parse_utc_str(c["last_success_at"]))
             if c["last_success_at"] else None}
            for c in db.execute("SELECT * FROM ics_calendars ORDER BY name")
        ],
        "feeds": [
            {**dict(f), "source": ics.describe_source(f["url"]),
             "updated": ago(now - parse_utc_str(f["last_success_at"]))
             if f["last_success_at"] else None}
            for f in db.execute(
                "SELECT f.id, f.name, f.url, f.member_id, f.last_success_at, f.last_error,"
                " f.needs_review,"
                " f.item_count, m.name AS member_name, m.color AS member_color"
                " FROM homework_feeds f JOIN members m ON m.id = f.member_id"
                " ORDER BY m.sort_order, m.name, f.name")
        ],
        "catch_ups": _catch_up_counts(db, settings),
        "ics_minutes": settings.ics_refresh_minutes,
        "data_dir": str(settings.data_dir),
        "weather_row": db.execute("SELECT * FROM weather").fetchone(),
        "weather_now": weather.load(db, local_today(settings.tz, now), now),
        "saying_source": sayings.source(db),
        "saying_today": sayings.of_the_day(db, local_today(settings.tz, now)),
    })


# ---------- Family members ----------

@router.post("/settings/members")
def add_member(
    name: str = Form(""),
    color: str = Form(""),
    student: str = Form(""),
    db: sqlite3.Connection = Depends(get_db),
) -> RedirectResponse:
    try:
        people.add(db, name, color, bool(student))
    except people.MemberError as e:
        return _back(str(e), "members")
    return _back(f"Added {' '.join(name.split())}", "members")


@router.post("/settings/members/{member_id}")
def update_member(
    member_id: int,
    name: str = Form(""),
    color: str = Form(""),
    student: str = Form(""),
    db: sqlite3.Connection = Depends(get_db),
) -> RedirectResponse:
    _require_member(db, member_id)
    try:
        people.update(db, member_id, name, color, bool(student))
    except people.MemberError as e:
        return _back(str(e), "members")
    return _back("Saved", "members")


@router.post("/settings/members/{member_id}/move")
def move_member(
    member_id: int, step: int = Form(0), db: sqlite3.Connection = Depends(get_db),
) -> RedirectResponse:
    _require_member(db, member_id)
    people.move(db, member_id, -1 if step < 0 else 1)
    return _back("Order saved", "members")


@router.post("/settings/members/{member_id}/delete")
def delete_member(member_id: int, db: sqlite3.Connection = Depends(get_db)) -> RedirectResponse:
    _require_member(db, member_id)
    people.delete(db, member_id)
    return _back("Removed. Their calendars and events now show as Family.", "members")


def _require_member(db: sqlite3.Connection, member_id: int) -> None:
    if not people.exists(db, member_id):
        raise HTTPException(404)


# ---------- Homework feeds ----------

@router.post("/settings/feeds")
async def add_feed(
    member: str = Form(""),
    name: str = Form(""),
    url: str = Form(""),
    review: str = Form(""),
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> RedirectResponse:
    students = {p.id for p in people.list_all(db) if p.is_student}
    if not member.isdigit() or int(member) not in students:
        return _back("Pick which student this feed is for", "feeds")
    try:
        feed_id = await asyncio.to_thread(canvas.add_feed, db, int(member), name, url,
                                          settings.tz, needs_review=bool(review))
    except canvas.FeedError as e:
        return _back(f"Couldn't add the feed: {e}", "feeds")
    if feed_id in _catch_up_counts(db, settings):
        return RedirectResponse(f"/homework/catch-up?feed={feed_id}&added=1", status_code=303)
    return _back("Homework feed added", "feeds")


def _catch_up_counts(db: sqlite3.Connection, settings: Settings) -> dict[int, int]:
    return {c.feed_id: c.count for c in hw.catch_ups(
        db, local_today(settings.tz), overdue_days=settings.homework_overdue_days)}


@router.post("/settings/feeds/{feed_id}/refresh")
async def refresh_feed(
    feed_id: int,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> RedirectResponse:
    _require_feed(db, feed_id)
    ok = await asyncio.to_thread(canvas.sync_feed, db, feed_id, settings.tz)
    return _back("Updated" if ok else "Couldn't update that feed (see below)", "feeds")


@router.post("/settings/feeds/{feed_id}/review")
def set_feed_review(
    feed_id: int, review: str = Form(""), db: sqlite3.Connection = Depends(get_db),
) -> RedirectResponse:
    _require_feed(db, feed_id)
    hw.set_feed_review(db, feed_id, bool(review), datetime.now(UTC))
    return _back("Parent review turned " + ("on" if review else "off"), "feeds")


@router.post("/settings/feeds/{feed_id}/delete")
def delete_feed(feed_id: int, db: sqlite3.Connection = Depends(get_db)) -> RedirectResponse:
    _require_feed(db, feed_id)
    canvas.remove_feed(db, feed_id)
    return _back("Homework feed removed", "feeds")


def _require_feed(db: sqlite3.Connection, feed_id: int) -> None:
    if db.execute("SELECT 1 FROM homework_feeds WHERE id = ?", (feed_id,)).fetchone() is None:
        raise HTTPException(404)


# ---------- Parent PIN and options ----------

@router.post("/settings/pin")
def set_pin(
    request: Request,
    pin: str = Form(""),
    confirm: str = Form(""),
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> RedirectResponse:
    try:
        parent.set_pin(db, pin, confirm)
    except parent.PinError as e:
        return _back(str(e), "parent")
    # A new PIN signs out every other screen; this one stays unlocked.
    sessions: parent.ParentSessions = request.app.state.parent_sessions
    sessions.lock_all()
    token = sessions.unlock(db, pin, timedelta(minutes=settings.parent_unlock_minutes))
    resp = _back("Parent PIN saved", "parent")
    set_parent_cookie(resp, request, token)
    return resp


@router.post("/settings/pin/clear")
def clear_pin(request: Request, db: sqlite3.Connection = Depends(get_db)) -> RedirectResponse:
    parent.clear_pin(db)
    request.app.state.parent_sessions.lock_all()
    return _back("Parent PIN removed. Anyone can change settings now.", "parent")


@router.post("/settings/options")
async def save_options(
    request: Request,
    db: sqlite3.Connection = Depends(get_db),
) -> RedirectResponse:
    form = await request.form()
    section = str(form.get("section", ""))
    values = {k: str(v) for k, v in form.items() if k in prefs.KEYS}
    try:
        request.app.state.settings = prefs.save(db, request.app.state.base_settings, values)
    except prefs.OptionsError as e:
        return _back(str(e), section)
    return _back("Saved", section)


# ---------- Screensaver: weather place and sayings ----------

@router.post("/settings/weather")
async def set_weather(
    request: Request,
    place: str = Form(""),
    units: str = Form("fahrenheit"),
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> RedirectResponse:
    fetcher = request.app.state.web_fetcher
    try:
        label, lat, lon = await asyncio.to_thread(weather.geocode, place, fetcher)
        weather.set_place(db, label, lat, lon, units)
    except weather.WeatherError as e:
        return _back(str(e), "screensaver")
    ok = await asyncio.to_thread(weather.refresh, db, settings.app_timezone,
                                 datetime.now(UTC), fetcher)
    return _back(f"Weather for {label}" + ("" if ok else ", but the forecast didn't load yet"),
                 "screensaver")


@router.post("/settings/weather/clear")
def clear_weather(db: sqlite3.Connection = Depends(get_db)) -> RedirectResponse:
    weather.clear_place(db)
    return _back("Weather removed", "screensaver")


@router.post("/settings/sayings")
async def set_sayings(
    request: Request,
    mode: str = Form("quote"),
    url: str = Form(""),
    file: UploadFile | None = None,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> RedirectResponse:
    content = await file.read(sayings.MAX_BYTES + 1) if file and file.filename else None
    try:
        if content:
            n = sayings.set_file(db, content, mode)
        elif url.strip():
            n = await asyncio.to_thread(sayings.set_feed, db, url, mode, datetime.now(UTC),
                                        request.app.state.web_fetcher)
        else:
            raise sayings.SayingError("Paste a feed link or choose a text file")
    except sayings.SayingError as e:
        return _back(str(e), "screensaver")
    # A new source starts today: drop today's pick so it comes from the new one.
    with db:
        db.execute("DELETE FROM daily_sayings WHERE day = ?",
                   (local_today(settings.tz).isoformat(),))
    kind = ("riddle" if mode == sayings.RIDDLE else "quote") + ("" if n == 1 else "s")
    return _back(f"Found {n} {kind}" if content else f"Feed has {n} {kind} right now",
                 "screensaver")


@router.post("/settings/sayings/clear")
def clear_sayings(
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> RedirectResponse:
    sayings.clear(db, local_today(settings.tz))
    return _back("Quote or riddle of the day removed", "screensaver")


def _member_or_none(db: sqlite3.Connection, raw: str) -> int | None:
    ids = {m.id for m in load_members(db)}
    return int(raw) if raw.isdigit() and int(raw) in ids else None


@router.post("/settings/ics")
async def add_ics(
    name: str = Form(""),
    member: str = Form(""),
    url: str = Form(""),
    file: UploadFile | None = None,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> RedirectResponse:
    content = await file.read(ics.MAX_BYTES + 1) if file and file.filename else None
    try:
        await asyncio.to_thread(
            ics.add, db, name, _member_or_none(db, member), settings.tz,
            url=url.strip() or None, content=content or None,
        )
    except ics.IcsError as e:
        return _back(f"Couldn't add the calendar: {e}", "calendars")
    return _back(f"Added “{' '.join(name.split())}”", "calendars")


@router.post("/settings/ics/{cal_id}")
def update_ics(
    cal_id: int,
    name: str = Form(""),
    member: str = Form(""),
    db: sqlite3.Connection = Depends(get_db),
) -> RedirectResponse:
    _require_ics(db, cal_id)
    ics.update(db, cal_id, name, _member_or_none(db, member))
    return _back("Saved", "calendars")


@router.post("/settings/ics/{cal_id}/refresh")
async def refresh_ics(
    cal_id: int,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> RedirectResponse:
    _require_ics(db, cal_id)
    ok = await asyncio.to_thread(ics.refresh, db, cal_id, settings.tz)
    return _back("Updated" if ok else "Couldn't update that calendar (see below)", "calendars")


@router.post("/settings/ics/{cal_id}/delete")
def delete_ics(cal_id: int, db: sqlite3.Connection = Depends(get_db)) -> RedirectResponse:
    _require_ics(db, cal_id)
    ics.remove(db, cal_id)
    return _back("Calendar removed", "calendars")


def _require_ics(db: sqlite3.Connection, cal_id: int) -> None:
    if db.execute("SELECT 1 FROM ics_calendars WHERE id = ?", (cal_id,)).fetchone() is None:
        raise HTTPException(404)


@router.post("/settings/calendars")
async def save_calendars(
    request: Request,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
    transport: Transport = Depends(get_transport),
) -> RedirectResponse:
    form = await request.form()
    shown = set(form.getlist("show"))
    member_ids = {m.id for m in load_members(db)}
    choices = {}
    for cal_id in form.getlist("calendar"):
        raw = str(form.get(f"member:{cal_id}", ""))
        member = int(raw) if raw.isdigit() and int(raw) in member_ids else None
        choices[str(cal_id)] = (cal_id in shown, member)
    google.set_selection(db, choices)
    ok = await asyncio.to_thread(google.sync_all, db, settings, transport)
    message = "Saved and synced" if ok else "Saved, but syncing hit a problem (see below)"
    return _back(message, "google")


@router.post("/settings/google/sync")
async def sync_now(
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
    transport: Transport = Depends(get_transport),
) -> RedirectResponse:
    ok = await asyncio.to_thread(google.sync_all, db, settings, transport)
    return _back("Synced" if ok else "Sync hit a problem (see below)", "google")


@router.get("/auth/google/start")
def google_start(
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> RedirectResponse:
    if not settings.google_configured:
        return _back("Enter the Google client ID and secret first", "google")
    state = auth.new_state(db, datetime.now(UTC))
    return RedirectResponse(auth.auth_url(settings, state), status_code=303)


# Not behind parent mode: Google's redirect lands here, and the single-use state issued by
# /auth/google/start (which is) already proves the sign-in began on an unlocked screen.
@page_router.get("/auth/google/callback")
async def google_callback(
    request: Request,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
    transport: Transport = Depends(get_transport),
) -> RedirectResponse:
    params = request.query_params
    now = datetime.now(UTC)
    if not auth.consume_state(db, params.get("state", ""), now):
        return _back("Sign-in link expired or was not started here; try again", "google")
    if params.get("error"):
        return _back(f"Google sign-in was not completed ({params['error'][:50]})", "google")
    code = params.get("code")
    if not code:
        return _back("Google did not return a sign-in code; try again", "google")
    try:
        await asyncio.to_thread(auth.exchange_code, db, settings, code, now, transport)
        session = auth.GoogleSession(db, settings, transport, now)
        await asyncio.to_thread(google.refresh_calendar_list, session, db)
    except (auth.GoogleError, OSError) as e:
        log.warning("google sign-in failed: %s", e)
        return _back("Google sign-in failed; check the server log and try again", "google")
    return _back("Connected. Choose which calendars to show.", "google")


@router.post("/auth/google/disconnect")
def google_disconnect(
    db: sqlite3.Connection = Depends(get_db),
    transport: Transport = Depends(get_transport),
) -> RedirectResponse:
    auth.disconnect(db, transport)
    return _back("Disconnected from Google", "google")


def sync_warnings(db: sqlite3.Connection, settings: Settings, now: datetime) -> list[str]:
    """Short warnings for the main screen when calendar data may be stale."""
    warnings = [w for w in (google_status(db, settings, now),) if w]
    stale_after = timedelta(minutes=settings.ics_refresh_minutes * 3 + 5)
    for cal in db.execute("SELECT name, last_success_at, last_error FROM ics_calendars"
                          " WHERE url IS NOT NULL"):
        ok_at = cal["last_success_at"] and parse_utc_str(cal["last_success_at"])
        if cal["last_error"] and (not ok_at or now - ok_at > stale_after):
            when = f"updated {ago(now - ok_at)}" if ok_at else "not updated"
            warnings.append(f"{cal['name']} {when}")
    return warnings


def google_status(db: sqlite3.Connection, settings: Settings, now: datetime) -> str | None:
    """A short warning for the main screen when Google data may be stale, else None."""
    account = db.execute("SELECT last_error FROM google_account").fetchone()
    if account is None:
        return None
    if account["last_error"]:
        return "Google sign-in needs attention (Settings)"
    stale_after = timedelta(minutes=settings.google_refresh_minutes * 3 + 5)
    for cal in db.execute("SELECT last_synced_at, last_error FROM google_calendars"
                          " WHERE selected = 1"):
        synced = cal["last_synced_at"] and parse_utc_str(cal["last_synced_at"])
        if cal["last_error"] or not synced or now - synced > stale_after:
            when = f"updated {ago(now - synced)}" if synced else "not synced yet"
            return f"Google Calendar {when}"
    return None


def _back(message: str, section: str = "") -> RedirectResponse:
    """Back to Settings, showing the message in (and scrolled to) the given section."""
    if section not in SECTIONS:
        return RedirectResponse(f"/settings?msg={quote(message)}", status_code=303)
    return RedirectResponse(f"/settings?msg={quote(message)}&at={section}#{section}",
                            status_code=303)


SECTIONS = ("members", "parent", "feeds", "google", "calendars", "sync", "appearance",
            "screen", "screensaver")
