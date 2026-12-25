# Family Calendar

A self-hosted family wall calendar: week and month views color-coded by person, Google
Calendar events, and Canvas homework, shown full-screen on a Raspberry Pi touchscreen.

Status by milestone is in [PLAN.md](PLAN.md).

## Stack

- Python 3.12, FastAPI, Jinja2 templates, a little plain JavaScript (no front-end framework;
  the kiosk is a Pi 3 with 1 GB RAM)
- SQLite in `DATA_DIR` (a Docker volume in production)
- One uvicorn worker on port **8765**, so background sync jobs run exactly once

## Run locally

```bash
cp .env.example .env        # then edit FAMILY_MEMBERS etc.
uv sync
uv run uvicorn app.main:app --port 8765 --reload
```

Open http://localhost:8765. With `SEED_SAMPLE_DATA=true` the current week is filled with
generated sample events.

## Tests

```bash
uv run pytest
uv run ruff check .
```

Time zone, all-day and DST handling live in `app/services/` and are covered in
`tests/test_timeutil.py` and `tests/test_calendar.py`. Feed refreshes are covered in
`tests/test_canvas.py` against `tests/fixtures/canvas_feed.ics`, a sanitized copy of the
real feed's structure (no real names or assignments). Google sync is covered in
`tests/test_google.py` against an in-memory fake of Google's API (`tests/fake_google.py`),
recurrence rules in `tests/test_recurrence.py`, .ics calendars in `tests/test_ics.py`, and
event colors and two-way editing in `tests/test_google_writes.py`.

## Configuration

Most options are managed in **Settings** (parent PIN required once one is set) and stored in
the database, so they apply immediately with no restart. `.env` provides first-run defaults
for those and holds the server-level options that can't be changed from the screen.

**`.env` only** (restart to change):

| Variable | Default | Notes |
|---|---|---|
| `DATA_DIR` | `./data` | Container uses `/data` |
| `APP_TIMEZONE` | `America/New_York` | All day boundaries are computed in this zone |
| `AUTH_MODE` | `none` | `none`: open (LAN only). `cloudflare-access`: requests through Cloudflare need a valid Access token (see Access and privacy) |
| `CF_ACCESS_TEAM_DOMAIN` | empty | For `cloudflare-access`: `<team>.cloudflareaccess.com` |
| `CF_ACCESS_AUD` | empty | For `cloudflare-access`: the Access application's AUD tag |
| `SEED_SAMPLE_DATA` | `true` | Sample events for the current week; `false` removes them |
| `CANVAS_ICS_URL` | empty | Legacy single Canvas feed. Moved once into Settings → Homework feeds for the first student at startup; remove it from `.env` afterwards |
| `HOMEWORK_MEMBER` | empty | First run only: marks this member as a student |
| `LOG_LEVEL` | `info` | |

**Defaults for Settings** (a value saved in Settings wins over `.env` from then on):

| Variable | Default | Settings section |
|---|---|---|
| `FAMILY_MEMBERS` | empty | Family. Only used to fill an empty database the first time (empty: start with nobody and add people in Settings); `Name:color,...` with orange, red, blue, pink, green, purple, teal, yellow or `#hex` |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | empty | Google Calendar → Google OAuth client. The secret is write-only in Settings |
| `GOOGLE_REDIRECT_URI` | `http://localhost:8765/auth/google/callback` | Same; must match the client's authorized redirect URI |
| `GOOGLE_REFRESH_MINUTES` | `5` | Updates and homework |
| `ICS_REFRESH_MINUTES` | `30` | Updates and homework |
| `CANVAS_REFRESH_MINUTES` | `30` | Updates and homework |
| `HOMEWORK_OVERDUE_DAYS` | `7` | Updates and homework: unchecked items due within this many past days show as overdue |
| `HOMEWORK_UPCOMING_DAYS` | `7` | Updates and homework |
| `PARENT_UNLOCK_MINUTES` | `5` | Parent PIN: relock after this long without a parent action |
| `DIM_ENABLED`, `DIM_START`, `DIM_END`, `DIM_BRIGHTNESS` | `false`, `21:00`, `06:30`, `40` | Screen: night dimming (brightness in %) |
| `SLEEP_ENABLED`, `SLEEP_START`, `SLEEP_END`, `WAKE_MINUTES` | `false`, `23:00`, `06:00`, `5` | Screen: blank the screen; a tap wakes it for this many minutes |
| `SCREENSAVER_ENABLED`, `SCREENSAVER_MINUTES` | `true`, `10` | Screensaver: show it after this many minutes without a touch |

