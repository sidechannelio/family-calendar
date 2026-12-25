"""Event details and add/edit/delete sheets. Fragments are swapped into #event-sheet-body;
successful changes answer with X-Reload so the page redraws from fresh data."""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import date, time, timedelta
from html import escape

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response

from app.config import Settings
from app.deps import get_db, get_settings, templates
from app.google import writes
from app.routes.settings import get_transport
from app.services.calendar import load_members
from app.services.timeutil import format_time, local_today, parse_utc_str
from app.sync.google import EVENT_COLORS

router = APIRouter(prefix="/events")

COLOR_NAMES = {
    "1": "Lavender", "2": "Sage", "3": "Grape", "4": "Flamingo", "5": "Banana",
    "6": "Tangerine", "7": "Peacock", "8": "Graphite", "9": "Blueberry", "10": "Basil",
    "11": "Tomato",
}


def _reload() -> Response:
    return Response(status_code=200, headers={"X-Reload": "1"})


def _event(db: sqlite3.Connection, event_id: int) -> sqlite3.Row:
    row = db.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    if row is None:
        raise HTTPException(404)
    return row


def _form_context(db: sqlite3.Connection, **extra) -> dict:
    return {
        "calendars": writes.writable_calendars(db),
        "colors": [(cid, COLOR_NAMES[cid], hex_) for cid, hex_ in EVENT_COLORS.items()],
        **extra,
    }


def _prefill(row: sqlite3.Row, settings: Settings) -> dict:
    tz = settings.tz
    if row["all_day"]:
        start = date.fromisoformat(row["start_at"])
        last = date.fromisoformat(row["end_at"]) - timedelta(days=1)
        return {"all_day": True, "start_date": start, "end_date": max(start, last),
                "start_time": time(9), "end_time": time(10)}
    start = parse_utc_str(row["start_at"]).astimezone(tz)
    end = parse_utc_str(row["end_at"]).astimezone(tz)
    return {"all_day": False, "start_date": start.date(), "end_date": end.date(),
            "start_time": start.time(), "end_time": end.time()}


