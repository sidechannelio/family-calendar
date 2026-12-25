"""Splitting a recurring series in two at one occurrence ("this and following events").

Pure date and rule arithmetic, no Google calls. Everything is worked out in the series' own
time zone as wall-clock times, the way recurrence.expand does it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from dateutil.rrule import rrulestr

from app.services.recurrence import _normalize, expand

_CHECK_AHEAD = timedelta(days=3 * 366)


class SplitError(ValueError):
    """This series can't be split safely."""


@dataclass(frozen=True)
class Split:
    before: list[str] | None  # recurrence for the old series; None = nothing is left of it
    after: list[str]          # recurrence for the new series


def shifted(original: date | datetime, tz_name: str | None, new_time: time | None
            ) -> date | datetime:
    """Where an occurrence of the old series falls in the new one: the same day, at the new
    series' time. All-day occurrences don't move."""
    if not isinstance(original, datetime):
        return original
    tz = ZoneInfo(tz_name)
    return datetime.combine(original.astimezone(tz).date(), new_time, tz).astimezone(UTC)


def split(lines: list[str], start: date | datetime, tz_name: str | None,
          at: date | datetime, new_time: time | None,
          cancelled: list[date | datetime]) -> Split:
    """Split at the occurrence whose original start is `at`. The new series runs at
    `new_time` (local; None for all-day). `cancelled` are later occurrences deleted one by
    one: the new series skips them."""
    timed = isinstance(start, datetime)
    tz = ZoneInfo(tz_name) if timed else None

    def naive(d: date | datetime) -> datetime:
        return d.astimezone(tz).replace(tzinfo=None) if timed else datetime.combine(d, time())

    def stamp(d: datetime) -> str:
        return (d.replace(tzinfo=tz).astimezone(UTC).strftime("%Y%m%dT%H%M%SZ") if timed
                else d.strftime("%Y%m%d"))

    def dates(name: str, values: list[datetime]) -> list[str]:
        head = name if timed else f"{name};VALUE=DATE"
        return [f"{head}:{','.join(stamp(v) for v in sorted(set(values)))}"] if values else []

    def moved(d: datetime) -> datetime:
        return datetime.combine(d.date(), new_time) if timed else d

    names = [line.partition(":")[0].split(";")[0].upper() for line in lines]
    if names.count("RRULE") != 1 or set(names) - {"RRULE", "EXDATE", "RDATE"}:
        raise SplitError("unusual repeat rule")
    parts = [tuple(p.split("=", 1)) for p in lines[names.index("RRULE")]
             .partition(":")[2].split(";") if "=" in p]
    rule = {k.upper(): v for k, v in parts}
    if rule.get("FREQ", "").upper() not in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY"):
        raise SplitError("unusual repeat rule")

    (normal,), exdates, rdates = _normalize(lines, tz)
    cut = naive(at)
    earlier: list[datetime] = []
    on_rule = False
    occurrences = iter(rrulestr(normal, dtstart=naive(start)))
    for d in occurrences:
        if d >= cut:
            on_rule = d == cut
            break
        earlier.append(d)
    if not on_rule:
        raise SplitError("that date isn't part of the repeat rule")

    base = [f"{k}={v}" for k, v in parts if k.upper() not in ("COUNT", "UNTIL")]
    until = cut - (timedelta(seconds=1) if timed else timedelta(days=1))
    before = [f"RRULE:{';'.join([*base, f'UNTIL={stamp(until)}'])}",
              *dates("EXDATE", [d for d in exdates if d < cut]),
              *dates("RDATE", [d for d in rdates if d < cut])]
    if not (set(earlier) - set(exdates)) and not any(d < cut for d in rdates):
        before = None

    if "COUNT" in rule:
        base.append(f"COUNT={int(rule['COUNT']) - len(earlier)}")
    elif "UNTIL" in rule:
        # To the end of the last day, so a later time of day doesn't lose the last event.
        last = max([cut, *occurrences])
        base.append("UNTIL=" + stamp(datetime.combine(last.date(), time(23, 59, 59))
                                     if timed else last))
    skipped = [d for d in exdates if d >= cut] + [naive(c) for c in cancelled]
    after = [f"RRULE:{';'.join(base)}", *dates("EXDATE", [moved(d) for d in skipped]),
             *dates("RDATE", [moved(d) for d in rdates if d >= cut])]

    # Never send Google a split that adds or loses a day.
    first = naive(start)
    horizon = cut + _CHECK_AHEAD

    def days(rules: list[str], begin: datetime) -> list[date]:
        s = begin.replace(tzinfo=tz).astimezone(UTC) if timed else begin.date()
        found = expand(rules, s, s, tz_name, (first - timedelta(days=2)).replace(tzinfo=UTC),
                       horizon.replace(tzinfo=UTC))
        local = [(o.start.astimezone(tz).date() if timed else o.start) for o in found]
        return sorted(d for d in local if d < horizon.date() - timedelta(days=2))

    gone = [naive(c).date() for c in cancelled]
    want = [d for d in days(lines, first) if d not in gone]
    got = sorted((days(before, first) if before else []) + days(after, moved(cut)))
    if want != got:
        raise SplitError("the two halves don't add up")
    return Split(before, after)
