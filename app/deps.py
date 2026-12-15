from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

from fastapi import Depends, Request
from fastapi.templating import Jinja2Templates

from app.config import Settings
from app.db import connect
from app.services import parent

STATIC_DIR = Path(__file__).parent / "static"
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.globals["timedelta"] = timedelta


def asset(path: str) -> str:
    """/static URL with the file's modification time, so screens (the kiosk especially)
    fetch new CSS/JS after an update instead of running a cached copy."""
    try:
        version = int((STATIC_DIR / path).stat().st_mtime)
    except OSError:
        version = 0
    return f"/static/{path}?v={version}"


templates.env.globals["asset"] = asset


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_db(request: Request) -> Iterator[sqlite3.Connection]:
    conn = connect(get_settings(request).db_path)
    try:
        yield conn
    finally:
        conn.close()


class ParentRequired(Exception):
    """Raised by require_parent; main.py turns it into a trip to the PIN pad."""


def parent_state(request: Request, db: sqlite3.Connection) -> dict:
    """{"pin_set", "unlocked"}. With no PIN set, everyone is treated as a parent."""
    pin_set = parent.pin_hash(db) is not None
    if not pin_set:
        return {"pin_set": False, "unlocked": True}
    idle = timedelta(minutes=get_settings(request).parent_unlock_minutes)
    unlocked = request.app.state.parent_sessions.check(request.cookies.get(parent.COOKIE), idle)
    return {"pin_set": True, "unlocked": unlocked}


def require_parent(request: Request, db: sqlite3.Connection = Depends(get_db)) -> None:
    if not parent_state(request, db)["unlocked"]:
        raise ParentRequired
