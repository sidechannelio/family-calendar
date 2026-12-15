"""Family members as managed in Settings."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

from app.config import PALETTE

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
MAX_NAME = 40


class MemberError(ValueError):
    pass


@dataclass(frozen=True)
class MemberRow:
    id: int
    name: str
    color: str
    is_student: bool


def list_all(conn: sqlite3.Connection) -> list[MemberRow]:
    rows = conn.execute(
        "SELECT id, name, color, is_student FROM members ORDER BY sort_order, name"
    )
    return [MemberRow(r["id"], r["name"], r["color"], bool(r["is_student"])) for r in rows]


def _clean(conn: sqlite3.Connection, name: str, color: str, member_id: int | None) -> tuple:
    name = " ".join(name.split())
    if not name:
        raise MemberError("Enter a name")
    if len(name) > MAX_NAME:
        raise MemberError(f"Names can be up to {MAX_NAME} characters")
    color = PALETTE.get(color.strip().lower(), color.strip())
    if not _HEX.match(color):
        raise MemberError("Pick a color")
    clash = conn.execute("SELECT id FROM members WHERE name = ? COLLATE NOCASE AND id IS NOT ?",
                         (name, member_id)).fetchone()
    if clash:
        raise MemberError(f"There's already someone named {name}")
    return name, color.upper()


def add(conn: sqlite3.Connection, name: str, color: str, is_student: bool) -> int:
    name, color = _clean(conn, name, color, None)
    with conn:
        order = conn.execute("SELECT COALESCE(MAX(sort_order), -1) + 1 FROM members").fetchone()[0]
        cur = conn.execute(
            "INSERT INTO members (name, color, sort_order, is_student) VALUES (?, ?, ?, ?)",
            (name, color, order, int(is_student)),
        )
    return cur.lastrowid


def update(conn: sqlite3.Connection, member_id: int, name: str, color: str,
           is_student: bool) -> None:
    name, color = _clean(conn, name, color, member_id)
    with conn:
        conn.execute("UPDATE members SET name = ?, color = ?, is_student = ? WHERE id = ?",
                     (name, color, int(is_student), member_id))


def delete(conn: sqlite3.Connection, member_id: int) -> None:
    # Their events and calendars fall back to "Family" (ON DELETE SET NULL).
    with conn:
        conn.execute("DELETE FROM members WHERE id = ?", (member_id,))


def move(conn: sqlite3.Connection, member_id: int, step: int) -> None:
    """Move a member up (-1) or down (+1) in the list, renumbering everyone."""
    ids = [m.id for m in list_all(conn)]
    if member_id not in ids:
        return
    i = ids.index(member_id)
    j = max(0, min(len(ids) - 1, i + step))
    ids.insert(j, ids.pop(i))
    with conn:
        for order, mid in enumerate(ids):
            conn.execute("UPDATE members SET sort_order = ? WHERE id = ?", (order, mid))


def exists(conn: sqlite3.Connection, member_id: int) -> bool:
    return conn.execute("SELECT 1 FROM members WHERE id = ?", (member_id,)).fetchone() is not None
