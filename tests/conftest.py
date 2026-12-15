from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import connect, migrate, seed_members
from app.main import create_app


def make_settings(data_dir: Path, **overrides) -> Settings:
    # _env_file=None: tests never read the developer's real .env.
    values = {
        "data_dir": data_dir,
        "family_members": "Alpha:orange,Bravo:red,Charlie:blue,Delta:pink",
        **overrides,
    }
    return Settings(_env_file=None, **values)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path)


@pytest.fixture
def db(settings: Settings):
    conn = connect(settings.db_path)
    migrate(conn)
    seed_members(conn, settings.members)
    yield conn
    conn.close()


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings)) as c:
        yield c


def student_feed(conn, name: str = "Delta",
                 url: str = "https://school.example.com/feeds/calendars/user_SECRETTOKEN123.ics"):
    """Mark `name` as a student with one homework feed (created once). Returns
    (member_id, feed_id)."""
    member_id = conn.execute("SELECT id FROM members WHERE name = ?", (name,)).fetchone()[0]
    row = conn.execute("SELECT id FROM homework_feeds WHERE member_id = ?",
                       (member_id,)).fetchone()
    if row:
        return member_id, row[0]
    with conn:
        conn.execute("UPDATE members SET is_student = 1 WHERE id = ?", (member_id,))
        feed_id = conn.execute(
            "INSERT INTO homework_feeds (member_id, name, url) VALUES (?, 'Canvas', ?)",
            (member_id, url),
        ).lastrowid
    return member_id, feed_id


def toggle_done(conn, item_id: int, now):
    """Test shorthand for the old check mark: a parent marks the item completed, or sends a
    completed one back."""
    from app.services import homework as hw

    item = hw.get_item(conn, item_id, now.tzinfo)
    hw.set_status(conn, item, None if item.done else hw.COMPLETED, today=item.due_date,
                  parent=True, now=now)
