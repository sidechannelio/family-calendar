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

    @property
    def ink(self) -> str:
        return ink_for(self.color)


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
    color_override: str | None = None  # e.g. the event's own Google color
    source: str | None = None
    calendar_id: str | None = None
    google_event_id: str | None = None
    series_id: str | None = None

    @property
    def color(self) -> str:
        if self.color_override:
            return self.color_override
        return self.member.color if self.member else FAMILY_COLOR

    @property
    def ink(self) -> str:
        """Readable text color on top of the solid event color."""
        return ink_for(self.color)

    @property
    def editable(self) -> bool:
        return self.source == "google" and bool(self.google_event_id)


def ink_for(hex_color: str) -> str:
    """Dark text on light colors (e.g. Google's "Banana"), white text otherwise."""
    try:
        r, g, b = (int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    except (ValueError, IndexError):
        return "#FFFFFF"

    def lin(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    luminance = 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)
    return "#1F2328" if luminance > 0.35 else "#FFFFFF"
