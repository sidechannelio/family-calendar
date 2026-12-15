from __future__ import annotations

import sqlite3
from pathlib import Path

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse, JSONResponse

from app.deps import get_db

router = APIRouter()

FAVICON = Path(__file__).parent.parent / "static" / "img" / "family_calendar.ico"


@router.get("/healthz")
def healthz(db: sqlite3.Connection = Depends(get_db)) -> JSONResponse:
    try:
        db.execute("SELECT 1").fetchone()
    except sqlite3.Error:
        return JSONResponse({"status": "error", "db": "unavailable"}, status_code=503)
    return JSONResponse({"status": "ok", "db": "ok"})


@router.get("/favicon.ico", include_in_schema=False)
def favicon() -> FileResponse:
    # Browsers ask for /favicon.ico on their own, even without a <link> tag.
    return FileResponse(FAVICON, media_type="image/x-icon",
                        headers={"Cache-Control": "public, max-age=86400"})