@router.get("/new", response_class=HTMLResponse)
def new_form(
    request: Request,
    date_: date | None = Query(None, alias="date"),
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    day = date_ or local_today(settings.tz)
    return templates.TemplateResponse(request, "partials/event_form.html", _form_context(
        db, event=None, values={"title": "", "location": "", "color_id": None,
                                "calendar_id": None, "all_day": False, "start_date": day,
                                "end_date": day, "start_time": time(9), "end_time": time(10)},
    ))


@router.get("/{event_id}", response_class=HTMLResponse)
def detail(
    event_id: int,
    request: Request,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    row = _event(db, event_id)
    v = _prefill(row, settings)
    if v["all_day"]:
        when = _day(v["start_date"]) + (
            f" – {_day(v['end_date'])}" if v["end_date"] != v["start_date"] else "")
        when += " · all day"
    else:
        s, e = parse_utc_str(row["start_at"]), parse_utc_str(row["end_at"])
        when = f"{_day(v['start_date'])} · {format_time(s, settings.tz)} – "
        when += (format_time(e, settings.tz) if v["end_date"] == v["start_date"]
                 else f"{_day(v['end_date'])} {format_time(e, settings.tz)}")
    calendar_name, writable = _calendar_info(db, row)
    member = next((m for m in load_members(db) if m.id == row["member_id"]), None)
    return templates.TemplateResponse(request, "partials/event_detail.html", {
        "event": row, "when": when, "calendar_name": calendar_name, "member": member,
        "editable": writable and bool(row["google_event_id"]),
    })


@router.get("/{event_id}/edit", response_class=HTMLResponse)
def edit_form(
    event_id: int,
    request: Request,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    row = _event(db, event_id)
    values = {"title": row["title"], "location": row["location"] or "",
              "color_id": _own_color_id(db, row), "calendar_id": row["calendar_id"],
              **_prefill(row, settings)}
    return templates.TemplateResponse(request, "partials/event_form.html",
                                      _form_context(db, event=row, values=values))


@router.post("", response_class=HTMLResponse)
async def create(
    request: Request,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
    transport=Depends(get_transport),
) -> Response:
    form = await request.form()
    try:
        inp = _parse(form)
        await asyncio.to_thread(writes.create, db, settings, transport,
                                str(form.get("calendar_id", "")), inp)
    except writes.WriteError as e:
        return _form_error(request, db, None, form, str(e))
    return _reload()


@router.post("/{event_id}", response_class=HTMLResponse)
async def update(
    event_id: int,
    request: Request,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
    transport=Depends(get_transport),
) -> Response:
    row = _event(db, event_id)
    form = await request.form()
    scope = _scope(form.get("scope"))
    try:
        inp = _parse(form)
        await asyncio.to_thread(writes.update, db, settings, transport, row, inp, scope)
    except writes.WriteError as e:
        return _form_error(request, db, row, form, str(e))
    return _reload()


@router.post("/{event_id}/delete", response_class=HTMLResponse)
async def delete(
    event_id: int,
    request: Request,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
    transport=Depends(get_transport),
) -> Response:
    row = _event(db, event_id)
    scope = _scope(request.query_params.get("scope"))
    try:
        await asyncio.to_thread(writes.delete, db, settings, transport, row, scope)
    except writes.WriteError as e:
        return HTMLResponse(f'<div id="event-sheet-body"><p class="error">{_esc(str(e))}</p>'
                            '<div class="sheet-actions"><button type="button" class="btn" '
                            'data-close>Close</button></div></div>')
    return _reload()


# ---------- helpers ----------

def _scope(raw) -> writes.Scope:
    return raw if raw in ("following", "series") else "one"


def _parse(form) -> writes.EventInput:
    def get(name: str) -> str:
        return str(form.get(name, "")).strip()

    try:
        all_day = get("all_day") in ("on", "1", "true")
        start_date = date.fromisoformat(get("start_date"))
        end_date = date.fromisoformat(get("end_date") or get("start_date"))
        start_time = None if all_day else time.fromisoformat(get("start_time"))
        end_time = None if all_day else time.fromisoformat(get("end_time"))
    except ValueError as e:
        raise writes.WriteError("Check the date and times") from e
    if not all_day and end_date < start_date:
        end_date = start_date
    return writes.EventInput(
        title=get("title")[:200], all_day=all_day, start_date=start_date, end_date=end_date,
        start_time=start_time, end_time=end_time, location=get("location")[:200] or None,
        color_id=get("color") or None,
    )


def _form_error(request: Request, db: sqlite3.Connection, row, form, message: str):
    values = {
        "title": form.get("title", ""), "location": form.get("location", ""),
        "color_id": form.get("color") or None, "calendar_id": form.get("calendar_id"),
        "all_day": form.get("all_day") == "on", "start_date": form.get("start_date"),
        "end_date": form.get("end_date"), "start_time": form.get("start_time"),
        "end_time": form.get("end_time"),
    }
    return templates.TemplateResponse(request, "partials/event_form.html", _form_context(
        db, event=row, values=values, error=message, scope=form.get("scope", "one")))


def _calendar_info(db: sqlite3.Connection, row: sqlite3.Row) -> tuple[str, bool]:
    if row["source"] == "google":
        cal = db.execute("SELECT summary, access_role FROM google_calendars WHERE id = ?",
                         (row["calendar_id"],)).fetchone()
        if cal:
            return cal["summary"], cal["access_role"] in writes.WRITABLE_ROLES
    if row["source"] == "ics" and row["calendar_id"]:
        cal = db.execute("SELECT name FROM ics_calendars WHERE id = ?",
                         (int(row["calendar_id"].split(":", 1)[1]),)).fetchone()
        if cal:
            return cal["name"], False
    return {"sample": "Sample data"}.get(row["source"], "Calendar"), False


def _own_color_id(db: sqlite3.Connection, row: sqlite3.Row) -> str | None:
    """The event's own Google color (not one inherited from its calendar)."""
    raw = db.execute(
        "SELECT color_id FROM google_events WHERE calendar_id = ? AND event_id IN (?, ?)"
        " ORDER BY event_id = ? DESC LIMIT 1",
        (row["calendar_id"], row["google_event_id"], row["series_id"] or "",
         row["google_event_id"]),
    ).fetchone()
    return raw["color_id"] if raw and raw["color_id"] in EVENT_COLORS else None


def _day(d: date) -> str:
    return f"{d:%a %b} {d.day}"


def _esc(text: str) -> str:
    return escape(text)

