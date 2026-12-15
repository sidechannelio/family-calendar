# Plan

| # | Milestone | Status |
|---|---|---|
| 1 | Skeleton: repo, Dockerfile, compose, health check, week view with sample data | Done (Docker build not yet run: no Docker on dev machine) |
| 2 | Canvas homework: 30-min feed sync, UID-keyed check-offs, stale-data notice, manual assignments | Done |
| 3 | Google Calendar read-only: OAuth, calendar picker, per-person colors, incremental sync | Done |
| 4 | Separate Calendar and Homework pages; add calendars from .ics links/files in Settings | Done |
| 5 | Google Calendar two-way: add/edit/delete; recurring edits default to one occurrence; Google event colors | Done |
| 6 | Kiosk: Pi 3 setup script (autostart, hidden cursor, on-screen keyboard, screen schedule) | Next |
| 7 | Deploy and harden: Arcane stack on homeserver, Cloudflare Access, DB backups | |

## Decisions

- Port 8765 (8080 is taken on homeserver).
- Week starts Sunday. Layout: seven day columns with event lists plus a homework panel.
- LAN access without login for now; `AUTH_MODE` in `app/auth.py` is the hook for adding auth.
- Family names and colors come from `FAMILY_MEMBERS` in `.env`, not the repo.
- On-screen keyboard will be built into the page, not an OS keyboard.
- Homework identity is the Canvas assignment id from the item URL, not the raw UID, because
  overrides change the UID (see README). Falls back to the UID if a URL has no id.
- Homework page columns: due today, overdue (last 7 days), then the next 7 days by day.
- Calendar and Homework are separate pages with big tabs; the Homework tab shows "N due".
- Calendars added in Settings (.ics links/files) are stored in the database, not `.env`, so
  they apply without a restart and get backed up with the data volume.
- Plain JS (`app/static/app.js`) swaps panel fragments; htmx not needed so far.
- Completed assignments sheet (✓ Done) is the way to undo a mistaken check, since checked
  past-due items otherwise drop off the panel.
- Two-way edits target Google's instance id for a single occurrence and the recurring
  master only when "Every event in the series" is chosen explicitly.
- Google API is called over plain HTTPS (`app/google/`), no Google client libraries.
- Recurring events are expanded locally from RRULEs (not `singleEvents=true`), so incremental
  sync tokens work and infinite series stay bounded to the display window.
- Google: one OAuth sign-in (Parent A's account), which has edit access to all family calendars,
  including the shared "Family" calendar owned by Parent B's account.

## Open items

- Month view (v1 feature; lands alongside M2/M3).
- Night dimming / sleep (M6, with a page-level dim overlay).
- Add-assignment form uses normal inputs; the in-page keyboard (M6) will attach to them.
- Canvas feed has no submission status: on first sync, a month of past items show as
  overdue until checked off (limited to HOMEWORK_OVERDUE_DAYS).
- Sample events: turn off with SEED_SAMPLE_DATA=false once Google is connected.
- Colors: Google event color > person color (FAMILY_MEMBERS) > Google calendar color for
  "Family" calendars. Events on the shared Family calendar without their own color use the
  Family calendar's Google color (purple), not gray.
- Recurring "this and following events" isn't offered (only one / whole series).
- Edits are last-write-wins (no etag check).
- Declined invitations still show (attendee status isn't used yet).
- Hosting: GitHub repo; decide GHCR image vs. build on homeserver before M7.
- Public release: adding .ics links from Settings means the server fetches user-supplied
  URLs; require auth (AUTH_MODE) and consider blocking private-network addresses.
- Canvas homework feed is still configured in `.env` (CANVAS_ICS_URL); could move to
  Settings like other calendars, with a per-student homework page.
