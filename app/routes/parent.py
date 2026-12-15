"""Unlock parent mode with the PIN, and lock it again."""

from __future__ import annotations

import sqlite3
from datetime import timedelta

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, Response

from app.config import Settings
from app.deps import get_db, get_settings, templates
from app.services import parent

router = APIRouter(prefix="/parent")


def set_parent_cookie(resp: Response, request: Request, token: str) -> None:
    # HttpOnly: scripts can't read it. Lax: sent on the Google sign-in redirect back to us,
    # not on cross-site form posts. Session cookie; the server decides when it expires.
    resp.set_cookie(parent.COOKIE, token, httponly=True, samesite="lax", path="/",
                    secure=request.url.scheme == "https")


@router.post("/unlock", response_class=HTMLResponse)
def unlock(
    request: Request,
    pin: str = Form(""),
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Response:
    sessions: parent.ParentSessions = request.app.state.parent_sessions
    try:
        token = sessions.unlock(db, pin, timedelta(minutes=settings.parent_unlock_minutes))
    except parent.PinError as e:
        return templates.TemplateResponse(request, "partials/pin_pad.html", {"pin_error": str(e)})
    # Reload the page with this browser unlocked.
    resp = Response(status_code=204, headers={"X-Reload": "1"})
    set_parent_cookie(resp, request, token)
    return resp


@router.post("/lock")
def lock(request: Request) -> Response:
    request.app.state.parent_sessions.lock(request.cookies.get(parent.COOKIE))
    resp = Response(status_code=204, headers={"X-Reload": "1"})
    resp.delete_cookie(parent.COOKIE, path="/")
    return resp
