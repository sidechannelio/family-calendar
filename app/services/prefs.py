"""Options edited in Settings, stored in app_settings, layered over the .env values.

The running app always reads the effective Settings from app.state.settings; saving here
rebuilds it, so changes apply without a restart. Server-level options (data folder, time
zone, AUTH_MODE, log level, sample data) stay in .env only.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from pydantic import SecretStr, ValidationError

from app.config import Settings


@dataclass(frozen=True)
class Option:
    key: str
    label: str
    kind: str  # "int" | "text" | "secret" | "bool" | "time" | "choice"
    group: str
    hint: str = ""
    unit: str = ""
    choices: tuple[tuple[str, str], ...] = ()  # (value, label) for "choice"


OPTIONS = [
    Option("theme", "Theme", "choice", "appearance",
           "Match each device uses the light or dark setting of the screen, phone or laptop.",
           choices=(("light", "Light"), ("dark", "Dark"), ("system", "Match each device"))),
    Option("google_client_id", "Client ID", "text", "google"),
    Option("google_client_secret", "Client secret", "secret", "google",
           "Stored on the server and never shown again. Leave blank to keep the current one."),
    Option("google_redirect_uri", "Redirect URI", "text", "google",
           "Must match an Authorized redirect URI on the Google OAuth client."),
    Option("google_refresh_minutes", "Check Google every", "int", "sync", unit="minutes"),
    Option("ics_refresh_minutes", "Check .ics links every", "int", "sync", unit="minutes"),
    Option("canvas_refresh_minutes", "Check the Canvas feed every", "int", "sync",
           unit="minutes"),
    Option("homework_overdue_days", "Show overdue homework from the last", "int", "homework",
           unit="days"),
    Option("homework_upcoming_days", "Show upcoming homework for the next", "int", "homework",
           unit="days"),
    Option("parent_unlock_minutes", "Relock parent mode after", "int", "parent",
           "Counted from the last parent action.", unit="minutes"),
    Option("dim_enabled", "Dim the screen at night", "bool", "screen"),
    Option("dim_start", "Dim from", "time", "screen"),
    Option("dim_end", "until", "time", "screen"),
    Option("dim_brightness", "Brightness while dimmed", "int", "screen",
           "10 (very dark) to 90.", unit="%"),
    Option("sleep_enabled", "Turn the screen off at night", "bool", "screen",
           "Blank screen; tap it to wake. Overrides dimming."),
    Option("sleep_start", "Off from", "time", "screen"),
    Option("sleep_end", "until", "time", "screen"),
    Option("wake_minutes", "After a tap, stay on for", "int", "screen",
           "Counted from the last touch.", unit="minutes"),
    Option("screensaver_enabled", "Show the screensaver when nobody's using the screen",
           "bool", "screensaver",
           "Clock, today's events and meals, weather, and the quote or riddle of the day."),
    Option("screensaver_minutes", "Start it after", "int", "screensaver",
           "Without a touch.", unit="minutes"),
]
KEYS = {o.key: o for o in OPTIONS}


class OptionsError(ValueError):
    pass


def load_overrides(conn: sqlite3.Connection) -> dict[str, str]:
    rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
    return {r["key"]: r["value"] for r in rows if r["key"] in KEYS}


def effective(base: Settings, overrides: dict[str, str]) -> Settings:
    """The .env settings with saved options applied. Raises OptionsError if invalid."""
    values = base.model_dump()
    values.update({k: v for k, v in overrides.items() if k in KEYS})
    try:
        # _env_file=None: every field is passed explicitly, so .env isn't consulted again.
        return Settings(_env_file=None, **values)
    except ValidationError as e:
        first = e.errors()[0]
        option = KEYS.get(str(first["loc"][0])) if first["loc"] else None
        label = option.label if option else "A setting"
        raise OptionsError(f"{label}: {first['msg']}") from None


def load(conn: sqlite3.Connection, base: Settings) -> Settings:
    try:
        return effective(base, load_overrides(conn))
    except OptionsError:
        # A stored value that no longer validates (e.g. a limit changed): fall back to .env.
        return base


def save(conn: sqlite3.Connection, base: Settings, form: dict[str, str]) -> Settings:
    """Validate and store submitted options; returns the new effective settings.

    Only keys present in `form` change. A blank secret keeps the stored one.
    """
    updates = {}
    for key, raw in form.items():
        option = KEYS.get(key)
        if option is None:
            continue
        value = raw.strip()
        if option.kind == "secret" and not value:
            continue
        updates[key] = value
    merged = {**load_overrides(conn), **updates}
    settings = effective(base, merged)
    with conn:
        for key, value in updates.items():
            conn.execute(
                "INSERT INTO app_settings (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE"
                " SET value = excluded.value,"
                " updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')",
                (key, value),
            )
    return settings


def display_values(settings: Settings) -> dict[str, str | bool]:
    """Current values for the form. Secrets show only whether one is set."""
    values: dict[str, str | bool] = {}
    for option in OPTIONS:
        value = getattr(settings, option.key)
        if isinstance(value, SecretStr):
            values[option.key] = bool(value.get_secret_value())
        elif isinstance(value, bool):
            values[option.key] = value
        else:
            values[option.key] = str(value)
    return values
