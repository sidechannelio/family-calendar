-- Saved recipes to pick from when planning meals. Planning copies the name and ingredients
-- into the meal, so changing a recipe later leaves planned meals alone.
CREATE TABLE recipes (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL COLLATE NOCASE UNIQUE,
    ingredients TEXT NOT NULL DEFAULT '',   -- one per line, as in meals
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
