from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app import sample
from app.auth import install_auth
from app.config import Settings
from app.db import connect, migrate, sync_members
from app.google.http import urllib_transport
from app.routes import events, health, homework, views
from app.routes import settings as settings_routes
from app.services.timeutil import local_today
from app.sync import canvas, google, ics
from app.sync.scheduler import run_periodically

log = logging.getLogger("family_calendar")


class _RedactAuthQueries(logging.Filter):
    """Keep OAuth codes and states out of uvicorn's access log."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str):
            path = args[2]
            if path.startswith("/auth/") and "?" in path:
                record.args = (*args[:2], path.split("?", 1)[0] + "?<redacted>", *args[3:])
        return True


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    logging.basicConfig(
        level=settings.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    access_log = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, _RedactAuthQueries) for f in access_log.filters):
        access_log.addFilter(_RedactAuthQueries())

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        conn = connect(settings.db_path)
        try:
            applied = migrate(conn)
            if applied:
                log.info("applied migrations: %s", ", ".join(applied))
            sync_members(conn, settings.members)
            if settings.seed_sample_data:
                count = sample.seed(conn, settings.tz, local_today(settings.tz))
                log.info("seeded %d sample events", count)
            else:
                with conn:
                    sample.clear(conn)
        finally:
            conn.close()

        tasks = []
        url = settings.canvas_ics_url.get_secret_value()
        if url:
            tasks.append(asyncio.create_task(run_periodically(
                "canvas", settings.canvas_refresh_minutes * 60,
                lambda: _sync_canvas(settings, url),
            )))
        else:
            log.info("CANVAS_ICS_URL not set; homework sync disabled")
        if settings.google_configured:
            tasks.append(asyncio.create_task(run_periodically(
                "google", settings.google_refresh_minutes * 60,
                lambda: _sync_google(settings, app.state.google_transport),
            )))
        else:
            log.info("GOOGLE_CLIENT_ID/SECRET not set; Google Calendar sync disabled")
        tasks.append(asyncio.create_task(run_periodically(
            "ics", settings.ics_refresh_minutes * 60, lambda: _sync_ics(settings),
        )))
        yield
        for task in tasks:
            task.cancel()

    # No interactive API docs: nothing here is meant to be browsed except the UI.
    app = FastAPI(
        title="Family Calendar", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )
    app.state.settings = settings
    app.state.google_transport = urllib_transport
    install_auth(app, settings)
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    app.include_router(health.router)
    app.include_router(views.router)
    app.include_router(homework.router)
    app.include_router(settings_routes.router)
    app.include_router(events.router)
    return app


def _sync_canvas(settings: Settings, url: str) -> None:
    conn = connect(settings.db_path)
    try:
        canvas.sync_once(conn, url, settings.tz)
    finally:
        conn.close()


def _sync_google(settings: Settings, transport) -> None:
    conn = connect(settings.db_path)
    try:
        google.sync_all(conn, settings, transport)
    finally:
        conn.close()


def _sync_ics(settings: Settings) -> None:
    conn = connect(settings.db_path)
    try:
        ics.refresh_all(conn, settings.tz)
    finally:
        conn.close()


app = create_app()
