# Plan

| # | Milestone | Status |
|---|---|---|
| 1 | Skeleton: repo, Dockerfile, compose, health check, week view with sample data | Done (Docker build not yet run: no Docker on dev machine) |
| 2 | Canvas homework: 30-min feed sync, UID-keyed check-offs, stale-data notice, manual assignments | Done |
| 3 | Google Calendar read-only: OAuth, calendar picker, per-person colors, incremental sync | Done |
| 4 | Separate Calendar and Homework pages; add calendars from .ics links/files in Settings | Done |
| 5 | Google Calendar two-way: add/edit/delete; recurring edits default to one occurrence; Google event colors | Done |
| 6 | Settings and parent mode: members/colors and .env options managed in Settings; parent PIN | Done |
| 7 | Students and homework feeds: Canvas feeds per student in Settings; per-student homework tabs | Done |
| 8 | Homework review: overdue statuses, parent approval, parent review queue | Done |
| 9 | Month view (calendar and homework); hide declined invites | Done |
| 10 | Touch input and screen schedule: in-page keyboard, night dimming, sleep schedule | Done |
| 11 | Household: shopping list, to-dos, recurring chores, meal planner | Done |
| 12 | Screensaver: today's schedule, today's meals, 3-day weather, quote or riddle of the day | Done |
| 13 | Kiosk: Pi 3 setup script (autostart, hidden cursor, power-loss recovery) | Next |
| 14 | Deploy and harden: Arcane stack on homeserver, Cloudflare Access, DB backups | |

### Milestone details (approved 2026-12-15)

**6. Settings and parent mode**
- Members (name, color, "student" flag) are edited in Settings and stored in the database;
  `FAMILY_MEMBERS` in `.env` only seeds an empty database.
- Parent PIN (stored hashed). Parent mode unlocks for a few minutes, then relocks; a lock
  icon in the top bar shows the state. Settings is parent-only.
- Options from `.env` move to Settings: refresh intervals, homework windows, Google client
  ID/secret. Secrets are write-only (replaceable, never shown). `DATA_DIR`, `AUTH_MODE` and
  `APP_TIMEZONE` stay in `.env`. A forgotten PIN is reset from the server command line.

**7. Students and homework feeds**
- Settings gets a "School/homework feed" type: a Canvas URL assigned to a student.
  `CANVAS_ICS_URL` is moved over on first start.
- Homework page gets a sub-tab per student in their color, each with an overdue/due badge;
  the main Homework tab loses its badge.
- Columns: Due Today, Coming Up, Overdue.

**8. Homework review**
- Every check-off marks an item Submitted ("Waiting for review"); only a parent (PIN) can
  mark it Completed or send it back (it returns to its column, or to Overdue if past due).
- Overdue items also offer Blocked, Locked and Expired. Blocked and Locked require ticking
  "I emailed my teacher". Expired drops the item from the overdue list (kept in history).
- Blocked/Locked items stay visible past the overdue window until resolved.
- Parent review page: everything Submitted, Blocked or Locked across all students, with
  approve / send back.
- Status history (who set what, when) is kept so parents can see changes.

**9. Month view; declined invites**
- Month grid for the calendar (day cells with colored event chips, tap a day for detail) and
  for each student's homework (assignments by due date, status-colored).
- Events where the signed-in account declined are hidden.

**10. Touch input and screen schedule**
- In-page on-screen keyboard that attaches to every text input (built before the lists,
  which need typing).
- Night dimming and a sleep schedule (blank screen, tap to wake), set in Settings.

**11. Household**
- Shopping list: quick add, check off, clear checked.
- To-dos: one-off items with optional assignee and due date.
- Chores: recurring (daily, chosen weekdays, weekly) with an assignee, checked off per
  day, filterable by person. No points.
- Meal planner: breakfast/lunch/dinner per day for the week; ingredients can be sent to the
  shopping list.

**12. Screensaver**
- Shown after idle time: clock, today's events, today's meals, 3-day weather
  (Open-Meteo, free, no API key; location set in Settings), and a quote or riddle of the day
  from an RSS feed URL or an uploaded text file (set in Settings). Riddle answer shown the
  next day.
- Dimming and sleep schedule from M10 apply on top.

## Decisions

- Port 8765 (8080 is taken on homeserver).
- Week starts Sunday. Layout: seven day columns with event lists plus a homework panel.
- LAN access without login for now; `AUTH_MODE` in `app/auth.py` is the hook for adding auth.
- Family names and colors are managed in Settings (database). `FAMILY_MEMBERS` in `.env`
  only seeds the first run, so names stay out of the repo.
- Settings options are stored in `app_settings` and layered over `.env`
  (`app/services/prefs.py`); `app.state.settings` is rebuilt on save, and background jobs
  read it each run. Server-level options (data dir, time zone, AUTH_MODE) stay `.env` only.
- Parent mode: PIN (scrypt hash) unlocks a browser via an HttpOnly cookie with an idle
  timeout; tokens are in memory. No PIN set = open. Settings routes and Google sign-in
  start need it; the Google callback relies on its single-use state instead.
- Static CSS/JS links carry a `?v=<mtime>` so screens pick up updates instead of cached
  files.
