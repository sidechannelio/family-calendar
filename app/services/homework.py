"""Homework panel: group items into overdue / today / upcoming and describe sync freshness."""

from __future__ import annotations

import secrets
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo

from app.services.timeutil import format_time, parse_utc_str, to_utc_str
from app.sync.canvas import SOURCE as CANVAS
from app.sync.canvas import short_course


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


def load_panel(
    conn: sqlite3.Connection,
    today: date,
    tz: tzinfo,
    *,
    overdue_days: int,
    upcoming_days: int,
) -> HomeworkPanel:
    rows = conn.execute(
        "SELECT h.*, d.done_at FROM homework h LEFT JOIN homework_done d USING (item_key)"
        " WHERE (h.in_feed = 1 OR h.source = 'manual') AND h.due_date BETWEEN ? AND ?"
        " ORDER BY h.due_date, h.due_at IS NULL, h.due_at, h.title",
        ((today - timedelta(days=overdue_days)).isoformat(),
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


def load_completed(conn: sqlite3.Connection, tz: tzinfo, limit: int = 100) -> list[HomeworkItem]:
    """Checked-off items, most recently checked first, so a mistaken tap can be undone."""
    rows = conn.execute(
        "SELECT h.*, d.done_at FROM homework h JOIN homework_done d USING (item_key)"
        " WHERE h.in_feed = 1 OR h.source = 'manual'"
        " ORDER BY d.done_at DESC, h.title LIMIT ?",
        (limit,),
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


def toggle_done(conn: sqlite3.Connection, item_id: int, now: datetime) -> bool:
    """Flip an item's check mark. Returns False if the item doesn't exist."""
    row = conn.execute("SELECT item_key FROM homework WHERE id = ?", (item_id,)).fetchone()
    if row is None:
        return False
    with conn:
        if conn.execute(
            "DELETE FROM homework_done WHERE item_key = ?", (row["item_key"],)
        ).rowcount == 0:
            conn.execute(
                "INSERT INTO homework_done (item_key, done_at) VALUES (?, ?)",
                (row["item_key"], to_utc_str(now)),
            )
    return True


def add_manual(conn: sqlite3.Connection, title: str, course: str | None, due: date) -> int:
    key = f"manual:{secrets.token_hex(8)}"
    with conn:
        cur = conn.execute(
            "INSERT INTO homework (item_key, source, title, course, due_date)"
            " VALUES (?, 'manual', ?, ?, ?)",
            (key, title, course, due.isoformat()),
        )
    return cur.lastrowid


def delete_manual(conn: sqlite3.Connection, item_id: int) -> bool:
    """Delete a hand-entered item (Canvas items can't be deleted, only checked off)."""
    row = conn.execute(
        "SELECT item_key FROM homework WHERE id = ? AND source = 'manual'", (item_id,)
    ).fetchone()
    if row is None:
        return False
    with conn:
        conn.execute("DELETE FROM homework WHERE id = ?", (item_id,))
        conn.execute("DELETE FROM homework_done WHERE item_key = ?", (row["item_key"],))
    return True


def sync_info(
    conn: sqlite3.Connection, configured: bool, now: datetime, interval_minutes: int
) -> SyncInfo:
    if not configured:
        return SyncInfo("Canvas feed not set up", warning=True)
    row = conn.execute("SELECT * FROM sync_status WHERE source = ?", (CANVAS,)).fetchone()
    if row is None or row["last_attempt_at"] is None:
        return SyncInfo("Waiting for first Canvas sync", warning=False)
    if row["last_success_at"] is None:
        return SyncInfo("Couldn't reach Canvas yet", warning=True)

    success = parse_utc_str(row["last_success_at"])
    age = ago(now - success)
    failed_last = row["last_error"] is not None
    stale = now - success > timedelta(minutes=interval_minutes * 2 + 5)
    if failed_last:
        return SyncInfo(f"Couldn't reach Canvas · showing data from {age}", warning=True)
    return SyncInfo(f"Updated {age}", warning=stale)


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
