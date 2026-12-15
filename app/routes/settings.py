"""Settings page and Google sign-in."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.config import Settings
from app.deps import get_db, get_settings, templates
from app.google import auth
from app.google.http import Transport
from app.services.calendar import load_members
from app.services.homework import ago
from app.services.timeutil import parse_utc_str
from app.sync import google

log = logging.getLogger(__name__)
router = APIRouter()


def get_transport(request: Request) -> Transport:
    return request.app.state.google_transport


@router.get("/settings", response_class=HTMLResponse)
def settings_page(
    request: Request,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    now = datetime.now(UTC)
    account = db.execute("SELECT email, last_error, connected_at FROM google_account").fetchone()
    calendars = db.execute(
        "SELECT * FROM google_calendars ORDER BY is_primary DESC, selected DESC, summary"
    ).fetchall()
    return templates.TemplateResponse(request, "settings.html", {
        "configured": settings.google_configured,
        "account": account,
        "calendars": calendars,
        "members": load_members(db),
        "synced_ago": {c["id"]: ago(now - parse_utc_str(c["last_synced_at"]))
                       for c in calendars if c["last_synced_at"]},
        "message": request.query_params.get("msg"),
        "timezone": settings.app_timezone,
    })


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
    return _back("Saved and synced" if ok else "Saved, but syncing hit a problem (see below)")


@router.post("/settings/google/sync")
async def sync_now(
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
    transport: Transport = Depends(get_transport),
) -> RedirectResponse:
    ok = await asyncio.to_thread(google.sync_all, db, settings, transport)
    return _back("Synced" if ok else "Sync hit a problem (see below)")


@router.get("/auth/google/start")
def google_start(
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> RedirectResponse:
    if not settings.google_configured:
        return _back("Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in .env first")
    state = auth.new_state(db, datetime.now(UTC))
    return RedirectResponse(auth.auth_url(settings, state), status_code=303)


@router.get("/auth/google/callback")
async def google_callback(
    request: Request,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
    transport: Transport = Depends(get_transport),
) -> RedirectResponse:
    params = request.query_params
    now = datetime.now(UTC)
    if not auth.consume_state(db, params.get("state", ""), now):
        return _back("Sign-in link expired or was not started here; try again")
    if params.get("error"):
        return _back(f"Google sign-in was not completed ({params['error'][:50]})")
    code = params.get("code")
    if not code:
        return _back("Google did not return a sign-in code; try again")
    try:
        await asyncio.to_thread(auth.exchange_code, db, settings, code, now, transport)
        session = auth.GoogleSession(db, settings, transport, now)
        await asyncio.to_thread(google.refresh_calendar_list, session, db)
    except (auth.GoogleError, OSError) as e:
        log.warning("google sign-in failed: %s", e)
        return _back("Google sign-in failed; check the server log and try again")
    return _back("Connected. Choose which calendars to show.")


@router.post("/auth/google/disconnect")
def google_disconnect(
    db: sqlite3.Connection = Depends(get_db),
    transport: Transport = Depends(get_transport),
) -> RedirectResponse:
    auth.disconnect(db, transport)
    return _back("Disconnected from Google")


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


def _back(message: str) -> RedirectResponse:
    return RedirectResponse(f"/settings?msg={quote(message)}", status_code=303)