`.env` and `data/` are git-ignored. Secrets are never logged (`SecretStr`).

## Docker

```bash
docker compose up -d --build
curl http://localhost:8765/healthz
```

The image runs as a non-root user, has a built-in health check, and the compose file caps
it at 256 MB / half a CPU so it sits quietly next to Jellyfin on homeserver. Data lives in
the `calendar-data` volume.

### Published image (GitHub Actions → GHCR → Arcane)

`.github/workflows/image.yml` runs ruff and the tests, then builds the image and pushes it
to `ghcr.io/sidechannelio/family-calendar`: `:latest` and `:sha-<commit>` on every push to
`main`, `:1.2.3` and `:1.2` for a `v1.2.3` tag. Pull requests are tested and built but not
published.

On the server, `deploy/compose.yaml` runs that image without building. In Arcane: new
project, paste `deploy/compose.yaml`, put the `.env` values in the project's `.env`, deploy.
To update, pull and redeploy the project. If the package on GitHub is private, add a GHCR
registry in Arcane (GitHub username + a token with `read:packages`).

## Layout

```
app/
  main.py          app factory; startup runs migrations, seeds members (first run), loads
                   Settings options, seeds samples
  cli.py           server commands (clear-pin, set-pin)
  config.py        settings from env, member/color parsing
  db.py            SQLite connection + plain-SQL migration runner (app/migrations/)
  auth.py          single place where access control plugs in
  sample.py        generated sample events
  google/          http.py (JSON transport), auth.py (OAuth, token refresh, API session),
                   writes.py (create/edit/delete events)
  routes/          health.py (/healthz), views.py (/week, /month, /day), homework.py (/homework + actions),
                   settings.py (/settings, Google sign-in, .ics calendars), common.py (top bar),
                   events.py (event details and add/edit/delete sheets),
                   parent.py (PIN unlock/lock)
  services/        timeutil.py (TZ/DST helpers), calendar.py (day layout),
                   homework.py (panel grouping, check-offs, sync freshness),
                   recurrence.py (RRULE expansion), members.py (family list),
                   prefs.py (Settings options over .env), parent.py (PIN, parent mode)
  sync/            canvas.py (feed parse + apply), google.py (calendar sync), ics.py (.ics calendars),
                   scheduler.py (periodic jobs)
  templates/, static/
tests/
```

Data conventions:

- Timed events are stored in UTC (`YYYY-MM-DDTHH:MM:SSZ`), shown in `APP_TIMEZONE`.
- All-day events are stored as local dates with an exclusive end date (Google/iCal style).
- Timed events that cross midnight show in the all-day row with "from"/"until" hints.

## Pages

- **Calendar** (`/week`, `/month`): the family week, full width, color-coded by person.
  **Month** shows whole weeks (Sunday first) with up to four events per day ("+N more"
  beyond that); tap a day for its full list, then an event for its details.
- **Homework** (`/homework?student=<id>`): a tab per student in their color, each with
  "N due" (due today plus overdue; red when something is overdue). Columns: Due today,
  Coming up, Overdue. Opens on the first student. **Month**
  (`/homework/month?student=<id>`) puts the student's assignments on their due dates,
  colored by status (to do, past due, waiting for review, blocked/locked, completed,
  expired); tap a day to see its items. Checking things off stays in the List view.
