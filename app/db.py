"""SQLite access and a minimal forward-only migration runner (plain .sql files)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from app.config import MemberSpec

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    # FastAPI may run a request's dependency and handler on different threadpool threads.
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def migrate(conn: sqlite3.Connection, until: str | None = None) -> list[str]:
    """Apply unapplied migrations in filename order. Returns the versions applied.
    `until` stops before the first version at or after it (tests of upgrades use it)."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        " version TEXT PRIMARY KEY,"
        " applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')))"
    )
    applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
    newly_applied = []
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        version = path.stem
        if until is not None and version >= until:
            break
        if version in applied:
            continue
        # executescript commits any open transaction first; wrap each file in its own.
        conn.executescript(
            f"BEGIN;\n{path.read_text()}\n"
            f"INSERT INTO schema_migrations (version) VALUES ('{version}');\nCOMMIT;"
        )
        newly_applied.append(version)
    return newly_applied


def seed_members(conn: sqlite3.Connection, specs: list[MemberSpec], student: str = "") -> bool:
    """Fill the members table from config the first time. After that, Settings owns the list
    (even if every member is removed later, they aren't re-added on restart).

    `student` (HOMEWORK_MEMBER) is flagged as a student if nobody is flagged yet.
    Returns True if members were added.
    """
    added = False
    with conn:
        seeded = conn.execute("SELECT 1 FROM app_settings WHERE key = 'members_seeded'").fetchone()
        if not seeded:
            if conn.execute("SELECT COUNT(*) FROM members").fetchone()[0] == 0:
                for order, spec in enumerate(specs):
                    conn.execute("INSERT INTO members (name, color, sort_order) VALUES (?, ?, ?)",
                                 (spec.name, spec.color, order))
                added = bool(specs)
            conn.execute("INSERT INTO app_settings (key, value) VALUES ('members_seeded', '1')")
            if student:
                conn.execute("UPDATE members SET is_student = 1 WHERE name = ?", (student,))
    return added