- On-screen keyboard is built into the page, not an OS keyboard (`app/static/keyboard.js`).
- Keyboard, dimming and sleep run only in the browser marked as the wall display
  (localStorage `wallDisplay`, set by the Settings switch or `?kiosk=1`), so phones and
  laptops keep their own keyboards and never blank. M13's kiosk launch should open
  `/?kiosk=1`.
- Dimming is a black overlay (cheap on a Pi), not a CSS filter on the page; open sheets get
  a brightness filter because they sit above it in the top layer.
- Screen schedule options live in Settings → Screen (`app_settings`), shared by every wall
  display.
- Homework identity is the Canvas assignment id from the item URL, not the raw UID, because
  overrides change the UID (see README). Falls back to the UID if a URL has no id.
- Homework page: a tab per student (their color, "N due" badge); columns Due today,
  Coming up, Overdue. Homework rows and statuses are keyed per student
  (`member_id`, `item_key`), so the same Canvas assignment can belong to two students.
- Calendar and Homework are separate pages with big tabs; counts live on the student tabs.
- Calendars added in Settings (.ics links/files) are stored in the database, not `.env`, so
  they apply without a restart and get backed up with the data volume.
- Plain JS (`app/static/app.js`) swaps panel fragments; htmx not needed so far.
- Homework statuses (`homework_status`, history in `homework_status_log`): Submitted by
  the student, Completed only by a parent; Blocked/Locked need "I emailed my teacher"
  (attestation, nothing is sent). Parent = unlocked screen (or no PIN set).
- Parent-only pages redirect to `/parent/unlock?next=…` and continue there after the PIN.
- Fresh installs start with no family members unless FAMILY_MEMBERS is set.
- Month views: whole Sunday-first weeks; four lines per day cell (four items, or three and
  "+N more"); tapping a day opens a sheet. The week's Month button goes to the month its
  Wednesday falls in; the month's Week button goes to this week (current month) or the
  month's first week.
- Declined invites (Google only): hidden when the attendee that is the connected account,
  or Google's `self` attendee (the calendar's owner), has declined. Stored as
  `google_events.declined`; .ics calendars aren't filtered.
- Household is one top tab with three pages (Lists, Chores, Meals) rather than a tab
  each, to keep the top bar readable. Anyone can use it; chores are added and deleted
  only in parent mode, so nobody deletes their own chores.
- Chore check marks are stored per chore and day (`chore_checks`); a weekly chore's mark
  is keyed by the week's Sunday. Days are Sunday = 0 to match the Sunday-first week.
- Quick-add forms (`data-quick-add`, the shopping box) empty as soon as they're sent and
  stay focused, so several items can be added in a row; the on-screen keyboard's Enter
  doesn't close for them.
- Screensaver is its own page (`/screensaver?back=…`), reached by screen.js after the
  idle time; it reuses the page's 10-minute reload to stay current. Weather and sayings are
  fetched by a background job every 30 minutes and stored, never during a page load.
- The day's saying is stored (`daily_sayings`) when first picked, including by the
  background job, so yesterday's riddle answer exists even if the screensaver never ran.
- Weather icons are inline SVG, not emoji: the Pi's browser may have no color emoji font.
- Two-way edits target Google's instance id for a single occurrence and the recurring
  master only when "Every event in the series" is chosen explicitly.
- Google API is called over plain HTTPS (`app/google/`), no Google client libraries.
- Recurring events are expanded locally from RRULEs (not `singleEvents=true`), so incremental
  sync tokens work and infinite series stay bounded to the display window.
- Google: one OAuth sign-in (Parent A's account), which has edit access to all family calendars,
  including the shared "Family" calendar owned by Parent B's account.

## Open items

- Chores can't be edited, only deleted and re-added (which loses their check marks), and
  can't be reordered. To-dos can't be edited either.
- Meals are per week only; there's no list of saved recipes to reuse.
- Screensaver content doesn't move around; fine for LCDs, but an OLED screen would want
  it to shift now and then.
- RSS feeds are parsed with the standard library's XML parser (no `defusedxml`); feed links
  come from the parent-only Settings page.
- The keyboard is English QWERTY only; no long-press accents or emoji.
- Dimming is software only (a black layer); M13 could drive the Pi display's real
  backlight instead.
- Canvas feed has no submission status: on first sync, a month of past items show as
  overdue until checked off (limited to HOMEWORK_OVERDUE_DAYS).
- Homework month view is read-only (tap a day to see statuses); check-offs happen in List.
- Homework opens on the first student; it doesn't remember the last tab chosen.
- Sample events: turn off with SEED_SAMPLE_DATA=false once Google is connected.
- Colors: Google event color > person color (Settings → Family) > Google calendar color for
  "Family" calendars. Events on the shared Family calendar without their own color use the
  Family calendar's Google color (purple), not gray.
- Recurring "this and following events" isn't offered (only one / whole series).
- Edits are last-write-wins (no etag check).
- Hosting: GitHub repo; decide GHCR image vs. build on homeserver before M14.
- Public release: adding .ics links from Settings means the server fetches user-supplied
  URLs; require auth (AUTH_MODE) and consider blocking private-network addresses.
