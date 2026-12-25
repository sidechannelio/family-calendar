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
| 13 | Dark mode: Light, Dark or Match each device, in Settings → Appearance | Done |
| 14 | Canvas links open the assignment (or the course's grades), not the Canvas calendar | Done |
| 15 | Deploy: image built by GitHub Actions to GHCR, Arcane stack on homeserver, Cloudflare Tunnel | Done |
| 16 | Protect remote access: Cloudflare Access in front of the tunnel, and the app checks Access's token | Done |
| 17 | Homework remembers the last student tab | Done |
| 18 | Homework month view: check off and change statuses from the day sheet | Done |
| 19 | Edit chores and to-dos; reorder chores | Done |
| 20 | Meals: saved recipes to reuse | Done |
| 21 | RSS feeds parsed with `defusedxml` | Done |
| 22 | On-screen keyboard: long-press accents and emoji | Done |
| 23 | First Canvas sync doesn't flood Overdue with old items | Done |
| 24 | Recurring Google events: "This and following events" | Done |
| 25 | Google edits: detect conflicting changes (etag) instead of last-write-wins | Next |
| 26 | Screensaver content shifts now and then (OLED burn-in) | |
| 27 | Hardware dimming: drive the Pi display's backlight | |
| 28 | Kiosk: Pi 3 setup script (autostart, hidden cursor, power-loss recovery) | |
| 29 | Harden: DB backups, .ics fetches can't reach private addresses, Google sign-in on the public address | |

Order of 14 and 17–27 set 2026-12-15; 16 added first on 2026-12-17 when the tunnel went live without a login. 28 and 29 come last.
2026-12-21: chores and to-dos, recipes, `defusedxml` and keyboard accents (19–22) moved ahead as one batch; the Canvas and Google items follow as 23–25.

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

**13. Dark mode**
- One household setting, Settings → Appearance: Light (default), Dark, or Match each device
  (follows each screen's own light/dark setting).

### Milestones 14–29 (added 2026-12-15; details to confirm before each starts)

**14. Canvas links go to the assignment**
- Today "Canvas" links use the feed's item URL, which opens the Canvas calendar
  (`/calendar?include_contexts=course_<course id>&…#assignment_<id>`).
- That URL already holds both ids, so the link can be built as
  `https://<school host>/courses/<course id>/assignments/<assignment id>` with no Canvas
  API or token. Overrides (`event-assignment-override-*`) carry the same assignment id.
- If there's a course id but no assignment id: `/courses/<course id>/grades`. If neither,
  keep the feed URL.
- To check on the real school: the assignment page opens for a parent (observer) account
  and for the student; the grades page for an observer may need the student picked.
- Done: the link is computed when items are loaded (`item_link`), so stored rows keep the
  feed's URL and no migration or re-sync is needed. Links that aren't http(s) are dropped.

**15. Deploy** (done 2026-12-16)
- `.github/workflows/image.yml`: tests, then builds `ghcr.io/sidechannelio/family-calendar`
  (public package). `deploy/compose.yaml` runs it in Arcane on homeserver; the dev database
  was copied into the `calendar-data` volume.
- Cloudflare Tunnel publishes `calendar.example.com`. It went live with no login in front
  of it: anyone with the address could see and change everything but Settings. Hence 16.

**16. Protect remote access**
- Done 2026-12-18 (no code): Access application "Family Calendar" on the tunnel's
  hostname, policy "Family calendar - family members" allowing only the four family email
  addresses, 1-month session. Checked from outside: every path, including `/healthz`,
  static files and POSTs, redirects to the Access sign-in.
- App side, as a second lock if Access is ever misconfigured or removed:
  `AUTH_MODE=cloudflare-access` verifies the `Cf-Access-Jwt-Assertion` header (RS256,
  the team's public keys from `https://<team>.cloudflareaccess.com/cdn-cgi/access/certs`,
  audience = the application's AUD tag). Requests that came through Cloudflare (they carry
  `Cf-Ray`) without a valid token get 403. Requests straight to port 8765 on the LAN (the
  kiosk) have no Cloudflare headers and stay open, since the port isn't published to the
  internet.
- `/healthz` stays open for the container health check (and `/static/`).
- Done: `AUTH_MODE=cloudflare-access` with `CF_ACCESS_TEAM_DOMAIN`/`CF_ACCESS_AUD`
  (PyJWT; keys cached an hour, refetched on rotation). Cookie `CF_Authorization` is
  accepted when the header is missing. Key fetch failure is 503 (fails closed).
- To decide: whether the kiosk later gets a device token too, so the LAN isn't trusted.

**17. Homework remembers the last student tab**
- Opening Homework (and the homework month view) goes to the student chosen last on that
  screen, not always the first.
- Done: a per-device cookie (`hw_student`, path `/homework`, ~13 months) set whenever a
  student is shown; List and Month share it. Each phone and the wall keep their own. A
  student who's been removed falls back to the first tab.

**18. Homework month view check-offs**
- The day sheet in the homework month view offers the same check-off and status actions as
  List (Submitted, Blocked, Locked, Expired; parent approve / send back).
- Done: tapping a row checks it off like List; a past-due item, one a parent already
  completed, or any item on an unlocked parent screen opens the status sheet (a parent
  approves with Completed and sends back with Still to do). The day sheet and the month
  grid redraw together, so the colors and the Review count stay current.
- Found while checking: at phone width the month grid (homework and calendar) is wider
  than the screen and clipped on the right. Not a regression; needs its own fix.

**19. Edit chores and to-dos; reorder chores**
- Chores: change name, assignee and schedule without losing check marks; parent mode, like
  adding. Drag or up/down to reorder.
- To-dos: edit text, assignee and due date.
- Done: Manage chores has Edit (the add form, filled in; saves in place) and up/down
  buttons. Check marks are kept; a day taken off the schedule just isn't shown, and
  switching to or from "Once a week" clears them (weekly checks are kept per week). To-dos
  get a pencil that opens an edit sheet; anyone can edit, like adding.
- Found while checking: in a 1024px-wide window the Household pages' top bar (both sets of
  tabs plus the lock and gear) is wider than the screen, so the page scrolls sideways. Not
  a regression; goes with the phone-width month grid fix noted under 18.

**20. Saved recipes**
- Keep meals as recipes (name, ingredients) to pick when planning a week; ingredients still
  go to the shopping list.
- Done: "Use a recipe" in the meal sheet fills in the name and ingredients, which can be
  changed before saving. "Save as a recipe too" keeps a meal as a recipe, updating the one
  with the same name. Meals → Recipes lists, adds, edits and deletes them; anyone can, like
  the rest of Meals. Planning copies the recipe, so editing or deleting it later leaves
  planned meals alone.
- Found while checking, and fixed: delete confirmations (chores, family members, calendars)
  broke when the name had an apostrophe, so it was deleted without asking. Forms now carry
  the question in `data-confirm` and app.js asks it.

**21. `defusedxml` for RSS**
- Parse sayings feeds with `defusedxml` instead of the standard library parser.
- Done: a feed that declares its own entities is refused with a message (Settings) or keeps
  the last good entries (background refresh). A plain DOCTYPE, which some old RSS feeds
  have, is still fine. A feed in an unknown encoding is now an error message, not a crash.

**22. Keyboard accents and emoji**
- Long-press a letter for accented versions; an emoji page. Needs an emoji font on the Pi
  (or a small built-in set).
- Done, with the font on the Pi (`fonts-noto-color-emoji`): emoji from phones and Google
  show too, which a built-in set wouldn't cover. Hold a letter (or `? ! $ - ' "`) for a bar
  of accents: slide to one, or let go and tap it. 😊 opens six pages of 31 emoji, nothing
  newer than 2018. Neither is offered in link, email or password fields.
- Found while checking, and fixed: since dark mode (13), eight light-theme colors in
  `app.css` were defined as themselves, so overdue red, warnings, today's outline and the
  keyboard's background were missing in light mode. Restored from git history.

**23. First Canvas sync**
- The feed has no submission status, so a new feed's past items (up to
  HOMEWORK_OVERDUE_DAYS) all show as overdue until checked off.
