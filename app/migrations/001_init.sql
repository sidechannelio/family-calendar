CREATE TABLE members (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    color TEXT NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0
);

-- One row per displayable event, from any source ("sample" now, "google" in M3).
-- All-day events: start_at/end_at are local dates 'YYYY-MM-DD', end exclusive
--   (same convention as Google Calendar and iCal DTEND;VALUE=DATE).
-- Timed events: start_at/end_at are UTC 'YYYY-MM-DDTHH:MM:SSZ'.
CREATE TABLE events (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    external_id TEXT NOT NULL,
    member_id INTEGER REFERENCES members(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    location TEXT,
    all_day INTEGER NOT NULL DEFAULT 0,
    start_at TEXT NOT NULL,
    end_at TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    UNIQUE (source, external_id)
);

CREATE INDEX events_start_idx ON events (start_at);
