"""Settings loaded from the environment / .env. Secrets use SecretStr so they never print."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Named colors chosen to stay distinguishable from across a room.
PALETTE = {
    "orange": "#F28C28",
    "red": "#D7263D",
    "blue": "#2E86DE",
    "pink": "#E754A6",
    "green": "#2BA84A",
    "purple": "#8E44AD",
    "teal": "#16A3A3",
    "yellow": "#E8B500",
}

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
_CLOCK = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")


@dataclass(frozen=True)
class MemberSpec:
    name: str
    color: str


def parse_members(raw: str) -> list[MemberSpec]:
    """Parse "Name:color,Name:color" into member specs, resolving palette names to hex."""
    members = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        name, sep, color = part.rpartition(":")
        if not sep or not name.strip():
            raise ValueError(f"FAMILY_MEMBERS entry {part!r} must look like Name:color")
        color = color.strip()
        hex_color = PALETTE.get(color.lower(), color)
        if not _HEX.match(hex_color):
            raise ValueError(f"Unknown color {color!r} for {name.strip()!r}")
        members.append(MemberSpec(name.strip(), hex_color.upper()))
    return members


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    data_dir: Path = Path("./data")
    app_timezone: str = "America/New_York"
    family_members: str = ""  # first run only; empty = start with no members (add in Settings)
    seed_sample_data: bool = True
    # "cloudflare-access": requests that came through Cloudflare must carry a valid Access
    # token (app/auth.py). Needs the team domain and the Access application's AUD tag.
    auth_mode: Literal["none", "cloudflare-access"] = "none"
    cf_access_team_domain: str = ""  # e.g. "myteam.cloudflareaccess.com"
    cf_access_aud: str = ""
    canvas_ics_url: SecretStr = SecretStr("")
    canvas_refresh_minutes: int = Field(30, ge=5)
    homework_member: str = ""  # whose homework it is; their color tints the panel
    homework_overdue_days: int = Field(7, ge=0)
    homework_upcoming_days: int = Field(7, ge=1)
    google_client_id: str = ""
    google_client_secret: SecretStr = SecretStr("")
    google_redirect_uri: str = "http://localhost:8765/auth/google/callback"
    google_refresh_minutes: int = Field(5, ge=1)
    ics_refresh_minutes: int = Field(30, ge=5)
    parent_unlock_minutes: int = Field(5, ge=1, le=60)
    # Wall display: dim at night, blank the screen while everyone sleeps (tap to wake).
    dim_enabled: bool = False
    dim_start: str = "21:00"
    dim_end: str = "06:30"
    dim_brightness: int = Field(40, ge=10, le=90)
    sleep_enabled: bool = False
    sleep_start: str = "23:00"
    sleep_end: str = "06:00"
    wake_minutes: int = Field(5, ge=1, le=120)
    screensaver_enabled: bool = True
    screensaver_minutes: int = Field(10, ge=1, le=240)
    theme: Literal["light", "dark", "system"] = "light"
    log_level: str = "info"

    @property
    def google_configured(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret.get_secret_value())

    @field_validator("app_timezone")
    @classmethod
    def _valid_tz(cls, v: str) -> str:
        ZoneInfo(v)
        return v

    @field_validator("dim_start", "dim_end", "sleep_start", "sleep_end")
    @classmethod
    def _valid_clock(cls, v: str) -> str:
        if not _CLOCK.match(v):
            raise ValueError("use a time like 21:30")
        return v

    @field_validator("cf_access_team_domain")
    @classmethod
    def _bare_domain(cls, v: str) -> str:
        return v.strip().removeprefix("https://").removeprefix("http://").strip("/")

    @model_validator(mode="after")
    def _access_configured(self) -> Settings:
        if self.auth_mode == "cloudflare-access" and not (
            self.cf_access_team_domain and self.cf_access_aud.strip()
        ):
            raise ValueError(
                "AUTH_MODE=cloudflare-access needs CF_ACCESS_TEAM_DOMAIN and CF_ACCESS_AUD"
            )
        return self

    @field_validator("family_members")
    @classmethod
    def _valid_members(cls, v: str) -> str:
        parse_members(v)
        return v

    @cached_property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.app_timezone)

    @cached_property
    def members(self) -> list[MemberSpec]:
        return parse_members(self.family_members)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "calendar.db"
