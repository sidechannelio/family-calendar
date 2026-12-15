from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from app.deps import get_db

router = APIRouter()


@router.get("/healthz")
def healthz(db: sqlite3.Connection = Depends(get_db)) -> JSONResponse:
    try:
        db.execute("SELECT 1").fetchone()
    except sqlite3.Error:
        return JSONResponse({"status": "error", "db": "unavailable"}, status_code=503)
    return JSONResponse({"status": "ok", "db": "ok"})