- **Household** (`/household`): Lists, Chores and Meals (see below).
- **Settings** (⚙): family members and colors, parent PIN, Google Calendar, other
  calendars, update intervals. Parent-only once a PIN is set.

## Parent mode

- Set a 4–8 digit PIN under Settings → Parent PIN. Until one is set, anyone can change
  settings (the page says so).
- With a PIN, Settings shows a number pad. The lock button in the top bar unlocks a screen
  for `PARENT_UNLOCK_MINUTES` after the last parent action, and tapping **Parent** locks it
  right away. Each browser (kiosk, phone, laptop) unlocks separately. Opening a
  parent-only page (Settings, Homework review) while locked shows the PIN pad and then
  continues to that page.
- Stored as a salted scrypt hash in the database. Five wrong tries lock the pad for a
  minute. Unlocked screens are held in memory, so a server restart relocks them all, and
  changing the PIN signs out every other screen.
- Forgot the PIN? On the server:
  `docker compose exec calendar python -m app.cli clear-pin` (or `uv run python -m app.cli
  clear-pin` locally), then set a new one in Settings. `set-pin` sets one directly.

## Appearance

Settings → Appearance → **Theme**: Light (default), Dark, or Match each device, which
follows each screen's, phone's or laptop's own light/dark setting. It's one setting for the
whole household. The screensaver is always dark.

## Wall display

The kiosk screen has no keyboard, so a few things run only on the browser marked as the
wall display: Settings → Screen → **This screen is the wall display**, or open any page
with `?kiosk=1` (`?kiosk=0` turns it off). The choice is kept in that browser's
localStorage; phones and laptops are never affected.

- **On-screen keyboard** (`app/static/keyboard.js`): tapping a text field opens a keyboard
  at the bottom of the screen (letters, `?123` symbols, a digit pad for number and PIN
  fields; `/` and `.com` on link fields). Enter submits the form, ⌨▾ hides it. Inside a
  sheet it moves into the sheet, since an open sheet blocks the rest of the page. The
  field's `inputmode` is set to `none` so no OS keyboard appears on top.
  - Hold a letter for its accents (é, ñ, ü…), then slide to one or let go and tap it. Some
    symbols have extras too (`$` → €, `?` → ¿).
  - 😊 opens the emoji pages (word fields only). The Pi needs an emoji font, or they show as
    empty boxes: `sudo apt install fonts-noto-color-emoji`, then restart the browser.
- **Night dimming** and **screen off** (`app/static/screen.js`), set in Settings → Screen:
  dimming lays a black layer over the page; "off" blanks it until tapped. A tap only wakes
  the screen (it doesn't press what's underneath) and keeps it on for `WAKE_MINUTES` after
  the last touch. Open sheets are closed when it goes dark. The page's periodic reload
  doesn't wake it: the state is applied before the first paint.

## Screensaver

On the wall display, after `SCREENSAVER_MINUTES` without a touch (and not while a sheet is
open or a field is being typed in), the screen switches to `/screensaver`: a dark page with
the clock, today's events, today's meals, a 3-day forecast and the quote or riddle of the
day. A tap goes back to the page it came from. Dimming and the off schedule still apply on
top. When the kiosk browser starts, it counts as a touch, so the screen starts out awake.

Set up under Settings → Screensaver (`app/services/weather.py`, `app/services/sayings.py`):

- **Weather**: a town, ZIP code or "latitude, longitude", looked up once with Open-Meteo's
  geocoding (free, no account). The forecast is fetched every 30 minutes and stored; if it
  can't update, the last one stays up (the current temperature is hidden once it's more
  than 3 hours old).
- **Quote or riddle of the day**: an RSS/Atom feed link or a text file with one per line,
  `quote | who said it` or `riddle? | answer` (lines starting with `#` are skipped). Files
  go through their lines one per day; feeds use their newest entry not shown in the last
  month and are re-read every 3 hours. For riddles, the next day shows yesterday's riddle
  with its answer. From a feed, quotes use the entry's text and its title as the author;
  riddles use the title as the riddle and the text as the answer.

