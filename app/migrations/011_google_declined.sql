-- Invitations the signed-in account (or the calendar's owner) declined are kept but not shown.
ALTER TABLE google_events ADD COLUMN declined INTEGER NOT NULL DEFAULT 0;

-- Stored raw events predate attendee responses: force one full re-sync to pick them up.
UPDATE google_calendars SET sync_token = NULL;
