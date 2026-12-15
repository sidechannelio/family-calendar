from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

# Color for events not assigned to one person (shared family calendar).
FAMILY_COLOR = "#6B7280"


@dataclass(frozen=True)
class Member:
    id: int
    name: str
    color: str


@dataclass(frozen=True)
class Event:
    id: int
    title: str
    member: Member | None
    all_day: bool
    # All-day: local dates, end exclusive. Timed: aware datetimes in UTC.
    start: date | datetime
    end: date | datetime
    location: str | None = None

    @property
    def color(self) -> str:
        return self.member.color if self.member else FAMILY_COLOR
