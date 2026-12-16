-- Household: shopping list, to-dos, recurring chores and the meal planner.

CREATE TABLE shopping_items (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    checked_at TEXT,                 -- UTC; NULL = still to buy
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- One-off to-dos, optionally for one person and/or by a date.
CREATE TABLE todos (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    member_id INTEGER REFERENCES members(id) ON DELETE SET NULL,
    due_date TEXT,                   -- local YYYY-MM-DD
    done_at TEXT,                    -- UTC
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- Recurring chores. schedule: 'daily', 'days' (the weekdays in `days`, 0 = Sunday, e.g.
-- '135' = Mon, Wed, Fri) or 'weekly' (once, any day of the week).
CREATE TABLE chores (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    member_id INTEGER REFERENCES members(id) ON DELETE SET NULL,
    schedule TEXT NOT NULL CHECK (schedule IN ('daily', 'days', 'weekly')),
    days TEXT NOT NULL DEFAULT '',
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- A chore checked off for a day (weekly chores: for the week, keyed by its Sunday).
CREATE TABLE chore_checks (
    chore_id INTEGER NOT NULL REFERENCES chores(id) ON DELETE CASCADE,
    day TEXT NOT NULL,               -- local YYYY-MM-DD
    checked_at TEXT NOT NULL,
    PRIMARY KEY (chore_id, day)
);

-- Meal planner: one meal per day and slot. Ingredients: one per line.
CREATE TABLE meals (
    day TEXT NOT NULL,               -- local YYYY-MM-DD
    slot TEXT NOT NULL CHECK (slot IN ('breakfast', 'lunch', 'dinner')),
    title TEXT NOT NULL,
    ingredients TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (day, slot)
);
