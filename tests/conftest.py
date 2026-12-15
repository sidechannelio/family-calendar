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
