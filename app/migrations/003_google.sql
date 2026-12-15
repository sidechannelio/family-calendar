-- The one connected Google account (secrets live only here, in the data volume).
CREATE TABLE google_account (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    email TEXT,
    refresh_token TEXT NOT NULL,
    access_token TEXT,
    access_token_expires_at TEXT,
    scopes TEXT,
    connected_at TEXT NOT NULL,
    last_error TEXT                  -- e.g. refresh token revoked: needs reconnect
);

-- Single-use OAuth "state" values guarding the callback against forged requests.
CREATE TABLE oauth_states (
    state TEXT PRIMARY KEY,
    created_at TEXT NOT NULL
);

CREATE TABLE google_calendars (
    id TEXT PRIMARY KEY,             -- Google calendar id
    summary TEXT NOT NULL,
    google_color TEXT,
    access_role TEXT,
    time_zone TEXT,
    is_primary INTEGER NOT NULL DEFAULT 0,
    selected INTEGER NOT NULL DEFAULT 0,
    member_id INTEGER REFERENCES members(id) ON DELETE SET NULL,  -- NULL = whole family
    sync_token TEXT,
    last_synced_at TEXT,
    last_error TEXT
);

-- Raw events as Google returns them (singleEvents=false): one-off events, recurring
-- masters with their RRULEs, and per-occurrence exceptions (moved/edited/cancelled
-- instances, identified by recurring_event_id + original_start). Display occurrences are
-- expanded from these into the events table.
CREATE TABLE google_events (
    calendar_id TEXT NOT NULL REFERENCES google_calendars(id) ON DELETE CASCADE,
    event_id TEXT NOT NULL,
    status TEXT NOT NULL,            -- confirmed | tentative | cancelled
    summary TEXT,
    location TEXT,
    start_json TEXT NOT NULL,        -- Google's {"date"} or {"dateTime", "timeZone"}
    end_json TEXT NOT NULL,
    recurrence_json TEXT,            -- ["RRULE:...", "EXDATE...", ...] for masters
    recurring_event_id TEXT,         -- set on exceptions
    original_start_json TEXT,        -- set on exceptions
    etag TEXT,
    updated TEXT,
    PRIMARY KEY (calendar_id, event_id)
);

CREATE INDEX google_events_recurring_idx ON google_events (calendar_id, recurring_event_id);

-- Which Google calendar a displayed event came from (NULL for other sources).
ALTER TABLE events ADD COLUMN calendar_id TEXT;
CREATE INDEX events_calendar_idx ON events (calendar_id);
