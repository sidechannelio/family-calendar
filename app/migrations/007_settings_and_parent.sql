-- Members are managed in Settings now; FAMILY_MEMBERS only seeds an empty table.
ALTER TABLE members ADD COLUMN is_student INTEGER NOT NULL DEFAULT 0;

-- Options edited in Settings. A row here wins over the matching .env value.
-- Also holds the parent PIN hash under the key 'parent_pin'.
CREATE TABLE app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
