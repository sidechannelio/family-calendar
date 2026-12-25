"""Homework page: one tab per student. Each action returns the re-rendered panel fragment
(which includes the student tabs and their counts), which app.js swaps into the page."""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import UTC, date, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.config import Settings
from app.deps import get_db, get_settings, parent_state, require_parent, templates
from app.models import Member
from app.routes.common import page_context
from app.routes.views import month_nav, month_range
from app.services import homework as hw
from app.services.timeutil import local_today, month_start
from app.sync import canvas

router = APIRouter(prefix="/homework")

# Each device remembers the student it last looked at, so a kid's phone opens on their own tab.
STUDENT_COOKIE = "hw_student"
STUDENT_COOKIE_AGE = 400 * 24 * 3600  # the most browsers allow


def chosen_student(request: Request, student: int | None) -> int | None:
    """The student asked for, else the one this device last looked at."""
    if student is not None:
        return student
    raw = request.cookies.get(STUDENT_COOKIE, "")
    return int(raw) if raw.isdigit() else None


def remember_student(resp: Response, request: Request, student: Member | None) -> Response:
    if student and request.cookies.get(STUDENT_COOKIE) != str(student.id):
        resp.set_cookie(STUDENT_COOKIE, str(student.id), max_age=STUDENT_COOKIE_AGE,
                        httponly=True, samesite="lax", path="/homework",
                        secure=request.url.scheme == "https")
    return resp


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
            "today": today, "review_count": hw.review_count(db)}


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
    ctx = panel_context(db, settings, chosen_student(request, student))
    resp = templates.TemplateResponse(request, "homework.html", {
        **page_context(request, db, settings, "homework"), **ctx,
    })
    return remember_student(resp, request, ctx["student"])