## Household

Anyone at the screen can use these; only adding or deleting chores needs the parent PIN.
Code: `app/routes/household.py`, `app/services/household.py`.

- **Lists** (`/household/lists`): the shopping list and to-dos side by side.
  - Shopping: type items in the box and press Enter or Add ("milk, eggs" adds two); the
    box stays ready for the next one. Tap to check an item off ("In the cart"), tap again
    to put it back, **Clear checked** removes the checked ones. Adding something already on
    the list (any case) doesn't duplicate it; adding a checked item puts it back.
  - To-dos: one-off items, optionally for one person and by a date. Sorted by date, undated
    last; overdue ones say so in red. Done items stay visible for a week.
- **Chores** (`/household/chores`): a week chart. Each chore repeats every day, on chosen
  weekdays, or once a week (one wide box, any day that week). Tap a box to check it off for
  that day; earlier days can be checked late, future days can't. Filter by person with the
  chips above the chart. **Manage chores** (parent) adds and deletes chores; deleting one
  also deletes its check marks. No points.
- **Meals** (`/household/meals`): breakfast, lunch and dinner for each day of the week. Tap
  a cell to set the meal and its ingredients (one per line); saving with no name clears it.
  **Add ingredients to shopping** puts one meal's ingredients on the shopping list, and the
  button above the grid does the whole week (for the current week, from today on). Items
  already on the list aren't added twice.
  - Recipes (`/household/meals/recipes`, the **Recipes** button): saved names and
    ingredients. **Use a recipe** in a meal's sheet fills it in; **Save as a recipe too**
    keeps that meal as a recipe, updating the one with the same name (any case). Planned
    meals are copies, so changing or deleting a recipe doesn't change them.

## Homework (Canvas)

Mark students under Settings → Family, then add each one's Canvas calendar feed link under
Settings → Homework feeds (Canvas: Calendar → Calendar Feed). A student can have more than
one feed. The link is checked when added, then fetched at startup and every
`CANVAS_REFRESH_MINUTES` (`app/sync/canvas.py`). What the feed contains and how it's
handled:

- Only assignments (`UID:event-assignment-*`) become homework; course calendar events
  (`event-calendar-event-*`) are skipped.
- Teachers' per-section due dates appear as `event-assignment-override-<n>` with a
  *different* UID. Items are therefore keyed on the assignment id in the item URL
  (`#assignment_<id>`), so a UID change never loses a check mark.
