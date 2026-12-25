"""Unlock parent mode with the PIN, and lock it again."""

from __future__ import annotations

import sqlite3
from datetime import timedelta

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.config import Settings
from app.deps import get_db, get_settings, parent_state, templates
from app.services import parent

router = APIRouter(prefix="/parent")


def set_parent_cookie(resp: Response, request: Request, token: str) -> None:
    # HttpOnly: scripts can't read it. Lax: sent on the Google sign-in redirect back to us,
    # not on cross-site form posts. Session cookie; the server decides when it expires.
    resp.set_cookie(parent.COOKIE, token, httponly=True, samesite="lax", path="/",
                    secure=request.url.scheme == "https")


PAGE_NAMES = {"/settings": "Settings", "/homework/review": "Homework review",
              "/homework/catch-up": "Already done?"}


def safe_next(raw: str) -> str:
    """Only same-site paths, so the PIN page can't be used to bounce people elsewhere."""
    if not raw.startswith("/") or raw.startswith("//") or "\\" in raw:
        return "/settings"
    return raw


@router.get("/unlock", response_class=HTMLResponse)
def unlock_page(
    request: Request, next: str = "/settings", db: sqlite3.Connection = Depends(get_db),
) -> Response:
    """Full-page PIN pad for a parent-only page; goes on to `next` once unlocked."""
    target = safe_next(next)
    state = parent_state(request, db)
    if state["unlocked"]:
        return RedirectResponse(target, status_code=303)
    return templates.TemplateResponse(request, "locked.html", {
        "parent": state, "next": target,
        "heading": PAGE_NAMES.get(target.split("?")[0], "This page"),
        "timezone": get_settings(request).app_timezone,
    })


@router.post("/unlock", response_class=HTMLResponse)
def unlock(
    request: Request,
    pin: str = Form(""),
    next: str = Form(""),
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Response:
    sessions: parent.ParentSessions = request.app.state.parent_sessions
    try:
        token = sessions.unlock(db, pin, timedelta(minutes=settings.parent_unlock_minutes))
    except parent.PinError as e:
        return templates.TemplateResponse(request, "partials/pin_pad.html",
                                          {"pin_error": str(e), "next": next})
    # Reload the page (or go on to the page that asked for the PIN) with this browser unlocked.
    headers = {"X-Location": safe_next(next)} if next else {"X-Reload": "1"}
    resp = Response(status_code=204, headers=headers)
    set_parent_cookie(resp, request, token)
    return resp


@router.post("/lock")
def lock(request: Request) -> Response:
    request.app.state.parent_sessions.lock(request.cookies.get(parent.COOKIE))
    resp = Response(status_code=204, headers={"X-Reload": "1"})
    resp.delete_cookie(parent.COOKIE, path="/")
    return resp
