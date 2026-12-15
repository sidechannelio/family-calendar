"""Homework page: one tab per student. Each action returns the re-rendered panel fragment
(which includes the student tabs and their counts), which app.js swaps into the page."""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import UTC, date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse

from app.config import Settings
from app.deps import get_db, get_settings, templates
from app.routes.common import page_context
from app.services import homework as hw
from app.services.timeutil import local_today
from app.sync import canvas

router = APIRouter(prefix="/homework")


def panel_context(db: sqlite3.Connection, settings: Settings, student_id: int | None) -> dict:
    """The student tabs plus the chosen student's panel (the first student by default)."""
    now = datetime.now(UTC)
    today = local_today(settings.tz, now)
    tabs = hw.student_tabs(db, today, overdue_days=settings.homework_overdue_days)
    current = next((t for t in tabs if t.member.id == student_id), tabs[0] if tabs else None)
    panel = hw.HomeworkPanel()
    if current:
        panel = hw.load_panel(
            db, current.member.id, today, settings.tz,
            overdue_days=settings.homework_overdue_days,
            upcoming_days=settings.homework_upcoming_days,
        )
        panel.sync = hw.sync_info(db, current.member.id, now, settings.canvas_refresh_minutes)
    return {"hw": panel, "tabs": tabs, "student": current.member if current else None,
            "today": today}


def render_panel(request: Request, db: sqlite3.Connection, settings: Settings,
                 student_id: int | None) -> HTMLResponse:
    return templates.TemplateResponse(request, "partials/homework.html",
                                      panel_context(db, settings, student_id))


@router.get("", response_class=HTMLResponse)
def page(
    request: Request,
    student: int | None = None,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    return templates.TemplateResponse(request, "homework.html", {
        **page_context(request, db, settings, "homework"),
        **panel_context(db, settings, student),
    })


@router.get("/panel", response_class=HTMLResponse)
def panel(
    request: Request,
    student: int | None = None,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    return render_panel(request, db, settings, student)


@router.get("/completed", response_class=HTMLResponse)
def completed(
    request: Request,
    student: int,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    return templates.TemplateResponse(request, "partials/completed.html", {
        "completed": hw.load_completed(db, student, settings.tz), "tz": settings.tz,
    })


@router.post("/{item_id}/toggle", response_class=HTMLResponse)
def toggle(
    item_id: int,
    request: Request,
    view: str = "",
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    student = hw.toggle_done(db, item_id, datetime.now(UTC))
    if student is None:
        raise HTTPException(404)
    if view == "completed":
        # Un-checking from the Completed sheet: refresh both the sheet and the panel.
        return templates.TemplateResponse(request, "partials/completed_and_panel.html", {
            "completed": hw.load_completed(db, student, settings.tz), "tz": settings.tz,
            **panel_context(db, settings, student),
        })
    return render_panel(request, db, settings, student)


@router.post("", response_class=HTMLResponse)
def add(
    request: Request,
    title: Annotated[str, Form(max_length=200)],
    due_date: Annotated[date, Form()],
    member: Annotated[int, Form()],
    course: Annotated[str, Form(max_length=100)] = "",
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    title = " ".join(title.split())
    if not title:
        raise HTTPException(422, "title is required")
    if not db.execute("SELECT 1 FROM members WHERE id = ? AND is_student = 1",
                      (member,)).fetchone():
        raise HTTPException(422, "not a student")
    hw.add_manual(db, member, title, " ".join(course.split()) or None, due_date)
    return render_panel(request, db, settings, member)


@router.post("/{item_id}/delete", response_class=HTMLResponse)
def delete(
    item_id: int,
    request: Request,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    student = hw.delete_manual(db, item_id)
    if student is None:
        raise HTTPException(404)
    return render_panel(request, db, settings, student)


@router.post("/refresh", response_class=HTMLResponse)
async def refresh(
    request: Request,
    student: int,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    await asyncio.to_thread(canvas.sync_all, db, settings.tz, student)
    return render_panel(request, db, settings, student)
