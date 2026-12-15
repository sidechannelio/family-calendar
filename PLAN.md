# Plan

| # | Milestone | Status |
|---|---|---|
| 1 | Skeleton: repo, Dockerfile, compose, health check, week view with sample data | Done, except Docker build not yet run (no Docker on dev machine) |
| 2 | Canvas homework: 30-min feed sync, UID-keyed check-offs, stale-data notice, manual assignments | Next |
| 3 | Google Calendar read-only: OAuth, calendar picker, per-person colors, incremental sync | |
| 4 | Google Calendar two-way: add/edit/delete; recurring edits default to one occurrence | |
| 5 | Kiosk: Pi 3 setup script (autostart, hidden cursor, on-screen keyboard, screen schedule) | |
| 6 | Deploy and harden: Arcane stack on homeserver, Cloudflare Access, DB backups | |

## Decisions

- Port 8765 (8080 is taken on homeserver).
- Week starts Sunday. Layout: seven day columns with event lists plus a homework panel.
- LAN access without login for now; `AUTH_MODE` in `app/auth.py` is the hook for adding auth.
- Family names and colors come from `FAMILY_MEMBERS` in `.env`, not the repo.
- On-screen keyboard will be built into the page, not an OS keyboard.

## Open items

- Month view (v1 feature; lands alongside M2/M3).
- Night dimming / sleep (M5, with a page-level dim overlay).
- Sample events are generated for the week the app started in; fine until Google sync replaces them.
- Hosting: GitHub repo; decide GHCR image vs. build on homeserver before M6.
