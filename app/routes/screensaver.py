"""The screensaver page: shown on the wall display after it sits idle (screen.js)."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from app.config import Settings
from app.deps import get_db, get_settings, templates
from app.routes.common import page_context
from app.routes.parent import safe_next
from app.services import household, sayings, weather
from app.services.calendar import build_days, load_events

router = APIRouter()


@router.get("/screensaver", response_class=HTMLResponse)
def screensaver(
    request: Request,
    back: str = "/week",
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    context = page_context(request, db, settings, "")
    today, tz, now = context["today"], settings.tz, datetime.now(UTC)
    [day] = build_days(load_events(db, today, today, tz), today, 1, today, tz)
    meals = household.meal_week(db, today, 1)
    back = safe_next(back)
    return templates.TemplateResponse(request, "screensaver.html", {
        **context,
        "day": day,
        "meals": [(slot, meals.get((today, slot))) for slot in household.SLOTS],
        "weather": weather.load(db, today, now),
        "saying": sayings.of_the_day(db, today),
        "saying_mode": sayings.mode(db),
        "yesterday": sayings.yesterdays_riddle(db, today),
        "back": "/week" if back == "/settings" or back.startswith("/screensaver") else back,
    })