- Option to decide: items already past due when a feed is first added start as Completed
  (or hidden), or a one-time "Already done?" list lets a parent clear them in one go.
- Done, with the list: `homework_feeds.catch_up_before` holds the day the feed was added;
  its past-due items with no status stay out of Overdue and the tab badges until a parent
  answers. Feeds added before this are left alone. The month view still shows them as late.

**24. "This and following events"**
- Third choice when editing or deleting a recurring Google event: split the series at this
  occurrence (end the old RRULE with UNTIL, create a new series from here).
- Decided: later occurrences changed on their own keep their changes (Google resets them on
  a split, so they're copied to the new series). Deleting "this and following" removes them.
- Done: new series first, then the one-off changes, and the old series ended last; any
  failure before that removes the new series again. Only tested against the fake Google in
  `tests/`: try it once on a throwaway real series.

**25. Google edit conflicts**
- Send the event's etag with edits (`If-Match`); if Google says it changed, show the latest
  version and ask before overwriting.

**26. Screensaver shift**
- Move the screensaver layout a little every few minutes so nothing stays lit in one place.

**27. Hardware dimming**
- Drive the Pi display's real backlight for night dimming and screen off, instead of (or as
  well as) the black overlay. Needs a small helper on the Pi; ties in with 28.

**28. Kiosk**
- Pi 3 setup script: browser autostart on `/?kiosk=1`, hidden cursor, recovery after a
  power cut. Installs `fonts-noto-color-emoji` (22).

**29. Harden**
- DB backups of the `calendar-data` volume (SQLite backup, kept off the server).
- Settings fetches user-supplied .ics links: block private-network addresses.
- Google sign-in redirect URI is still `http://localhost:8765/...`; move it to the public
  address (behind Access) so reconnecting doesn't need an SSH tunnel.

## Decisions

- Port 8765 (8080 is taken on homeserver).
- Week starts Sunday. Layout: seven day columns with event lists plus a homework panel.
- Remote access: Cloudflare Tunnel + Access, and `AUTH_MODE=cloudflare-access` makes the app
  verify Access's token on anything that came through Cloudflare. The LAN (kiosk) stays
  open; the container port must never be published to the internet.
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
  laptops keep their own keyboards and never blank. M28's kiosk launch should open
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
- Colors: Google event color > person color (Settings → Family) > Google calendar color for
  "Family" calendars. Events on the shared Family calendar without their own color use the
  Family calendar's Google color (purple), not gray.
- Theme: `theme` option in `app_settings`, written as `<html data-theme>` by the server so
  there's no flash. All colors in `app.css` are tokens on `:root`; dark values apply for
  `data-theme=dark`, and for `system` under `prefers-color-scheme: dark`. The screensaver
  is always dark.

## Open items

All earlier open items are now milestones 14–29.
