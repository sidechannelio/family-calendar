"""Generated sample events around the current week, so the UI has something to show.

Re-created on every start while SEED_SAMPLE_DATA=true; removed when it's false.
Members are referenced by position in FAMILY_MEMBERS, so no names live in the repo.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, time, timedelta, tzinfo

from app.services.timeutil import to_utc_str, week_start

SOURCE = "sample"

# (day offset from Sunday, member index or None for family, title, start, end, location)
# start/end None means all-day; an int end on an all-day item is its length in days.
_TIMED = [
    (0, None, "Pancake breakfast", time(9), time(10), None),
    (1, 0, "Team standup", time(9), time(9, 30), None),
    (1, 2, "Soccer practice", time(17, 30), time(19), "Rec center field 2"),
    (2, 1, "Dentist", time(14, 15), time(15), "Main St Dental"),
    (2, 3, "Piano lesson", time(16), time(16, 45), None),
    (3, 2, "Soccer practice", time(17, 30), time(19), "Rec center field 2"),
    (3, 0, "Haircut", time(12), time(12, 30), None),
    (4, 3, "Library book club", time(15, 30), time(16, 30), "Public library"),
    (4, 1, "Yoga", time(6, 30), time(7, 30), None),
    (5, None, "Pizza & movie night", time(18), time(21), None),
    (6, 2, "Soccer game", time(10), time(11, 30), "Rec center field 1"),
    (6, 3, "Birthday party", time(13), time(15), None),
]
_ALL_DAY = [
    (1, 3, "Spirit week: pajama day", 1),
    (3, 0, "Work trip", 3),
    (5, None, "Early dismissal", 1),
]
_OVERNIGHT = (4, 1, "Girls' night away", time(19), 1, time(11))  # Thu 7 PM -> Fri 11 AM


def seed(conn: sqlite3.Connection, tz: tzinfo, today: date) -> int:
    member_ids = [r[0] for r in conn.execute("SELECT id FROM members ORDER BY sort_order")]

    def member(idx: int | None) -> int | None:
        return member_ids[idx] if idx is not None and idx < len(member_ids) else None

    sunday = week_start(today)
    rows = []
    for offset, who, title, start, end, location in _TIMED:
        day = sunday + timedelta(days=offset)
        rows.append((member(who), title, location, 0,
                     to_utc_str(datetime.combine(day, start, tz)),
                     to_utc_str(datetime.combine(day, end, tz))))
    for offset, who, title, length in _ALL_DAY:
        day = sunday + timedelta(days=offset)
        rows.append((member(who), title, None, 1,
                     day.isoformat(), (day + timedelta(days=length)).isoformat()))
    offset, who, title, start, end_offset, end = _OVERNIGHT
    day = sunday + timedelta(days=offset)
    rows.append((member(who), title, None, 0,
                 to_utc_str(datetime.combine(day, start, tz)),
                 to_utc_str(datetime.combine(day + timedelta(days=end_offset), end, tz))))

    with conn:
        clear(conn)
        conn.executemany(
            "INSERT INTO events (source, external_id, member_id, title, location, all_day,"
            " start_at, end_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(SOURCE, f"sample-{i}", *row) for i, row in enumerate(rows)],
        )
    return len(rows)


def clear(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM events WHERE source = ?", (SOURCE,))
