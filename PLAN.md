# Plan

| # | Milestone | Status |
|---|---|---|
| 1 | Skeleton: repo, Dockerfile, compose, health check, week view with sample data | Done (Docker build not yet run: no Docker on dev machine) |
| 2 | Canvas homework: 30-min feed sync, UID-keyed check-offs, stale-data notice, manual assignments | Done |
| 3 | Google Calendar read-only: OAuth, calendar picker, per-person colors, incremental sync | Next |
| 4 | Google Calendar two-way: add/edit/delete; recurring edits default to one occurrence | |
| 5 | Kiosk: Pi 3 setup script (autostart, hidden cursor, on-screen keyboard, screen schedule) | |
| 6 | Deploy and harden: Arcane stack on homeserver, Cloudflare Access, DB backups | |

## Decisions

- Port 8765 (8080 is taken on homeserver).
- Week starts Sunday. Layout: seven day columns with event lists plus a homework panel.
- LAN access without login for now; `AUTH_MODE` in `app/auth.py` is the hook for adding auth.
- Family names and colors come from `FAMILY_MEMBERS` in `.env`, not the repo.
- On-screen keyboard will be built into the page, not an OS keyboard.
- Homework identity is the Canvas assignment id from the item URL, not the raw UID, because
  overrides change the UID (see README). Falls back to the UID if a URL has no id.
- Homework panel order: due today, overdue (last 7 days), then the next 7 days by day.
- Plain JS (`app/static/app.js`) swaps panel fragments; htmx not needed so far.
- Completed assignments sheet (✓ Done) is the way to undo a mistaken check, since checked
  past-due items otherwise drop off the panel.
- Google: one OAuth sign-in (Parent A's account), which has edit access to all family calendars,
  including the shared "Family" calendar owned by Parent B's account.

## Open items

- Month view (v1 feature; lands alongside M2/M3).
- Night dimming / sleep (M5, with a page-level dim overlay).
- Add-assignment form uses normal inputs; the in-page keyboard (M5) will attach to them.
- Canvas feed has no submission status: on first sync, a month of past items show as
  overdue until checked off (limited to HOMEWORK_OVERDUE_DAYS).
- Sample events are generated for the week the app started in; fine until Google sync replaces them.
- Hosting: GitHub repo; decide GHCR image vs. build on homeserver before M6.
