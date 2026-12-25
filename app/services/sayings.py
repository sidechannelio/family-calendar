"""Quote or riddle of the day for the screensaver, from an RSS/Atom feed or a text file.

Text files have one saying per line: "quote | who said it" or "riddle? | answer" (the part
after | is optional; lines starting with # are skipped). Feed entries become sayings too:
for quotes the entry's text is the quote and its title the attribution; for riddles the
title is the riddle and the text the answer.

Each day's pick is saved, so it stays the same all day and yesterday's riddle answer can be
shown.
"""

from __future__ import annotations

import html
import json
import logging
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from defusedxml import DefusedXmlException
from defusedxml import ElementTree as ET

from app.services.timeutil import parse_utc_str, to_utc_str
from app.sync.canvas import fetch
from app.sync.ics import normalize_url

log = logging.getLogger(__name__)

Fetcher = Callable[[str], bytes]
QUOTE, RIDDLE = "quote", "riddle"
MAX_BYTES = 1024 * 1024
REFRESH_EVERY = timedelta(hours=3)
_TAG = re.compile(r"<[^>]+>")


class SayingError(ValueError):
    pass


@dataclass(frozen=True)
class Saying:
    text: str
    answer: str | None = None       # riddles
    attribution: str | None = None  # quotes


def _clean(text: str | None) -> str:
    return " ".join(html.unescape(_TAG.sub(" ", text or "")).split())


def parse_text(content: str, mode: str) -> list[Saying]:
    sayings = []
    for line in content.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        text, _, extra = (part.strip() for part in line.partition("|"))
        if not text:
            continue
        if mode == RIDDLE:
            sayings.append(Saying(text, answer=extra or None))
        else:
            sayings.append(Saying(text, attribution=extra or None))
    return sayings


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_feed(data: bytes, mode: str) -> list[Saying]:
    """Entries of an RSS 2.0 or Atom feed, newest first as feeds list them."""
    if len(data) > MAX_BYTES:
        raise SayingError("The feed is larger than 1 MB")
    try:
        root = ET.fromstring(data)
    except DefusedXmlException as e:
        # Entities can blow up to gigabytes or point at local files; feeds don't need them.
        raise SayingError("That feed uses XML features that aren't safe to read") from e
    except (ET.ParseError, ValueError, LookupError) as e:  # the last two: odd encodings
        raise SayingError("That link isn't an RSS or Atom feed") from e
    sayings = []
    for entry in root.iter():
        if _local(entry.tag) not in ("item", "entry"):
            continue
        fields = {_local(child.tag): child.text for child in entry}
        title = _clean(fields.get("title"))
        body = _clean(fields.get("description") or fields.get("summary")
                      or fields.get("content"))
        if mode == RIDDLE:
            if title:
                sayings.append(Saying(title, answer=body or None))
        elif body:
            sayings.append(Saying(body, attribution=title or None))
        elif title:
            sayings.append(Saying(title))
    if not sayings:
        raise SayingError("The feed has no entries")
    return sayings


def set_feed(conn: sqlite3.Connection, url: str, mode: str, now: datetime,
             fetcher: Fetcher | None = None) -> int:
    """Use a feed link. Fetches it now to check it works; returns how many entries."""
    try:
        url = normalize_url(url)
    except ValueError as e:
        raise SayingError(str(e)) from None
    sayings = _download(url, mode, fetcher)
    _save_source(conn, mode, url=url, content=None, items=sayings, now=now)
    return len(sayings)


def set_file(conn: sqlite3.Connection, content: bytes, mode: str) -> int:
    if len(content) > MAX_BYTES:
        raise SayingError("The file is larger than 1 MB")
    text = content.decode("utf-8-sig", errors="replace")
    sayings = parse_text(text, mode)
    if not sayings:
        raise SayingError("The file has no sayings (one per line)")
    _save_source(conn, mode, url=None, content=text, items=None, now=None)
    return len(sayings)


def clear(conn: sqlite3.Connection, today: date) -> None:
    with conn:
        conn.execute("DELETE FROM saying_source")
        conn.execute("DELETE FROM daily_sayings WHERE day >= ?", (today.isoformat(),))


