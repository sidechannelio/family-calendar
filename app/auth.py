"""Access control hook.

Every request passes through here, so adding authentication later is a change to this
file plus a new AUTH_MODE value, not to the routes. Planned modes:
  - "cloudflare-access": verify the Cf-Access-Jwt-Assertion header against the team's keys
  - "token": a long random device token for the kiosk, stored as a cookie after first visit
"""

from __future__ import annotations

from fastapi import FastAPI

from app.config import Settings

# Paths that must stay reachable without auth (container health check, static assets, icon).
PUBLIC_PATHS = ("/healthz", "/static/", "/favicon.ico")


def install_auth(app: FastAPI, settings: Settings) -> None:
    if settings.auth_mode == "none":
        return
    raise ValueError(f"Unsupported AUTH_MODE {settings.auth_mode!r}")
