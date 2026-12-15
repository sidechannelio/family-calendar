"""Parent PIN and parent mode.

The PIN is stored as a salted scrypt hash in app_settings. Entering it gives that browser a
random token (cookie) that stays valid until it's idle for parent_unlock_minutes. Tokens
live in memory: restarting the server relocks every screen, which is fine. With no PIN set,
everyone counts as a parent, so the first PIN can be set from Settings.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

PIN_KEY = "parent_pin"
COOKIE = "parent"
PIN_RE = re.compile(r"^\d{4,8}$")
MAX_FAILURES = 5
LOCKOUT = timedelta(minutes=1)

# scrypt cost: ~16 MB, a few tens of ms on a Pi-class CPU.
_N, _R, _P = 2**14, 8, 1


class PinError(ValueError):
    pass


def hash_pin(pin: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(pin.encode(), salt=salt, n=_N, r=_R, p=_P)
    return f"scrypt${_N}${_R}${_P}${salt.hex()}${digest.hex()}"


def verify_pin(pin: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
    except ValueError:
        return False
    if scheme != "scrypt":
        return False
    candidate = hashlib.scrypt(pin.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r),
                               p=int(p))
    return hmac.compare_digest(candidate.hex(), digest)


def pin_hash(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (PIN_KEY,)).fetchone()
    return row[0] if row else None


def set_pin(conn: sqlite3.Connection, pin: str, confirm: str | None = None) -> None:
    if not PIN_RE.match(pin):
        raise PinError("The PIN must be 4 to 8 digits")
    if confirm is not None and pin != confirm:
        raise PinError("The two PINs don't match")
    with conn:
        conn.execute(
            "INSERT INTO app_settings (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE"
            " SET value = excluded.value, updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')",
            (PIN_KEY, hash_pin(pin)),
        )


def clear_pin(conn: sqlite3.Connection) -> None:
    with conn:
        conn.execute("DELETE FROM app_settings WHERE key = ?", (PIN_KEY,))


@dataclass
class ParentSessions:
    """Unlocked browsers (token -> expiry) and a lockout after repeated wrong PINs."""

    tokens: dict[str, datetime] = field(default_factory=dict)
    failures: int = 0
    locked_until: datetime | None = None

    def unlock(self, conn: sqlite3.Connection, pin: str, idle: timedelta,
               now: datetime | None = None) -> str:
        """Check the PIN and return a new token. Raises PinError when it's wrong."""
        now = now or datetime.now(UTC)
        if self.locked_until and now < self.locked_until:
            raise PinError("Too many wrong tries. Wait a minute and try again.")
        stored = pin_hash(conn)
        if stored is None or not verify_pin(pin, stored):
            self.failures += 1
            if self.failures >= MAX_FAILURES:
                self.failures = 0
                self.locked_until = now + LOCKOUT
                raise PinError("Too many wrong tries. Wait a minute and try again.")
            raise PinError("Wrong PIN")
        self.failures = 0
        self.locked_until = None
        token = secrets.token_urlsafe(32)
        self.tokens[_key(token)] = now + idle
        return token

    def check(self, token: str | None, idle: timedelta, now: datetime | None = None) -> bool:
        """True if the token is unlocked; each successful check extends it."""
        if not token:
            return False
        now = now or datetime.now(UTC)
        key = _key(token)
        expires = self.tokens.get(key)
        if expires is None or now >= expires:
            self.tokens.pop(key, None)
            return False
        self.tokens[key] = now + idle
        return True

    def lock(self, token: str | None) -> None:
        if token:
            self.tokens.pop(_key(token), None)

    def lock_all(self) -> None:
        self.tokens.clear()


def _key(token: str) -> str:
    # Store a hash, so the in-memory table never holds a usable cookie value.
    return hashlib.sha256(token.encode()).hexdigest()
