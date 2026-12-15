"""Homework panel endpoints. Each action returns the re-rendered panel fragment, which
app.js swaps into the page."""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import UTC, date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse

from app.config import Settings
from app.deps import get_db, get_settings, templates
from app.routes.common import homework_badge, page_context
from app.services import homework as hw
from app.services.calendar import load_members
from app.services.timeutil import local_today
from app.sync import canvas

router = APIRouter(prefix="/homework")


def panel_context(db: sqlite3.Connection, settings: Settings) -> dict:
    now = datetime.now(UTC)
    today = local_today(settings.tz, now)
    panel = hw.load_panel(
        db, today, settings.tz,
        overdue_days=settings.homework_overdue_days,
        upcoming_days=settings.homework_upcoming_days,
    )
    panel.sync = hw.sync_info(
        db, bool(settings.canvas_ics_url.get_secret_value()), now,
        settings.canvas_refresh_minutes,
    )
    member = next((m for m in load_members(db) if m.name == settings.homework_member), None)
    return {"hw": panel, "hw_member": member, "today": today}


def render_panel(request: Request, db: sqlite3.Connection, settings: Settings) -> HTMLResponse:
    return templates.TemplateResponse(request, "partials/homework_response.html", {
        **panel_context(db, settings),
        "hw_badge": homework_badge(db, settings, local_today(settings.tz)),
        "active": "homework",
    })


@router.get("", response_class=HTMLResponse)
def page(
    request: Request,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    return templates.TemplateResponse(request, "homework.html", {
        **page_context(request, db, settings, "homework"),
        **panel_context(db, settings),
    })


@router.get("/panel", response_class=HTMLResponse)
def panel(
    request: Request,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    return render_panel(request, db, settings)


@router.get("/completed", response_class=HTMLResponse)
def completed(
    request: Request,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    return templates.TemplateResponse(request, "partials/completed.html", {
        "completed": hw.load_completed(db, settings.tz), "tz": settings.tz,
    })


@router.post("/{item_id}/toggle", response_class=HTMLResponse)
def toggle(
    item_id: int,
    request: Request,
    view: str = "",
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    if not hw.toggle_done(db, item_id, datetime.now(UTC)):
        raise HTTPException(404)
    if view == "completed":
        # Un-checking from the Completed sheet: refresh both the sheet and the panel.
        return templates.TemplateResponse(request, "partials/completed_and_panel.html", {
            "completed": hw.load_completed(db, settings.tz), "tz": settings.tz,
            **panel_context(db, settings),
            "hw_badge": homework_badge(db, settings, local_today(settings.tz)),
        })
    return render_panel(request, db, settings)


@router.post("", response_class=HTMLResponse)
def add(
    request: Request,
    title: Annotated[str, Form(max_length=200)],
    due_date: Annotated[date, Form()],
    course: Annotated[str, Form(max_length=100)] = "",
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    title = " ".join(title.split())
    if not title:
        raise HTTPException(422, "title is required")
    hw.add_manual(db, title, " ".join(course.split()) or None, due_date)
    return render_panel(request, db, settings)


@router.post("/{item_id}/delete", response_class=HTMLResponse)
def delete(
    item_id: int,
    request: Request,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    if not hw.delete_manual(db, item_id):
        raise HTTPException(404)
    return render_panel(request, db, settings)


@router.post("/refresh", response_class=HTMLResponse)
async def refresh(
    request: Request,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    url = settings.canvas_ics_url.get_secret_value()
    if url:
        await asyncio.to_thread(canvas.sync_once, db, url, settings.tz)
    return render_panel(request, db, settings)