def _download(url: str, mode: str, fetcher: Fetcher | None) -> list[Saying]:
    try:
        data = (fetcher or fetch)(url)
    except Exception as e:
        # Links can carry private tokens: keep them out of messages and logs.
        raise SayingError(f"Couldn't download it ({type(e).__name__})") from e
    return parse_feed(data, mode)


def _save_source(conn: sqlite3.Connection, mode: str, *, url: str | None, content: str | None,
                 items: list[Saying] | None, now: datetime | None) -> None:
    if mode not in (QUOTE, RIDDLE):
        raise SayingError("Pick quotes or riddles")
    with conn:
        conn.execute("DELETE FROM saying_source")
        conn.execute(
            "INSERT INTO saying_source (id, mode, url, content, items_json, fetched_at)"
            " VALUES (1, ?, ?, ?, ?, ?)",
            (mode, url, content, _dump(items) if items is not None else None,
             to_utc_str(now) if now else None),
        )


def _dump(items: list[Saying]) -> str:
    return json.dumps([[s.text, s.answer, s.attribution] for s in items])


def refresh(conn: sqlite3.Connection, now: datetime, fetcher: Fetcher | None = None,
            force: bool = False) -> bool:
    """Re-fetch a feed source every few hours. Failures keep the last entries."""
    row = conn.execute("SELECT * FROM saying_source").fetchone()
    if row is None or not row["url"]:
        return True
    if not force and row["fetched_at"] and \
            now - parse_utc_str(row["fetched_at"]) < REFRESH_EVERY:
        return True
    try:
        items = _download(row["url"], row["mode"], fetcher)
    except SayingError as e:
        log.warning("saying feed update failed: %s", e)
        with conn:
            conn.execute("UPDATE saying_source SET last_error = ?", (str(e),))
        return False
    with conn:
        conn.execute("UPDATE saying_source SET items_json = ?, fetched_at = ?, last_error = NULL",
                     (_dump(items), to_utc_str(now)))
    return True


def source(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM saying_source").fetchone()


def _candidates(row: sqlite3.Row) -> list[Saying]:
    if row["url"]:
        return [Saying(*i) for i in json.loads(row["items_json"] or "[]")]
    return parse_text(row["content"] or "", row["mode"])


def of_the_day(conn: sqlite3.Connection, day: date) -> Saying | None:
    """The day's saying, picked once and then kept. Files go through their lines in turn;
    feeds use their newest entry that wasn't already shown recently."""
    row = conn.execute("SELECT * FROM daily_sayings WHERE day = ?", (day.isoformat(),)).fetchone()
    if row:
        return Saying(row["text"], row["answer"], row["attribution"])
    src = source(conn)
    if src is None:
        return None
    candidates = _candidates(src)
    if not candidates:
        return None
    if src["url"]:
        recent = {r["text"] for r in conn.execute(
            "SELECT text FROM daily_sayings WHERE day >= ?",
            ((day - timedelta(days=30)).isoformat(),))}
        pick = next((s for s in candidates if s.text not in recent),
                    candidates[day.toordinal() % len(candidates)])
    else:
        pick = candidates[day.toordinal() % len(candidates)]
    with conn:
        conn.execute(
            "INSERT OR IGNORE INTO daily_sayings (day, mode, text, answer, attribution)"
            " VALUES (?, ?, ?, ?, ?)",
            (day.isoformat(), src["mode"], pick.text, pick.answer, pick.attribution),
        )
    return pick


def mode(conn: sqlite3.Connection) -> str | None:
    src = source(conn)
    return src["mode"] if src else None


def yesterdays_riddle(conn: sqlite3.Connection, today: date) -> Saying | None:
    row = conn.execute(
        "SELECT * FROM daily_sayings WHERE day = ? AND mode = ? AND answer IS NOT NULL",
        ((today - timedelta(days=1)).isoformat(), RIDDLE),
    ).fetchone()
    return Saying(row["text"], row["answer"]) if row else None
