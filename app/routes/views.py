from __future__ import annotations

import sqlite3
from datetime import UTC, date, datetime, timedelta

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.config import Settings
from app.deps import get_db, get_settings, templates
from app.routes.homework import panel_context
from app.routes.settings import google_status
from app.services.calendar import build_days, load_events, load_members
from app.services.timeutil import local_today, week_start

router = APIRouter()


@router.get("/")
def index() -> RedirectResponse:
    return RedirectResponse("/week")


@router.get("/week", response_class=HTMLResponse)
def week(
    request: Request,
    start: date | None = None,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    tz = settings.tz
    today = local_today(tz)
    first = week_start(start or today)
    last = first + timedelta(days=6)
    days = build_days(load_events(db, first, last, tz), first, 7, today, tz)
    return templates.TemplateResponse(
        request,
        "week.html",
        {
            "days": days,
            "members": load_members(db),
            "range_label": week_label(first, last),
            "prev_start": (first - timedelta(days=7)).isoformat(),
            "next_start": (first + timedelta(days=7)).isoformat(),
            "is_current_week": first == week_start(today),
            "today": today,
            "now_label": clock_label(datetime.now(UTC).astimezone(tz)),
            "timezone": settings.app_timezone,
            "google_status": google_status(db, settings, datetime.now(UTC)),
            **panel_context(db, settings),
        },
    )


def clock_label(local: datetime) -> str:
    """'7:05 PM' (matches the client-side clock that takes over after load)."""
    return f"{local.hour % 12 or 12}:{local.minute:02d} {local:%p}"


def week_label(first: date, last: date) -> str:
    """'Dec 13 – 19, 2026', 'Nov 29 – Dec 5, 2026', 'Dec 27, 2026 – Jan 2, 2027'."""
    if first.year != last.year:
        return f"{first:%b} {first.day}, {first.year} – {last:%b} {last.day}, {last.year}"
    if first.month != last.month:
        return f"{first:%b} {first.day} – {last:%b} {last.day}, {last.year}"
    return f"{first:%b} {first.day} – {last.day}, {last.year}"
