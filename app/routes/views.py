from __future__ import annotations

import sqlite3
from datetime import date, timedelta

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.config import Settings
from app.deps import get_db, get_settings, templates
from app.routes.common import page_context
from app.services.calendar import build_days, load_events, load_members
from app.services.timeutil import add_months, local_today, month_start, week_start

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
            # The month this week mostly falls in (its Wednesday's).
            "month_start": month_start(first + timedelta(days=3)).isoformat(),
            **page_context(request, db, settings, "calendar"),
        },
    )


def month_range(first_of_month: date) -> tuple[date, date]:
    """Sunday before the 1st through the Saturday after the last day: whole weeks."""
    first = week_start(first_of_month)
    last = week_start(add_months(first_of_month, 1) - timedelta(days=1)) + timedelta(days=6)
    return first, last


def month_nav(first_of_month: date, today: date) -> dict:
    """Shared by the calendar and homework month pages."""
    return {
        "month": first_of_month,
        "range_label": f"{first_of_month:%B %Y}",
        "prev_start": add_months(first_of_month, -1).isoformat(),
        "next_start": add_months(first_of_month, 1).isoformat(),
        "is_current_month": first_of_month == month_start(today),
    }


@router.get("/month", response_class=HTMLResponse)
def month(
    request: Request,
    start: date | None = None,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    tz = settings.tz
    today = local_today(tz)
    first_of_month = month_start(start or today)
    first, last = month_range(first_of_month)
    num_days = (last - first).days + 1
    days = build_days(load_events(db, first, last, tz), first, num_days, today, tz)
    # The week view's Month button and this page's Week button go to the same place:
    # this week when looking at this month, otherwise the month's first week.
    week_of = today if first_of_month == month_start(today) else first_of_month
    return templates.TemplateResponse(request, "month.html", {
        "days": days,
        "weeks": num_days // 7,
        "members": load_members(db),
        "week_start": week_start(week_of).isoformat(),
        **month_nav(first_of_month, today),
        **page_context(request, db, settings, "calendar"),
    })


@router.get("/day", response_class=HTMLResponse)
def day_detail(
    request: Request,
    date_: date = Query(alias="date"),
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    """One day's events for the month view's day sheet."""
    tz = settings.tz
    [day] = build_days(load_events(db, date_, date_, tz), date_, 1, local_today(tz), tz)
    return templates.TemplateResponse(request, "partials/day_detail.html", {
        "day": day, "week_start": week_start(date_).isoformat(),
    })


def week_label(first: date, last: date) -> str:
    """'Dec 13 – 19, 2026', 'Nov 29 – Dec 5, 2026', 'Dec 27, 2026 – Jan 2, 2027'."""
    if first.year != last.year:
        return f"{first:%b} {first.day}, {first.year} – {last:%b} {last.day}, {last.year}"
    if first.month != last.month:
        return f"{first:%b} {first.day} – {last:%b} {last.day}, {last.year}"
    return f"{first:%b} {first.day} – {last.day}, {last.year}"