@router.get("/panel", response_class=HTMLResponse)
def panel(
    request: Request,
    student: int | None = None,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    return render_panel(request, db, settings, student)


def month_context(db: sqlite3.Connection, settings: Settings, student_id: int | None,
                  start: date | None) -> dict:
    """The student tabs plus the chosen student's month grid (the first student by default)."""
    today = local_today(settings.tz)
    tabs = hw.student_tabs(db, today, overdue_days=settings.homework_overdue_days)
    current = next((t for t in tabs if t.member.id == student_id), tabs[0] if tabs else None)
    first_of_month = month_start(start or today)
    first, last = month_range(first_of_month)
    by_day = hw.load_month(db, current.member.id, first, last, settings.tz) if current else {}
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    return {
        **month_nav(first_of_month, today),
        "today": today, "tabs": tabs, "student": current.member if current else None,
        "days": days, "weeks": len(days) // 7, "by_day": by_day,
        "state": hw.month_state, "labels": hw.STATUS_LABELS,
        "review_count": hw.review_count(db),
    }


def day_context(request: Request, db: sqlite3.Connection, settings: Settings, student: int,
                day: date, start: date) -> dict:
    return {
        "day": day, "start": start, "today": local_today(settings.tz),
        "items": hw.load_month(db, student, day, day, settings.tz).get(day, []),
        "state": hw.month_state, "parent": _is_parent(request, db),
    }


def month_response(request: Request, db: sqlite3.Connection, settings: Settings,
                   item: hw.HomeworkItem, start: date | None) -> HTMLResponse:
    """After a change from the month view's day sheet: that day's sheet and the grid."""
    start = month_start(start or item.due_date)
    return templates.TemplateResponse(request, "partials/homework_day_and_month.html", {
        **month_context(db, settings, item.member_id, start),
        **day_context(request, db, settings, item.member_id, item.due_date, start),
    })


@router.get("/month", response_class=HTMLResponse)
def month_page(
    request: Request,
    student: int | None = None,
    start: date | None = None,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    """A student's assignments on a month grid by due date, colored by status."""
    ctx = month_context(db, settings, chosen_student(request, student), start)
    resp = templates.TemplateResponse(request, "homework_month.html", {
        **page_context(request, db, settings, "homework"), **ctx,
    })
    return remember_student(resp, request, ctx["student"])


@router.get("/day", response_class=HTMLResponse)
def day_detail(
    request: Request,
    student: int,
    date_: date = Query(alias="date"),
    start: date | None = None,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    """One day's assignments for the month view's day sheet."""
    return templates.TemplateResponse(request, "partials/homework_day.html", day_context(
        request, db, settings, student, date_, month_start(start or date_)))


@router.get("/completed", response_class=HTMLResponse)
def completed(
    request: Request,
    student: int,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    return templates.TemplateResponse(request, "partials/completed.html", {
        "completed": hw.load_completed(db, student, settings.tz), "tz": settings.tz,
        "parent": parent_state(request, db),
    })


def _item_or_404(db: sqlite3.Connection, item_id: int, settings: Settings) -> hw.HomeworkItem:
    item = hw.get_item(db, item_id, settings.tz)
    if item is None:
        raise HTTPException(404)
    return item


@router.post("/{item_id}/toggle", response_class=HTMLResponse)
def toggle(
    item_id: int,
    request: Request,
    view: str = "",
    start: date | None = None,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    """The quick check box. With parent review: Submitted <-> to do on items due today or
    later; Completed items stay (a parent changes those). Without review: done <-> to do
    on any item."""
    item = _item_or_404(db, item_id, settings)
    now = datetime.now(UTC)
    if not item.needs_review:
        new = None if item.status == hw.COMPLETED else hw.COMPLETED
    elif item.status in (None, hw.SUBMITTED):
        new = None if item.status else hw.SUBMITTED
    else:
        return changed(request, db, settings, item, view, start)
    hw.set_status(db, item, new, today=local_today(settings.tz, now), now=now,
                  parent=_is_parent(request, db))
    if view == "completed":
        # Un-checked from the Completed sheet: refresh both the sheet and the panel.
        return templates.TemplateResponse(request, "partials/completed_and_panel.html", {
            "completed": hw.load_completed(db, item.member_id, settings.tz), "tz": settings.tz,
            "parent": parent_state(request, db),
            **panel_context(db, settings, item.member_id),
        })
    return changed(request, db, settings, item, view, start)


def back_query(view: str, start: date | None) -> str:
    """Where a status sheet opened from the month view sends its result."""
    return f"view=month&start={start.isoformat()}" if view == "month" and start else ""


def changed(request: Request, db: sqlite3.Connection, settings: Settings,
            item: hw.HomeworkItem, view: str, start: date | None) -> HTMLResponse:
    """Redraw whichever view the change came from: the month view's day sheet, or List."""
    if view == "month":
        return month_response(request, db, settings, item, start)
    return render_panel(request, db, settings, item.member_id)


def _is_parent(request: Request, db: sqlite3.Connection) -> bool:
    # An unlocked parent screen, or any screen while no PIN is set (Settings warns).
    return parent_state(request, db)["unlocked"]


def status_sheet(request: Request, db: sqlite3.Connection, settings: Settings,
                 item: hw.HomeworkItem, error: str | None = None,
                 picked: tuple[str, bool] | None = None, back: str = "") -> HTMLResponse:
    """The sheet's form; after an error it keeps the choice that was just submitted."""
    today = local_today(settings.tz)
    parent = _is_parent(request, db)
    return templates.TemplateResponse(request, "partials/status_sheet.html", {
        "item": item,
        "choices": hw.allowed_statuses(item, today, parent),
        "labels": hw.STATUS_LABELS,
        "needs_email": hw.NEEDS_EMAIL,
        "history": hw.history(db, item),
        "error": error,
        "selected": picked[0] if picked else item.status or "",
        "emailed": picked[1] if picked else item.emailed_teacher,
        "tz": settings.tz,
        "parent": parent,
        "back": back,
    })


@router.get("/{item_id}/status", response_class=HTMLResponse)
def status_form(
    item_id: int,
    request: Request,
    view: str = "",
    start: date | None = None,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    return status_sheet(request, db, settings, _item_or_404(db, item_id, settings),
                        back=back_query(view, start))


@router.post("/{item_id}/status", response_class=HTMLResponse)
def save_status(
    item_id: int,
    request: Request,
    status: Annotated[str, Form()] = "",
    emailed: Annotated[str, Form()] = "",
    view: str = "",
    start: date | None = None,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    item = _item_or_404(db, item_id, settings)
    now = datetime.now(UTC)
    try:
        hw.set_status(db, item, status or None, today=local_today(settings.tz, now), now=now,
                      parent=_is_parent(request, db), emailed_teacher=bool(emailed))
    except hw.StatusError as e:
        return status_sheet(request, db, settings, item, str(e), (status, bool(emailed)),
                            back=back_query(view, start))
    return changed(request, db, settings, item, view, start)


REVIEW_ACTIONS = {"approve": hw.COMPLETED, "send_back": None, "expire": hw.EXPIRED}


@router.post("/{item_id}/review", response_class=HTMLResponse,
             dependencies=[Depends(require_parent)])
def review_action(
    item_id: int,
    request: Request,
    action: str,
    view: str = "review",
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    """Parent decisions: approve (Completed), send back (to do) or mark expired."""
    if action not in REVIEW_ACTIONS:
        raise HTTPException(422, "unknown action")
    item = _item_or_404(db, item_id, settings)
    now = datetime.now(UTC)
    try:
        hw.set_status(db, item, REVIEW_ACTIONS[action], today=local_today(settings.tz, now),
                      now=now, parent=True, emailed_teacher=item.emailed_teacher)
    except hw.StatusError as e:
        raise HTTPException(422, str(e)) from None
    if view == "completed":
        # From the Completed sheet: refresh both the sheet and the panel.
        return templates.TemplateResponse(request, "partials/completed_and_panel.html", {
            "completed": hw.load_completed(db, item.member_id, settings.tz), "tz": settings.tz,
            "parent": parent_state(request, db),
            **panel_context(db, settings, item.member_id),
        })
    return templates.TemplateResponse(request, "partials/review_list.html",
                                      review_context(db, settings))


def review_context(db: sqlite3.Connection, settings: Settings) -> dict:
    return {"queue": hw.review_queue(db, settings.tz, datetime.now(UTC)), "tz": settings.tz,
            "labels": hw.STATUS_LABELS}


@router.get("/review", response_class=HTMLResponse, dependencies=[Depends(require_parent)])
def review_page(
    request: Request,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    return templates.TemplateResponse(request, "review.html", {
        **page_context(request, db, settings, "homework"),
        **review_context(db, settings),
    })


def _catch_up(db: sqlite3.Connection, settings: Settings, feed: int
              ) -> tuple[sqlite3.Row, list[hw.HomeworkItem]]:
    row = db.execute("SELECT f.id, f.name, m.id AS member_id, m.name AS member_name, m.color"
                     " FROM homework_feeds f JOIN members m ON m.id = f.member_id"
                     " WHERE f.id = ?", (feed,)).fetchone()
    if row is None:
        raise HTTPException(404)
    return row, hw.catch_up_items(db, feed, local_today(settings.tz), settings.tz,
                                  overdue_days=settings.homework_overdue_days)


@router.get("/catch-up", response_class=HTMLResponse, dependencies=[Depends(require_parent)])
def catch_up_page(
    request: Request,
    feed: int,
    added: bool = False,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    """A new feed's "Already done?" list: what was past due before it was added."""
    row, items = _catch_up(db, settings, feed)
    return templates.TemplateResponse(request, "homework_catch_up.html", {
        **page_context(request, db, settings, "homework"),
        "student": Member(row["member_id"], row["member_name"], row["color"]),
        "feed_id": row["id"], "feed_name": row["name"], "items": items, "added": added,
    })


@router.post("/catch-up", dependencies=[Depends(require_parent)])
def save_catch_up(
    feed: int,
    done: Annotated[list[int] | None, Form()] = None,
    shown: Annotated[list[int] | None, Form()] = None,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> RedirectResponse:
    row, items = _catch_up(db, settings, feed)
    # A second press, or a list already answered on another screen, changes nothing.
    if items and shown:
        now = datetime.now(UTC)
        hw.finish_catch_up(db, feed, items, set(done or []),
                           today=local_today(settings.tz, now), now=now)
    return RedirectResponse(f"/homework?student={row['member_id']}", status_code=303)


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
