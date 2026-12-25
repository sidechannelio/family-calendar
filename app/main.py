from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from app import sample
from app.auth import install_auth
from app.config import Settings
from app.db import connect, migrate, seed_members
from app.deps import ParentRequired
from app.google.http import urllib_transport
from app.routes import events, health, homework, household, parent, screensaver, views
from app.routes import settings as settings_routes
from app.services import prefs, sayings, weather
from app.services.parent import ParentSessions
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
            if seed_members(conn, settings.members, settings.homework_member):
                log.info("added family members from FAMILY_MEMBERS")
            app.state.settings = prefs.load(conn, settings)
            env_url = settings.canvas_ics_url.get_secret_value()
            if env_url:
                canvas.adopt_env_feed(conn, env_url, local_today(settings.tz))
            if settings.seed_sample_data:
                count = sample.seed(conn, settings.tz, local_today(settings.tz))
                log.info("seeded %d sample events", count)
            else:
                with conn:
                    sample.clear(conn)
        finally:
            conn.close()

        def current() -> Settings:
            return app.state.settings

        tasks = []
        tasks.append(asyncio.create_task(run_periodically(
            "canvas", lambda: current().canvas_refresh_minutes * 60,
            lambda: _sync_canvas(current()),
        )))
        # Google can be configured later in Settings, so the job always runs and skips
        # itself until a client ID and secret exist.
        tasks.append(asyncio.create_task(run_periodically(
            "google", lambda: current().google_refresh_minutes * 60,
            lambda: _sync_google(current(), app.state.google_transport),
        )))
        tasks.append(asyncio.create_task(run_periodically(
            "ics", lambda: current().ics_refresh_minutes * 60, lambda: _sync_ics(current()),
        )))
        tasks.append(asyncio.create_task(run_periodically(
            "screensaver", lambda: SCREENSAVER_REFRESH_S, lambda: _refresh_screensaver(current()),
        )))
        yield
        for task in tasks:
            task.cancel()

    # No interactive API docs: nothing here is meant to be browsed except the UI.
    app = FastAPI(
        title="Family Calendar", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )
    app.state.base_settings = settings  # from .env; Settings-page options layer on top
    app.state.settings = settings  # replaced with the effective settings at startup
    app.state.parent_sessions = ParentSessions()
    app.state.google_transport = urllib_transport
    app.state.web_fetcher = None  # weather and sayings downloads; tests swap in a fake
    install_auth(app, settings)

    @app.exception_handler(ParentRequired)
    async def _parent_required(request: Request, exc: ParentRequired) -> Response:
        # Swapped fragments (fetch) can't follow a redirect into a page; tell the script to
        # reload instead, which lands on the PIN pad wherever parent mode is needed.
        if request.headers.get("X-Requested-With") == "fetch":
            return Response(status_code=403, headers={"X-Reload": "1"})
        # Pages go to the PIN pad and come back; form posts (Settings) return to Settings.
        target = request.url.path
        if request.url.query:
            target += "?" + request.url.query
        if request.method != "GET":
            target = "/settings"
        return RedirectResponse(f"/parent/unlock?next={quote(target)}", status_code=303)
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    app.include_router(health.router)
    app.include_router(views.router)
    app.include_router(homework.router)
    app.include_router(household.router)
    app.include_router(screensaver.router)
    app.include_router(parent.router)
    app.include_router(settings_routes.page_router)
    app.include_router(settings_routes.router)
    app.include_router(events.router)
    return app


def _sync_canvas(settings: Settings) -> None:
    conn = connect(settings.db_path)
    try:
        canvas.sync_all(conn, settings.tz)
    finally:
        conn.close()


def _sync_google(settings: Settings, transport) -> None:
    if not settings.google_configured:
        return
    conn = connect(settings.db_path)
    try:
        google.sync_all(conn, settings, transport)
    finally:
        conn.close()


SCREENSAVER_REFRESH_S = 30 * 60


def _refresh_screensaver(settings: Settings) -> None:
    """Weather, the sayings feed, and picking today's saying (so tomorrow can show
    today's riddle answer even if the screensaver never came on)."""
    conn = connect(settings.db_path)
    try:
        now = datetime.now(UTC)
        weather.refresh(conn, settings.app_timezone, now)
        sayings.refresh(conn, now)
        sayings.of_the_day(conn, local_today(settings.tz, now))
    finally:
        conn.close()


def _sync_ics(settings: Settings) -> None:
    conn = connect(settings.db_path)
    try:
        ics.refresh_all(conn, settings.tz)
    finally:
        conn.close()


app = create_app()
