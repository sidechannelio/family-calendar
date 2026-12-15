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
`tests/test_timeutil.py` and `tests/test_calendar.py`.

## Configuration (`.env`)

| Variable | Default | Notes |
|---|---|---|
| `DATA_DIR` | `./data` | Container uses `/data` |
| `APP_TIMEZONE` | `America/New_York` | All day boundaries are computed in this zone |
| `FAMILY_MEMBERS` | placeholders | `Name:color,...`; colors: orange, red, blue, pink, green, purple, teal, yellow or `#hex`. Kept out of git on purpose |
| `SEED_SAMPLE_DATA` | `true` | Sample events for the current week; `false` removes them |
| `AUTH_MODE` | `none` | Open on the LAN. Auth modes plug into `app/auth.py` later |
| `CANVAS_ICS_URL` | empty | Milestone 2. Secret: contains a private token |
| `LOG_LEVEL` | `info` | |

`.env` and `data/` are git-ignored. Secrets are never logged (`SecretStr`).

## Docker

```bash
docker compose up -d --build
curl http://localhost:8765/healthz
```

The image runs as a non-root user, has a built-in health check, and the compose file caps
it at 256 MB / half a CPU so it sits quietly next to Jellyfin on homeserver. Data lives in
the `calendar-data` volume.

## Layout

```
app/
  main.py          app factory; startup runs migrations, syncs members, seeds samples
  config.py        settings from env, member/color parsing
  db.py            SQLite connection + plain-SQL migration runner (app/migrations/)
  auth.py          single place where access control plugs in
  sample.py        generated sample events
  routes/          health.py (/healthz), views.py (/week)
  services/        timeutil.py (TZ/DST helpers), calendar.py (day layout)
  sync/            Canvas and Google sync jobs (M2+)
  templates/, static/
tests/
```

Data conventions:

- Timed events are stored in UTC (`YYYY-MM-DDTHH:MM:SSZ`), shown in `APP_TIMEZONE`.
- All-day events are stored as local dates with an exclusive end date (Google/iCal style).
- Timed events that cross midnight show in the all-day row with "from"/"until" hints.

## Access and privacy

This holds a child's schedule. Plan:

- On the LAN the kiosk opens `http://<server-ip>:8765` with no login (`AUTH_MODE=none`).
- Nothing is exposed to the internet except through Cloudflare Tunnel + Cloudflare Access
  on `calendar.example.com` (Milestone 6). An app-level check (Cloudflare Access JWT or
  a kiosk device token) can be switched on via `AUTH_MODE` without touching routes.
