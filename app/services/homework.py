"""Homework for one student: group items into today / upcoming / overdue, describe sync
freshness, count what's due for each student's tab, and the status/review rules."""

from __future__ import annotations

import secrets
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo

from app.models import Member
from app.services.timeutil import format_time, parse_utc_str, to_utc_str
from app.sync.canvas import SOURCE as CANVAS
from app.sync.canvas import item_link, short_course

_STATUS_JOIN = (
    "homework_status st ON st.member_id = h.member_id AND st.item_key = h.item_key"
)
_VISIBLE = "(h.in_feed = 1 OR h.source = 'manual')"
# Whether a parent reviews an item: its feed's setting; hand-added items are reviewed
# unless every one of the student's feeds has review off (none at all: reviewed).
_NEEDS_REVIEW = (
    "COALESCE((SELECT f.needs_review FROM homework_feeds f WHERE f.id = h.feed_id),"
    " (SELECT MAX(f.needs_review) FROM homework_feeds f WHERE f.member_id = h.member_id), 1)"
)
# Past due before its feed was added, with nobody having said yet whether it was done: kept
# out of Overdue until a parent goes through the feed's "Already done?" list.
_CATCH_UP = (
    "(NOT EXISTS (SELECT 1 FROM homework_status s"
    "  WHERE s.member_id = h.member_id AND s.item_key = h.item_key)"
    " AND EXISTS (SELECT 1 FROM homework_feeds f"
    "  WHERE f.id = h.feed_id AND h.due_date < f.catch_up_before))"
)

SUBMITTED, BLOCKED, LOCKED, EXPIRED, COMPLETED = (
    "submitted", "blocked", "locked", "expired", "completed")
STATUS_LABELS = {
    SUBMITTED: "Waiting for review",
    BLOCKED: "Blocked",
    LOCKED: "Locked",
    EXPIRED: "Expired",
    COMPLETED: "Completed",
}
# What a student can choose. Past-due items get the extra statuses; Blocked and Locked
# also need "I emailed my teacher". Only a parent can mark Completed.
STUDENT_STATUSES = (SUBMITTED,)
OVERDUE_STATUSES = (SUBMITTED, BLOCKED, LOCKED, EXPIRED)
NEEDS_EMAIL = (BLOCKED, LOCKED)
# Statuses that keep a past-due item on screen even after the overdue window, until a
# parent deals with it.
STICKY = (SUBMITTED, BLOCKED, LOCKED)
STUDENT, PARENT = "student", "parent"


class StatusError(ValueError):
    pass


@dataclass(frozen=True)
class HomeworkItem:
    id: int
    member_id: int
    item_key: str
    title: str
    course: str | None
    due_date: date
    due_time: str | None  # "10:02 AM" when Canvas gives a time
    manual: bool
    url: str | None
    status: str | None = None
    status_at: datetime | None = None  # UTC, when the status was last set
    emailed_teacher: bool = False
    needs_review: bool = True  # False: checking marks it Completed, no parent step

    @property
    def done(self) -> bool:
        return self.status == COMPLETED

    @property
    def status_label(self) -> str:
        return STATUS_LABELS.get(self.status or "", "")


@dataclass(frozen=True)
class SyncInfo:
    label: str
    warning: bool  # data may be out of date


@dataclass(frozen=True)
class CatchUp:
    """A feed whose "Already done?" list is still waiting for a parent."""
    feed_id: int
    member_id: int
    count: int


@dataclass
class HomeworkPanel:
    overdue: list[HomeworkItem] = field(default_factory=list)
    today: list[HomeworkItem] = field(default_factory=list)
    upcoming: list[tuple[date, list[HomeworkItem]]] = field(default_factory=list)
    sync: SyncInfo | None = None
    catch_up: list[CatchUp] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not (self.overdue or self.today or self.upcoming)


@dataclass(frozen=True)
class StudentTab:
    member: Member
    due: int  # items due today or overdue that nobody has acted on yet
    overdue: int


@dataclass(frozen=True)
class HistoryEntry:
    status: str | None
    emailed_teacher: bool
    at: datetime
    by: str

    @property
    def label(self) -> str:
        if self.status is None:
            return "Sent back" if self.by == PARENT else "Un-checked"
        return STATUS_LABELS[self.status] if self.status != SUBMITTED else "Submitted"


def _select(where: str) -> str:
    return (
        "SELECT h.*, st.status, st.updated_at AS status_at, st.emailed_teacher,"
        f" {_NEEDS_REVIEW} AS needs_review"
        f" FROM homework h LEFT JOIN {_STATUS_JOIN} WHERE {where}"
    )


