-- Some calendars (e.g. Google's public holiday calendars) reject every sync token. After
-- repeated rejections we stop sending tokens and just do full syncs for that calendar.
ALTER TABLE google_calendars ADD COLUMN token_failures INTEGER NOT NULL DEFAULT 0;
