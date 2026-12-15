"""Server-side maintenance commands.

    python -m app.cli clear-pin     remove the parent PIN (set a new one in Settings)
    python -m app.cli set-pin       set the parent PIN (asks for it twice)

In Docker: docker compose exec calendar python -m app.cli clear-pin
A running server picks up the change on the next request.
"""

from __future__ import annotations

import getpass
import sys

from app.config import Settings
from app.db import connect, migrate
from app.services import parent


def main(argv: list[str]) -> int:
    command = argv[0] if argv else ""
    if command not in ("clear-pin", "set-pin"):
        print(__doc__.strip())
        return 2
    conn = connect(Settings().db_path)
    try:
        migrate(conn)
        if command == "clear-pin":
            parent.clear_pin(conn)
            print("Parent PIN removed. Set a new one in Settings.")
        else:
            pin = getpass.getpass("New PIN (4-8 digits): ")
            try:
                parent.set_pin(conn, pin, getpass.getpass("Again: "))
            except parent.PinError as e:
                print(e)
                return 1
            print("Parent PIN saved.")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
