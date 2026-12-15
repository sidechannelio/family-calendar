"""Context every full page needs: clock, tabs (with the homework badge), sync warnings,
parent mode."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

from fastapi import Request

from app.config import Settings
from app.deps import parent_state
from app.services import homework as hw
from app.services.timeutil import local_today


def page_context(
    request: Request, db: sqlite3.Connection, settings: Settings, active: str
) -> dict:
    from app.routes.settings import sync_warnings  # avoid an import cycle

    now = datetime.now(UTC)
    today = local_today(settings.tz, now)
    return {
        "active": active,
        "today": today,
        "now_label": clock_label(now.astimezone(settings.tz)),
        "timezone": settings.app_timezone,
        "hw_badge": homework_badge(db, settings, today),
        "sync_warnings": sync_warnings(db, settings, now),
        "parent": parent_state(request, db),
    }


def homework_badge(db: sqlite3.Connection, settings: Settings, today) -> dict:
    panel = hw.load_panel(db, today, settings.tz, overdue_days=settings.homework_overdue_days,
                          upcoming_days=0)
    open_today = sum(not i.done for i in panel.today)
    return {"count": open_today + len(panel.overdue), "overdue": len(panel.overdue)}


def clock_label(local: datetime) -> str:
    """'7:05 PM' (matches the client-side clock that takes over after load)."""
    return f"{local.hour % 12 or 12}:{local.minute:02d} {local:%p}"
