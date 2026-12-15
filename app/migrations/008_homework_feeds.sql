-- Homework feeds (Canvas iCal links) belong to a student, set up in Settings.
-- The feed URL contains a private token: it lives only here and is never shown or logged.
CREATE TABLE homework_feeds (
    id INTEGER PRIMARY KEY,
    member_id INTEGER NOT NULL REFERENCES members(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    url TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    last_attempt_at TEXT,
    last_success_at TEXT,
    last_error TEXT,
    item_count INTEGER
);

-- Homework now belongs to a student. The same Canvas assignment can show up for two
-- students, so item_key is unique per student rather than globally. Rows from before this
-- migration get their student when the old CANVAS_ICS_URL feed is moved over at startup.
CREATE TABLE homework_v2 (
    id INTEGER PRIMARY KEY,
    member_id INTEGER REFERENCES members(id) ON DELETE CASCADE,
    feed_id INTEGER REFERENCES homework_feeds(id) ON DELETE SET NULL,
    item_key TEXT NOT NULL,
    source TEXT NOT NULL,            -- 'canvas' | 'manual'
    uid TEXT,
    title TEXT NOT NULL,
    course TEXT,
    url TEXT,
    description TEXT,
    due_date TEXT NOT NULL,          -- local date 'YYYY-MM-DD'
    due_at TEXT,                     -- UTC timestamp if Canvas gives a time, else NULL
    in_feed INTEGER NOT NULL DEFAULT 1,
    first_seen_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    last_seen_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    UNIQUE (member_id, item_key)
);
INSERT INTO homework_v2 (id, item_key, source, uid, title, course, url, description, due_date,
                         due_at, in_feed, first_seen_at, last_seen_at)
    SELECT id, item_key, source, uid, title, course, url, description, due_date, due_at,
           in_feed, first_seen_at, last_seen_at FROM homework;
DROP TABLE homework;
ALTER TABLE homework_v2 RENAME TO homework;
CREATE INDEX homework_due_idx ON homework (member_id, due_date);

CREATE TABLE homework_done_v2 (
    member_id INTEGER REFERENCES members(id) ON DELETE CASCADE,
    item_key TEXT NOT NULL,
    done_at TEXT NOT NULL,
    UNIQUE (member_id, item_key)
);
INSERT INTO homework_done_v2 (item_key, done_at) SELECT item_key, done_at FROM homework_done;
DROP TABLE homework_done;
ALTER TABLE homework_done_v2 RENAME TO homework_done;
