"""Google OAuth 2.0 (web server flow) and an authorized API session.

Tokens are stored only in the google_account table in the data volume and never logged.
"""

from __future__ import annotations

import secrets
import sqlite3
import urllib.parse
from datetime import UTC, datetime, timedelta
from typing import Any

from app.config import Settings
from app.google.http import Transport, urllib_transport
from app.services.timeutil import parse_utc_str, to_utc_str

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
API_BASE = "https://www.googleapis.com/calendar/v3"
# Full calendar access: read now (M3), add/edit/delete from the screen later (M4).
SCOPES = ("https://www.googleapis.com/auth/calendar",)
STATE_TTL = timedelta(minutes=10)


class GoogleError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"Google API error {status}: {message}")
        self.status = status


class NeedsReconnect(Exception):
    """The stored grant is gone (revoked, expired or missing); the owner must sign in again."""


# ---------- sign-in ----------

def new_state(conn: sqlite3.Connection, now: datetime) -> str:
    state = secrets.token_urlsafe(32)
    with conn:
        conn.execute("DELETE FROM oauth_states WHERE created_at < ?",
                     (to_utc_str(now - STATE_TTL),))
        conn.execute("INSERT INTO oauth_states (state, created_at) VALUES (?, ?)",
                     (state, to_utc_str(now)))
    return state


def consume_state(conn: sqlite3.Connection, state: str, now: datetime) -> bool:
    """True if state was issued by us recently. Each state works once."""
    with conn:
        row = conn.execute("DELETE FROM oauth_states WHERE state = ? RETURNING created_at",
                           (state,)).fetchone()
    return row is not None and now - parse_utc_str(row[0]) <= STATE_TTL


def auth_url(settings: Settings, state: str) -> str:
    return AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": settings.google_client_id,
        "redirect_uri": settings.google_redirect_uri,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",   # we need a refresh token
        "prompt": "consent",        # ...even when re-connecting an account
        "include_granted_scopes": "true",
        "state": state,
    })


def exchange_code(
    conn: sqlite3.Connection, settings: Settings, code: str, now: datetime,
    transport: Transport = urllib_transport,
) -> None:
    resp = transport("POST", TOKEN_URL, form={
        "code": code,
        "client_id": settings.google_client_id,
        "client_secret": settings.google_client_secret.get_secret_value(),
        "redirect_uri": settings.google_redirect_uri,
        "grant_type": "authorization_code",
    })
    if resp.status != 200:
        raise GoogleError(resp.status, _error_text(resp.body))
    if "refresh_token" not in resp.body:
        raise GoogleError(400, "Google did not return a refresh token")
    with conn:
        conn.execute("DELETE FROM google_account")
        conn.execute(
            "INSERT INTO google_account (id, refresh_token, access_token,"
            " access_token_expires_at, scopes, connected_at) VALUES (1, ?, ?, ?, ?, ?)",
            (resp.body["refresh_token"], resp.body.get("access_token"),
             _expiry(now, resp.body), resp.body.get("scope"), to_utc_str(now)),
        )


def disconnect(conn: sqlite3.Connection, transport: Transport = urllib_transport) -> None:
    """Revoke the grant at Google (best effort) and forget everything synced from it."""
    row = conn.execute("SELECT refresh_token FROM google_account").fetchone()
    if row:
        try:
            transport("POST", REVOKE_URL, form={"token": row[0]})
        except OSError:
            pass  # still forget it locally
    with conn:
        conn.execute("DELETE FROM google_account")
        conn.execute("DELETE FROM google_calendars")
        conn.execute("DELETE FROM events WHERE source = 'google'")


# ---------- API session ----------

class GoogleSession:
    def __init__(
        self, conn: sqlite3.Connection, settings: Settings,
        transport: Transport = urllib_transport, now: datetime | None = None,
    ):
        self.conn = conn
        self.settings = settings
        self.transport = transport
        self.now = now or datetime.now(UTC)

    def access_token(self, force_refresh: bool = False) -> str:
        row = self.conn.execute("SELECT * FROM google_account").fetchone()
        if row is None:
            raise NeedsReconnect("No Google account connected")
        expires = row["access_token_expires_at"]
        fresh = expires and parse_utc_str(expires) > self.now + timedelta(minutes=1)
        if not force_refresh and row["access_token"] and fresh:
            return row["access_token"]

        resp = self.transport("POST", TOKEN_URL, form={
            "client_id": self.settings.google_client_id,
            "client_secret": self.settings.google_client_secret.get_secret_value(),
            "refresh_token": row["refresh_token"],
            "grant_type": "refresh_token",
        })
        if resp.status in (400, 401) and resp.body.get("error") in (
            "invalid_grant", "unauthorized_client", "invalid_client"
        ):
            message = "Google sign-in expired or was revoked; reconnect in Settings"
            with self.conn:
                self.conn.execute("UPDATE google_account SET last_error = ?", (message,))
            raise NeedsReconnect(message)
        if resp.status != 200:
            raise GoogleError(resp.status, _error_text(resp.body))
        with self.conn:
            self.conn.execute(
                "UPDATE google_account SET access_token = ?, access_token_expires_at = ?,"
                " refresh_token = COALESCE(?, refresh_token), last_error = NULL",
                (resp.body["access_token"], _expiry(self.now, resp.body),
                 resp.body.get("refresh_token")),
            )
        return resp.body["access_token"]

    def get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.request("GET", path, params=params)

    def request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        url = API_BASE + path
        resp = self.transport(method, url, headers=self._auth(), **kwargs)
        if resp.status == 401:  # token revoked or expired early: refresh once and retry
            resp = self.transport(method, url, headers=self._auth(force=True), **kwargs)
        if resp.status >= 400:
            raise GoogleError(resp.status, _error_text(resp.body))
        return resp.body

    def _auth(self, force: bool = False) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.access_token(force_refresh=force)}"}


def calendar_path(calendar_id: str, suffix: str = "") -> str:
    return f"/calendars/{urllib.parse.quote(calendar_id, safe='')}{suffix}"


def _expiry(now: datetime, body: dict[str, Any]) -> str:
    return to_utc_str(now + timedelta(seconds=int(body.get("expires_in", 3600))))


def _error_text(body: dict[str, Any]) -> str:
    err = body.get("error")
    if isinstance(err, dict):
        return str(err.get("message") or err.get("status") or err)[:300]
    return str(body.get("error_description") or err or body)[:300]
