"""Homework panel for one student: group items into today / upcoming / overdue, describe
sync freshness, and count what's due for each student's tab."""

from __future__ import annotations

import secrets
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo

from app.models import Member
from app.services.timeutil import format_time, parse_utc_str, to_utc_str
from app.sync.canvas import SOURCE as CANVAS
from app.sync.canvas import short_course

_DONE_JOIN = "homework_done d ON d.member_id = h.member_id AND d.item_key = h.item_key"


@dataclass(frozen=True)
class HomeworkItem:
    id: int
    item_key: str
    title: str
    course: str | None
    due_date: date
    due_time: str | None  # "10:02 AM" when Canvas gives a time
    done: bool
    manual: bool
    url: str | None
    done_at: datetime | None = None  # UTC, when it was checked off


@dataclass(frozen=True)
class SyncInfo:
    label: str
    warning: bool  # data may be out of date


@dataclass
class HomeworkPanel:
    overdue: list[HomeworkItem] = field(default_factory=list)
    today: list[HomeworkItem] = field(default_factory=list)
    upcoming: list[tuple[date, list[HomeworkItem]]] = field(default_factory=list)
    sync: SyncInfo | None = None

    @property
    def empty(self) -> bool:
        return not (self.overdue or self.today or self.upcoming)


@dataclass(frozen=True)
class StudentTab:
    member: Member
    due: int  # open items due today plus overdue ones
    overdue: int


def load_panel(
    conn: sqlite3.Connection,
    member_id: int,
    today: date,
    tz: tzinfo,
    *,
    overdue_days: int,
    upcoming_days: int,
) -> HomeworkPanel:
    rows = conn.execute(
        f"SELECT h.*, d.done_at FROM homework h LEFT JOIN {_DONE_JOIN}"
        " WHERE h.member_id = ? AND (h.in_feed = 1 OR h.source = 'manual')"
        " AND h.due_date BETWEEN ? AND ?"
        " ORDER BY h.due_date, h.due_at IS NULL, h.due_at, h.title",
        (member_id, (today - timedelta(days=overdue_days)).isoformat(),
         (today + timedelta(days=upcoming_days)).isoformat()),
    ).fetchall()

    panel = HomeworkPanel()
    upcoming: dict[date, list[HomeworkItem]] = {}
    for r in rows:
        item = _item(r, tz)
        if item.due_date < today:
            if not item.done:  # finished past work just drops off
                panel.overdue.append(item)
        elif item.due_date == today:
            panel.today.append(item)
        else:
            upcoming.setdefault(item.due_date, []).append(item)
    panel.upcoming = sorted(upcoming.items())
    return panel


def student_tabs(
    conn: sqlite3.Connection, today: date, *, overdue_days: int
) -> list[StudentTab]:
    """One tab per student, with how many open items are due today or overdue."""
    rows = conn.execute(
        "SELECT m.id, m.name, m.color,"
        " COUNT(h.id) FILTER (WHERE h.due_date = ?) AS today,"
        " COUNT(h.id) FILTER (WHERE h.due_date < ?) AS overdue"
        " FROM members m LEFT JOIN homework h ON h.member_id = m.id"
        "  AND (h.in_feed = 1 OR h.source = 'manual') AND h.due_date BETWEEN ? AND ?"
        "  AND NOT EXISTS (SELECT 1 FROM homework_done d"
        "   WHERE d.member_id = h.member_id AND d.item_key = h.item_key)"
        " WHERE m.is_student = 1 GROUP BY m.id ORDER BY m.sort_order, m.name",
        (today.isoformat(), today.isoformat(),
         (today - timedelta(days=overdue_days)).isoformat(), today.isoformat()),
    ).fetchall()
    return [StudentTab(Member(r["id"], r["name"], r["color"]), r["today"] + r["overdue"],
                       r["overdue"]) for r in rows]


def load_completed(
    conn: sqlite3.Connection, member_id: int, tz: tzinfo, limit: int = 100
) -> list[HomeworkItem]:
    """Checked-off items, most recently checked first, so a mistaken tap can be undone."""
    rows = conn.execute(
        f"SELECT h.*, d.done_at FROM homework h JOIN {_DONE_JOIN}"
        " WHERE h.member_id = ? AND (h.in_feed = 1 OR h.source = 'manual')"
        " ORDER BY d.done_at DESC, h.title LIMIT ?",
        (member_id, limit),
    ).fetchall()
    return [_item(r, tz) for r in rows]


