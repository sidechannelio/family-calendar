-- Screensaver: weather for one place, and a quote or riddle of the day.

-- The place to show weather for (looked up once in Settings) and its last forecast.
CREATE TABLE weather (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    place TEXT NOT NULL,
    latitude REAL NOT NULL,
    longitude REAL NOT NULL,
    units TEXT NOT NULL DEFAULT 'fahrenheit' CHECK (units IN ('fahrenheit', 'celsius')),
    forecast_json TEXT,              -- Open-Meteo's response, as last fetched
    fetched_at TEXT,
    last_error TEXT
);

-- Where sayings come from: an RSS/Atom feed link or an uploaded text file.
CREATE TABLE saying_source (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    mode TEXT NOT NULL CHECK (mode IN ('quote', 'riddle')),
    url TEXT,                        -- feed link, or NULL for an uploaded file
    content TEXT,                    -- the uploaded file
    items_json TEXT,                 -- entries from the last good fetch
    fetched_at TEXT,
    last_error TEXT
);

-- The saying picked for each day, so it stays put all day and yesterday's riddle answer
-- can be shown.
CREATE TABLE daily_sayings (
    day TEXT PRIMARY KEY,            -- local YYYY-MM-DD
    mode TEXT NOT NULL,
    text TEXT NOT NULL,
    answer TEXT,                     -- riddles
    attribution TEXT                 -- quotes
);