def load_panel(
    conn: sqlite3.Connection,
    member_id: int,
    today: date,
    tz: tzinfo,
    *,
    overdue_days: int,
    upcoming_days: int,
) -> HomeworkPanel:
    first = (today - timedelta(days=overdue_days)).isoformat()
    last = (today + timedelta(days=upcoming_days)).isoformat()
    sticky = ", ".join(f"'{s}'" for s in STICKY)
    rows = conn.execute(
        _select(f"h.member_id = ? AND {_VISIBLE} AND NOT {_CATCH_UP} AND h.due_date <= ?"
                f" AND (h.due_date >= ? OR st.status IN ({sticky}))")
        + " ORDER BY h.due_date, h.due_at IS NULL, h.due_at, h.title",
        (member_id, last, first),
    ).fetchall()

    panel = HomeworkPanel()
    upcoming: dict[date, list[HomeworkItem]] = {}
    for r in rows:
        item = _item(r, tz)
        if item.due_date < today:
            # Finished or given-up past work drops off.
            if item.status not in (COMPLETED, EXPIRED):
                panel.overdue.append(item)
        elif item.due_date == today:
            panel.today.append(item)
        else:
            upcoming.setdefault(item.due_date, []).append(item)
    panel.upcoming = sorted(upcoming.items())
    panel.catch_up = [c for c in catch_ups(conn, today, overdue_days=overdue_days)
                      if c.member_id == member_id]
    return panel


def catch_ups(conn: sqlite3.Connection, today: date, *, overdue_days: int) -> list[CatchUp]:
    """Feeds with an unanswered "Already done?" list. Like Overdue, it only goes back
    `overdue_days`, so a list nobody answers empties as its items get that old."""
    rows = conn.execute(
        "SELECT h.feed_id, h.member_id, COUNT(*) AS n FROM homework h"
        f" WHERE {_VISIBLE} AND {_CATCH_UP} AND h.due_date >= ?"
        " GROUP BY h.feed_id, h.member_id ORDER BY h.feed_id",
        ((today - timedelta(days=overdue_days)).isoformat(),),
    )
    return [CatchUp(r["feed_id"], r["member_id"], r["n"]) for r in rows]


def catch_up_items(conn: sqlite3.Connection, feed_id: int, today: date, tz: tzinfo, *,
                   overdue_days: int) -> list[HomeworkItem]:
    """The feed's "Already done?" list, most recent first."""
    rows = conn.execute(
        _select(f"h.feed_id = ? AND {_VISIBLE} AND {_CATCH_UP} AND h.due_date >= ?")
        + " ORDER BY h.due_date DESC, h.course, h.title",
        (feed_id, (today - timedelta(days=overdue_days)).isoformat()),
    ).fetchall()
    return [_item(r, tz) for r in rows]


def finish_catch_up(conn: sqlite3.Connection, feed_id: int, items: list[HomeworkItem],
                    done: set[int], *, today: date, now: datetime) -> None:
    """A parent's answer: the items in `done` are completed, everything else the feed was
    holding back becomes ordinary overdue work."""
    for item in items:
        if item.id in done:
            set_status(conn, item, COMPLETED, today=today, parent=True, now=now)
    with conn:
        conn.execute("UPDATE homework_feeds SET catch_up_before = NULL WHERE id = ?", (feed_id,))


def load_month(
    conn: sqlite3.Connection, member_id: int, first: date, last: date, tz: tzinfo
) -> dict[date, list[HomeworkItem]]:
    """Everything due first..last (inclusive) by due date, whatever its status."""
    rows = conn.execute(
        _select(f"h.member_id = ? AND {_VISIBLE} AND h.due_date BETWEEN ? AND ?")
        + " ORDER BY h.due_date, h.due_at IS NULL, h.due_at, h.title",
        (member_id, first.isoformat(), last.isoformat()),
    ).fetchall()
    by_day: dict[date, list[HomeworkItem]] = {}
    for r in rows:
        item = _item(r, tz)
        by_day.setdefault(item.due_date, []).append(item)
    return by_day


def month_state(item: HomeworkItem, today: date) -> str:
    """CSS state for the month grid: the status, or 'late' / 'todo' when there's none."""
    if item.status:
        return item.status
    return "late" if item.due_date < today else "todo"


