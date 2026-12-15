-- Homework from the Canvas iCal feed plus manually added items.
-- item_key is the stable identity: 'canvas:assignment-<id>' (from the item URL, which stays
-- the same when Canvas swaps an assignment's UID for an override UID), falling back to
-- 'canvas:uid:<UID>', or 'manual:<random>' for hand-entered items.
CREATE TABLE homework (
    id INTEGER PRIMARY KEY,
    item_key TEXT NOT NULL UNIQUE,
    source TEXT NOT NULL,            -- 'canvas' | 'manual'
    uid TEXT,                        -- raw iCal UID as last seen
    title TEXT NOT NULL,
    course TEXT,
    url TEXT,
    description TEXT,
    due_date TEXT NOT NULL,          -- local date 'YYYY-MM-DD'
    due_at TEXT,                     -- UTC timestamp if Canvas gives a time, else NULL (end of day)
    in_feed INTEGER NOT NULL DEFAULT 1,
    first_seen_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    last_seen_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE INDEX homework_due_idx ON homework (due_date);

-- Check marks live apart from the feed data, keyed by item_key, so a refresh can rewrite
-- homework rows freely without ever touching completion state.
CREATE TABLE homework_done (
    item_key TEXT PRIMARY KEY,
    done_at TEXT NOT NULL
);

-- One row per external source: when it last worked and what went wrong if it didn't.
CREATE TABLE sync_status (
    source TEXT PRIMARY KEY,
    last_attempt_at TEXT,
    last_success_at TEXT,
    last_error TEXT,
    item_count INTEGER
);
