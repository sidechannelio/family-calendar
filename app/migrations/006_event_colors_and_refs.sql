-- Google per-event colors (colorId 1-11) and the ids needed to edit events from the screen.
ALTER TABLE google_events ADD COLUMN color_id TEXT;

-- Explicit display color for an event; NULL means "use the person's color".
ALTER TABLE events ADD COLUMN color TEXT;
-- For Google events: the id to PATCH/DELETE (a one-off event, or one occurrence of a series)
-- and the series (recurring master) id when the event repeats.
ALTER TABLE events ADD COLUMN google_event_id TEXT;
ALTER TABLE events ADD COLUMN series_id TEXT;

-- Stored raw events predate color_id: force one full re-sync to pick colors up.
UPDATE google_calendars SET sync_token = NULL;