def student_tabs(
    conn: sqlite3.Connection, today: date, *, overdue_days: int
) -> list[StudentTab]:
    """One tab per student, counting items due today or overdue with no status yet."""
    rows = conn.execute(
        "SELECT m.id, m.name, m.color,"
        " COUNT(h.id) FILTER (WHERE h.due_date = ?) AS today,"
        " COUNT(h.id) FILTER (WHERE h.due_date < ?) AS overdue"
        " FROM members m LEFT JOIN homework h ON h.member_id = m.id"
        f"  AND {_VISIBLE} AND h.due_date BETWEEN ? AND ?"
        "  AND NOT EXISTS (SELECT 1 FROM homework_status st"
        "   WHERE st.member_id = h.member_id AND st.item_key = h.item_key)"
        f"  AND NOT {_CATCH_UP}"
        " WHERE m.is_student = 1 GROUP BY m.id ORDER BY m.sort_order, m.name",
        (today.isoformat(), today.isoformat(),
         (today - timedelta(days=overdue_days)).isoformat(), today.isoformat()),
    ).fetchall()
    return [StudentTab(Member(r["id"], r["name"], r["color"]), r["today"] + r["overdue"],
                       r["overdue"]) for r in rows]


def load_completed(
    conn: sqlite3.Connection, member_id: int, tz: tzinfo, limit: int = 100
) -> list[HomeworkItem]:
    """Completed items (by a parent, or by the student where there's no review), most
    recent first, so a mistake can be undone."""
    rows = conn.execute(
        _select(f"h.member_id = ? AND {_VISIBLE} AND st.status = '{COMPLETED}'")
        + " ORDER BY st.updated_at DESC, h.title LIMIT ?",
        (member_id, limit),
    ).fetchall()
    return [_item(r, tz) for r in rows]


def review_queue(
    conn: sqlite3.Connection, tz: tzinfo, now: datetime, expired_days: int = 14
) -> list[tuple[Member, dict[str, list[HomeworkItem]]]]:
    """For the parent review page, per student: items waiting for review, Blocked/Locked
    items, and items marked Expired recently."""
    since = to_utc_str(now - timedelta(days=expired_days))
    rows = conn.execute(
        _select(f"{_VISIBLE} AND {_NEEDS_REVIEW} = 1"
                f" AND (st.status IN ('{SUBMITTED}', '{BLOCKED}', '{LOCKED}')"
                f" OR (st.status = '{EXPIRED}' AND st.updated_at >= ?))")
        + " ORDER BY h.due_date, h.title",
        (since,),
    ).fetchall()
    members = {m.id: m for m in _students(conn)}
    queue: dict[int, dict[str, list[HomeworkItem]]] = {}
    for r in rows:
        if r["member_id"] not in members:
            continue
        group = {SUBMITTED: "submitted", EXPIRED: "expired"}.get(r["status"], "stuck")
        queue.setdefault(r["member_id"], {"submitted": [], "stuck": [], "expired": []})
        queue[r["member_id"]][group].append(_item(r, tz))
    return [(members[mid], queue[mid]) for mid in members if mid in queue]


def review_count(conn: sqlite3.Connection) -> int:
    """Items waiting for a parent: submitted, blocked or locked."""
    return conn.execute(
        f"SELECT COUNT(*) FROM homework h JOIN {_STATUS_JOIN}"
        f" WHERE {_VISIBLE} AND {_NEEDS_REVIEW} = 1"
        f" AND st.status IN ('{SUBMITTED}', '{BLOCKED}', '{LOCKED}')"
    ).fetchone()[0]


def _students(conn: sqlite3.Connection) -> list[Member]:
    rows = conn.execute("SELECT id, name, color FROM members WHERE is_student = 1"
                        " ORDER BY sort_order, name")
    return [Member(r["id"], r["name"], r["color"]) for r in rows]


def get_item(conn: sqlite3.Connection, item_id: int, tz: tzinfo) -> HomeworkItem | None:
    row = conn.execute(_select("h.id = ?"), (item_id,)).fetchone()
    return _item(row, tz) if row else None


def history(conn: sqlite3.Connection, item: HomeworkItem) -> list[HistoryEntry]:
    rows = conn.execute(
        "SELECT status, emailed_teacher, at, by FROM homework_status_log"
        " WHERE member_id = ? AND item_key = ? ORDER BY at DESC, id DESC",
        (item.member_id, item.item_key),
    )
    return [HistoryEntry(r["status"], bool(r["emailed_teacher"]), parse_utc_str(r["at"]),
                         r["by"]) for r in rows]


