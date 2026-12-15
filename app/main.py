from __future__ import annotations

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
from app.routes import health, views
from app.services.timeutil import local_today

log = logging.getLogger("family_calendar")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    logging.basicConfig(
        level=settings.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )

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
        yield

    # No interactive API docs: nothing here is meant to be browsed except the UI.
    app = FastAPI(
        title="Family Calendar", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )
    app.state.settings = settings
    install_auth(app, settings)
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    app.include_router(health.router)
    app.include_router(views.router)
    return app


app = create_app()