- Date-only items are due by end of day; timed items show "by 10:02 AM".
- The feed links each item to the Canvas *calendar*. The **Canvas** links (beside each item
  in List, in the Month view's day sheet, and on the Review page) instead open the
  assignment itself (`/courses/<course>/assignments/<id>`), built from the
  course and assignment ids in that link; without an assignment id it opens the course's
  grades (`app/sync/canvas.py`, `item_link`). They open in a new tab and are hidden on the
  wall display, whose kiosk browser has no way back from Canvas.
- Statuses live in their own table (`homework_status`) and are never touched by a sync.
  Items and statuses belong to a student, so two kids in the same class each have
  their own.
- Items that leave the feed are hidden, not deleted; if they come back, so does their state.
- If a fetch or parse fails, the last good data stays and the panel says
  "Couldn't reach Canvas · showing data from 2 h ago". Tap that line to retry.
- The feed has **no submission status**, so "overdue" means past due and not checked off
  (or marked) on this screen.
- So a **new feed** doesn't fill Overdue with old work: what was already past due when it
  was added (as far back as Overdue goes) waits on a one-time **Already done?** list
  (`/homework/catch-up`, parent PIN), which opens right after adding the feed. Everything
  starts ticked; untick what's still missing and save. Ticked items become Completed, the
  rest go to Overdue. Until then a notice in the Overdue column (and Settings) links to it.
- The feed URL is a secret: it's stored only in the database, never shown again in
  Settings (only its host) and never logged; errors are redacted.
- Removing a feed removes its assignments from the screen but keeps statuses, so
  re-adding it restores them. Removing a student deletes their feeds and homework.

Manual assignments: tap **+ Add** on a student's tab. They can be removed (×); Canvas items
can't.

### Statuses and parent review

Each homework feed has a **Parent review** switch (Settings → Homework feeds; on by
default, and changeable any time). Turning it off counts anything waiting for review on that
feed as done. Hand-added items follow the student's feeds: reviewed unless every feed has it
off.

**Review off** (e.g. a college student): tapping an item marks it done, tapping again (or
Un-check on the ✓ Completed sheet) undoes it. No statuses, nothing on the Review page.

**Review on**: homework isn't simply checked off; a parent confirms it
(`app/services/homework.py`):

| Status | Who sets it | Notes |
|---|---|---|
| Submitted ("Waiting for review") | student | Tap the box on any item. Tap again to undo until a parent acts |
| Blocked | student, past-due only | Needs "I emailed my teacher" ticked |
| Locked | student, past-due only | Canvas locked it for lateness. Needs the teacher emailed too |
| Expired | student or parent, past-due only | Nothing more can be done; it leaves the list |
| Completed | parent only | Checked by a parent |

- Items due today or later have a quick check box (Submitted). Past-due items open a
  status sheet with all the choices and the item's history.
- Submitted, Blocked and Locked items stay on the Overdue list past the overdue window until
  a parent deals with them. Items with any status don't count toward the tab's "N due".
- **Review** (`/homework/review`, parent PIN) lists everything Submitted, Blocked or Locked
  for every student, plus items marked Expired in the last two weeks. Buttons: Completed,
  Expired, Send back (back to to-do). The Review button shows how many are waiting.
- **✓ Completed** lists completed items; an unlocked parent screen can send one back.
- Every change is logged with who (student or parent screen) and when, shown in the status
  sheet. With no PIN set, every screen counts as a parent.
- Check marks from before this existed were kept as Completed.

## Google Calendar

Connect once from **Settings** (gear icon, or http://localhost:8765/settings):
**Connect Google account** → Google consent → back to Settings. Then tick the calendars to
show, pick the person each belongs to (or "Family"), and **Save**.

- One Google account is connected; it needs access to every calendar you want (shared
  calendars from other accounts are fine).
- On the server, sign in through an SSH tunnel so the `localhost` redirect works and nothing
  is exposed: `ssh -L 8765:localhost:8765 homeserver`, then open http://localhost:8765/settings.
- Sync runs at startup and every `GOOGLE_REFRESH_MINUTES` (`app/sync/google.py`):
  - Raw events are fetched with `singleEvents=false` and an incremental `syncToken`; a 410
    from Google triggers a full re-sync. Calendars that reject every token (Google's public
    holiday calendars do) switch to full syncs automatically.
  - Recurring events are expanded locally (`app/services/recurrence.py`) in the event's own
    time zone, so wall-clock times hold across DST. Moved/edited/cancelled occurrences
    (Google "exceptions") replace or remove the matching occurrence.
  - Expanded occurrences are written to `events` for 90 days back to 400 days ahead.
  - All-day events stay plain dates (end exclusive), never converted through UTC.
  - Invitations that were declined are hidden: by the connected account, or by the owner
    of the calendar the event is on (Google's `self` attendee). A declined series hides
    every occurrence except ones accepted separately. Changing the reply shows it again.
- If Google is unreachable the last synced events stay up, the calendar row shows the error,
  and the main screen shows "Google Calendar updated N min ago". A revoked grant shows
  "Google sign-in needs attention".
- The refresh token lives only in the database (data volume). OAuth codes are redacted from
  the access log. **Disconnect** revokes the grant at Google and deletes synced data.

### Colors

Each event's color is chosen in this order:

1. The event's own Google color (the 11 colors Google Calendar offers, e.g. Tomato, Banana).
2. The person the calendar belongs to (`FAMILY_MEMBERS`).
3. For calendars set to "Family (everyone)", the calendar's own Google color.

Text on light colors (like Banana) switches to dark automatically.

### Adding, editing and deleting (two-way)

- Tap **+ Event** or a day's header to add an event: title, calendar (Google calendars you
  can write to), all day or times, location, color.
- Tap an event for details; **Edit** and **Delete** appear for events on writable Google
  calendars. Calendars from .ics links/files and read-only calendars are view-only.
- **Repeating events change only the tapped occurrence by default.** The edit form asks
  "Only this event / This and following events / Every event in the series" with "Only this
  event" pre-selected, and delete offers a button for each, all confirmed.
- **This and following** ends the series before the tapped event and continues it as a new
  one with the changes (`app/google/split.py`, `_change_following` in
  `app/google/writes.py`). Later events that were changed or deleted on their own stay that
  way: whatever was different about them (time, place, notes…) is put on the new series, and
  the rest follows the edit. The old series is ended last, so an error partway leaves it as
  it was. It can't change the day or switch between all-day and timed, and it's refused for
  series organized by someone else or with unusual rules. Guests aren't emailed.
  Deleting this and following removes the changed ones too.
- Whole-series edits keep the series' dates and change the title, place, color and (for
  timed series) the time of day and length. Switching a series between all-day and timed
  must be done one event at a time.
- After each change the calendar is re-synced from Google, so the screen shows what Google
  stored. Errors (no permission, offline, sign-in expired) are shown in the sheet.
- Last write wins: an edit made elsewhere at the same moment can be overwritten.

## Other calendars (.ics links and files)

Settings → **Other calendars** adds any calendar that publishes an iCal link (college,
school, sports, work) or an exported `.ics` file, assigned to a person or the whole family.

- Saved in the database (data volume), not `.env`: they work immediately, need no restart,
  and are backed up with everything else. Links often contain a private token, so the page
  only ever shows the host name, and errors/logs never include the link.
- Links (`https://`, `http://`, `webcal://`) are re-downloaded every `ICS_REFRESH_MINUTES`;
  the last good copy is kept, so a failed download keeps showing the old events and the
  calendar page shows "<name> updated N h ago". Uploaded files never change until re-added.
- Expansion (`app/sync/ics.py`, via `recurring-ical-events`) handles RRULE/EXDATE/RDATE,
  moved or cancelled occurrences (RECURRENCE-ID, STATUS:CANCELLED), VTIMEZONE (including
  Windows zone names from Outlook/Exchange), X-WR-TIMEZONE, floating times (read as
  `APP_TIMEZONE`), DURATION and all-day events.
- **If this is ever exposed beyond the LAN:** anyone who can open Settings can add a link the
  server will fetch. Turn on authentication (`AUTH_MODE`) first.

## Access and privacy

This holds a child's schedule.

- On the LAN the kiosk opens `http://<server-ip>:8765` with no login.
- From the internet it's reachable only through a Cloudflare Tunnel on
  `calendar.example.com`, with a Cloudflare Access application in front that allows only
  the family's email addresses. **Never publish the container's port to the internet.**
- With `AUTH_MODE=cloudflare-access` (plus `CF_ACCESS_TEAM_DOMAIN` and `CF_ACCESS_AUD`),
  the app checks that too: any request carrying Cloudflare's headers (`Cf-Ray`,
  `Cf-Connecting-IP`) must have a valid Access token (`Cf-Access-Jwt-Assertion`, or the
  `CF_Authorization` cookie): RS256, signed by the team's published keys, for this
  application's AUD, not expired. Otherwise 403, or 503 if the keys can't be fetched.
  So if Access is ever removed or misconfigured, the tunnel shows nothing.
  `/healthz` and `/static/` stay open. Requests without Cloudflare headers (the kiosk, on
  the LAN) are trusted. `app/auth.py`.