def _item(r: sqlite3.Row, tz: tzinfo) -> HomeworkItem:
    return HomeworkItem(
        id=r["id"],
        item_key=r["item_key"],
        title=r["title"],
        course=short_course(r["course"]) if r["source"] == CANVAS else r["course"],
        due_date=date.fromisoformat(r["due_date"]),
        due_time=format_time(parse_utc_str(r["due_at"]), tz) if r["due_at"] else None,
        done=r["done_at"] is not None,
        manual=r["source"] == "manual",
        url=r["url"],
        done_at=parse_utc_str(r["done_at"]) if r["done_at"] else None,
    )


def toggle_done(conn: sqlite3.Connection, item_id: int, now: datetime) -> int | None:
    """Flip an item's check mark. Returns the item's student, or None if it doesn't exist."""
    row = conn.execute("SELECT member_id, item_key FROM homework WHERE id = ?",
                       (item_id,)).fetchone()
    if row is None:
        return None
    key = (row["member_id"], row["item_key"])
    with conn:
        if conn.execute(
            "DELETE FROM homework_done WHERE member_id = ? AND item_key = ?", key
        ).rowcount == 0:
            conn.execute(
                "INSERT INTO homework_done (member_id, item_key, done_at) VALUES (?, ?, ?)",
                (*key, to_utc_str(now)),
            )
    return row["member_id"]


def add_manual(conn: sqlite3.Connection, member_id: int, title: str, course: str | None,
               due: date) -> int:
    key = f"manual:{secrets.token_hex(8)}"
    with conn:
        cur = conn.execute(
            "INSERT INTO homework (member_id, item_key, source, title, course, due_date)"
            " VALUES (?, ?, 'manual', ?, ?, ?)",
            (member_id, key, title, course, due.isoformat()),
        )
    return cur.lastrowid


def delete_manual(conn: sqlite3.Connection, item_id: int) -> int | None:
    """Delete a hand-entered item (Canvas items can't be deleted, only checked off).
    Returns the item's student, or None if there's no such manual item."""
    row = conn.execute(
        "SELECT member_id, item_key FROM homework WHERE id = ? AND source = 'manual'", (item_id,)
    ).fetchone()
    if row is None:
        return None
    with conn:
        conn.execute("DELETE FROM homework WHERE id = ?", (item_id,))
        conn.execute("DELETE FROM homework_done WHERE member_id = ? AND item_key = ?",
                     (row["member_id"], row["item_key"]))
    return row["member_id"]


def sync_info(
    conn: sqlite3.Connection, member_id: int, now: datetime, interval_minutes: int
) -> SyncInfo:
    """Freshness of a student's homework feeds; the stalest feed decides."""
    feeds = conn.execute("SELECT * FROM homework_feeds WHERE member_id = ? ORDER BY id",
                         (member_id,)).fetchall()
    if not feeds:
        return SyncInfo("No homework feed (add one in Settings)", warning=False)
    worst: SyncInfo | None = None
    worst_age = timedelta(0)
    for row in feeds:
        if row["last_attempt_at"] is None:
            info, age = SyncInfo("Waiting for first Canvas sync", warning=False), timedelta(0)
        elif row["last_success_at"] is None:
            return SyncInfo("Couldn't reach Canvas yet", warning=True)
        else:
            success = parse_utc_str(row["last_success_at"])
            age = now - success
            if row["last_error"] is not None:
                info = SyncInfo(f"Couldn't reach Canvas · showing data from {ago(age)}",
                                warning=True)
            else:
                stale = age > timedelta(minutes=interval_minutes * 2 + 5)
                info = SyncInfo(f"Updated {ago(age)}", warning=stale)
        if worst is None or (info.warning, age) > (worst.warning, worst_age):
            worst, worst_age = info, age
    return worst


def ago(delta: timedelta) -> str:
    minutes = int(delta.total_seconds() // 60)
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{minutes} min ago"
    hours = minutes // 60
    if hours < 48:
        return f"{hours} h ago"
    return f"{hours // 24} days ago"
