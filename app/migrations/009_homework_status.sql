-- Check marks become statuses that a parent reviews:
--   submitted  the student says it's turned in; waits for a parent
--   blocked    past due and can't be turned in (student emailed the teacher)
--   locked     past due and Canvas locked it (student emailed the teacher)
--   expired    past due and nothing more can be done; drops off the list
--   completed  a parent checked it
-- No row = still to do. Like the old check marks, statuses are keyed on the student and
-- item_key and never touched by a feed refresh.
CREATE TABLE homework_status (
    member_id INTEGER REFERENCES members(id) ON DELETE CASCADE,
    item_key TEXT NOT NULL,
    status TEXT NOT NULL
        CHECK (status IN ('submitted', 'blocked', 'locked', 'expired', 'completed')),
    emailed_teacher INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL,        -- 'student' | 'parent'
    UNIQUE (member_id, item_key)
);

-- Every change, so parents can see who set what and when. status NULL = cleared/sent back.
CREATE TABLE homework_status_log (
    id INTEGER PRIMARY KEY,
    member_id INTEGER REFERENCES members(id) ON DELETE CASCADE,
    item_key TEXT NOT NULL,
    status TEXT,
    emailed_teacher INTEGER NOT NULL DEFAULT 0,
    at TEXT NOT NULL,
    by TEXT NOT NULL
);
CREATE INDEX homework_status_log_item_idx ON homework_status_log (member_id, item_key);

-- Existing check marks were made before parent review existed: keep them as completed.
INSERT INTO homework_status (member_id, item_key, status, updated_at, updated_by)
    SELECT member_id, item_key, 'completed', done_at, 'parent' FROM homework_done;
INSERT INTO homework_status_log (member_id, item_key, status, at, by)
    SELECT member_id, item_key, 'completed', done_at, 'parent' FROM homework_done;
DROP TABLE homework_done;