def _item(r: sqlite3.Row, tz: tzinfo) -> HomeworkItem:
    return HomeworkItem(
        id=r["id"],
        member_id=r["member_id"],
        item_key=r["item_key"],
        title=r["title"],
        course=short_course(r["course"]) if r["source"] == CANVAS else r["course"],
        due_date=date.fromisoformat(r["due_date"]),
        due_time=format_time(parse_utc_str(r["due_at"]), tz) if r["due_at"] else None,
        manual=r["source"] == "manual",
        url=item_link(r["url"]) if r["source"] == CANVAS else r["url"],
        status=r["status"],
        status_at=parse_utc_str(r["status_at"]) if r["status_at"] else None,
        emailed_teacher=bool(r["emailed_teacher"]),
        needs_review=bool(r["needs_review"]),
    )


def allowed_statuses(item: HomeworkItem, today: date, parent: bool) -> tuple[str, ...]:
    """Statuses this person may set on this item (None, "to do", is always allowed for a
    parent, and for a student unless a parent already completed it). Without parent
    review there's just done or not."""
    if not item.needs_review:
        return (COMPLETED,)
    if parent:
        base = OVERDUE_STATUSES if item.due_date < today else STUDENT_STATUSES
        return (*base, COMPLETED)
    if item.status == COMPLETED:
        return ()
    return OVERDUE_STATUSES if item.due_date < today else STUDENT_STATUSES


def set_status(
    conn: sqlite3.Connection,
    item: HomeworkItem,
    status: str | None,
    *,
    today: date,
    parent: bool,
    emailed_teacher: bool = False,
    now: datetime,
) -> None:
    """Change an item's status (None = back to to-do), enforcing who may do what, and log it.
    Raises StatusError with a message for the screen."""
    if not parent and item.status == COMPLETED and item.needs_review:
        raise StatusError("A parent already checked this one")
    if status is not None and status not in allowed_statuses(item, today, parent):
        if status == COMPLETED:
            raise StatusError("Only a parent can mark homework completed")
        raise StatusError("That status is only for past-due work")
    if status in NEEDS_EMAIL and not emailed_teacher:
        raise StatusError("Email your teacher first, then tick “I emailed my teacher”")
    emailed = status in NEEDS_EMAIL and emailed_teacher
    if status == item.status and emailed == item.emailed_teacher:
        return
    key = (item.member_id, item.item_key)
    stamp = to_utc_str(now)
    by = PARENT if parent else STUDENT
    with conn:
        if status is None:
            conn.execute("DELETE FROM homework_status WHERE member_id = ? AND item_key = ?", key)
        else:
            conn.execute(
                "INSERT INTO homework_status (member_id, item_key, status, emailed_teacher,"
                " updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (member_id, item_key) DO UPDATE SET status = excluded.status,"
                " emailed_teacher = excluded.emailed_teacher,"
                " updated_at = excluded.updated_at, updated_by = excluded.updated_by",
                (*key, status, int(emailed), stamp, by),
            )
        conn.execute(
            "INSERT INTO homework_status_log (member_id, item_key, status, emailed_teacher, at,"
            " by) VALUES (?, ?, ?, ?, ?, ?)",
            (*key, status, int(emailed), stamp, by),
        )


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
        for table in ("homework_status", "homework_status_log"):
            conn.execute(f"DELETE FROM {table} WHERE member_id = ? AND item_key = ?",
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


def set_feed_review(conn: sqlite3.Connection, feed_id: int, needs_review: bool,
                    now: datetime) -> None:
    """Turn parent review on or off for a feed. Turning it off counts work that was
    waiting for review as done (the student said it was turned in); it's logged as the
    parent's change."""
    stamp = to_utc_str(now)
    with conn:
        conn.execute("UPDATE homework_feeds SET needs_review = ? WHERE id = ?",
                     (int(needs_review), feed_id))
        if needs_review:
            return
        waiting = conn.execute(
            "SELECT st.member_id, st.item_key FROM homework h JOIN "
            f"{_STATUS_JOIN} WHERE h.feed_id = ? AND st.status = '{SUBMITTED}'",
            (feed_id,),
        ).fetchall()
        for member_id, item_key in waiting:
            conn.execute(
                "UPDATE homework_status SET status = ?, updated_at = ?, updated_by = ?"
                " WHERE member_id = ? AND item_key = ?",
                (COMPLETED, stamp, PARENT, member_id, item_key),
            )
            conn.execute(
                "INSERT INTO homework_status_log (member_id, item_key, status, at, by)"
                " VALUES (?, ?, ?, ?, ?)",
                (member_id, item_key, COMPLETED, stamp, PARENT),
            )
