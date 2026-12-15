-- Calendars added from an .ics link or uploaded .ics file in Settings.
-- Display rows live in `events` with source 'ics' and calendar_id 'ics:<id>'.
CREATE TABLE ics_calendars (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    member_id INTEGER REFERENCES members(id) ON DELETE SET NULL,  -- NULL = whole family
    url TEXT,                        -- feed link (may contain a private token); NULL for uploads
    content TEXT,                    -- last good feed body, or the uploaded file
    created_at TEXT NOT NULL,
    last_attempt_at TEXT,
    last_success_at TEXT,
    last_error TEXT,
    event_count INTEGER
);
