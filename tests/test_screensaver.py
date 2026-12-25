import json
from datetime import UTC, date, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
import time_machine
from fastapi.testclient import TestClient

from app.db import connect
from app.main import create_app
from app.services import household, sayings, weather
from tests.conftest import make_settings

NOW = datetime(2026, 12, 16, 17, 0, tzinfo=UTC)  # Wed Dec 16, noon in New York
TODAY = date(2026, 12, 16)

FORECAST = {
    "current": {"temperature_2m": 61.4, "weather_code": 2},
    "daily": {
        "time": ["2026-12-16", "2026-12-17", "2026-12-18"],
        "weather_code": [2, 63, 71],
        "temperature_2m_max": [68.2, 60.0, 33.5],
        "temperature_2m_min": [50.1, 48.9, 20.0],
        "precipitation_probability_max": [10, 80, None],
    },
}
GEOCODE = {"results": [{"name": "Orlando", "admin1": "Florida", "country": "United States",
                        "country_code": "US", "latitude": 28.538, "longitude": -81.379}]}

RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>Q</title>
<item><title>Ada Lovelace</title><description>&lt;p&gt;The more I study, the more
insatiable do I feel my genius for it.&lt;/p&gt;</description></item>
<item><title>Grace Hopper</title><description>A ship in port is safe.</description></item>
</channel></rss>"""
ATOM = b"""<feed xmlns="http://www.w3.org/2005/Atom"><title>R</title>
<entry><title>What has keys but can't open locks?</title><summary>A piano</summary></entry>
</feed>"""


class FakeWeb:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, url):
        self.calls.append(url)
        for prefix, body in self.routes.items():
            if url.startswith(prefix):
                if isinstance(body, Exception):
                    raise body
                return body if isinstance(body, bytes) else json.dumps(body).encode()
        raise OSError("no route")


# ---------- weather ----------

def test_geocode_place_or_coordinates():
    web = FakeWeb({weather.GEOCODE_URL: GEOCODE})
    assert weather.geocode("  orlando ", web) == ("Orlando, Florida", 28.538, -81.379)
    assert parse_qs(urlsplit(web.calls[0]).query)["name"] == ["orlando"]
    assert weather.geocode("28.5, -81.4") == ("28.500, -81.400", 28.5, -81.4)
    with pytest.raises(weather.WeatherError, match="Latitude"):
        weather.geocode("95, 10")
    with pytest.raises(weather.WeatherError, match="Couldn't find"):
        weather.geocode("Nowhere", FakeWeb({weather.GEOCODE_URL: {}}))


def test_forecast_is_stored_and_kept_on_failure(db):
    weather.set_place(db, "Orlando, Florida", 28.5, -81.4, "fahrenheit")
    web = FakeWeb({weather.FORECAST_URL: FORECAST})
    assert weather.refresh(db, "America/New_York", NOW, web)
    q = parse_qs(urlsplit(web.calls[0]).query)
    assert q["timezone"] == ["America/New_York"] and q["temperature_unit"] == ["fahrenheit"]

    w = weather.load(db, TODAY, NOW)
    assert (w.now_temp, w.now_label, w.unit, w.stale) == (61, "Partly cloudy", "°F", False)
    assert [(d.label, d.icon, d.high, d.low, d.rain_chance) for d in w.days] == [
        ("Partly cloudy", "partly", 68, 50, 10), ("Rain", "rain", 60, 49, 80),
        ("Light snow", "snow", 34, 20, None)]

    assert not weather.refresh(db, "America/New_York", NOW, FakeWeb({}))
    later = weather.load(db, TODAY + timedelta(days=1), NOW + timedelta(hours=5))
    assert later.stale and later.now_temp is None  # old "now" hidden; days still shown
    assert [d.date for d in later.days] == [date(2026, 12, 17), date(2026, 12, 18)]
    assert "Couldn't reach" in db.execute("SELECT last_error FROM weather").fetchone()[0]


# ---------- sayings ----------

def test_text_file_sayings_go_in_turn(db):
    n = sayings.set_file(db, b"\xef\xbb\xbf# riddles\nWhat runs but never walks? | A river\n\n"
                             b"What has hands but can't clap? | A clock\n", sayings.RIDDLE)
    assert n == 2
    first = sayings.of_the_day(db, TODAY)
    second = sayings.of_the_day(db, TODAY + timedelta(days=1))
    assert {first.text, second.text} == {"What runs but never walks?",
                                         "What has hands but can't clap?"}
    assert sayings.of_the_day(db, TODAY) == first  # stays put all day
    assert sayings.yesterdays_riddle(db, TODAY + timedelta(days=1)) == first
    with pytest.raises(sayings.SayingError, match="no sayings"):
        sayings.set_file(db, b"# nothing\n\n", sayings.QUOTE)


def test_rss_quotes_and_atom_riddles(db):
    n = sayings.set_feed(db, "webcal://quotes.example/feed", sayings.QUOTE, NOW,
                         FakeWeb({"https://quotes.example/": RSS}))
    assert n == 2
    q = sayings.of_the_day(db, TODAY)
    assert q.text.startswith("The more I study") and q.attribution == "Ada Lovelace"
    # The feed didn't change by tomorrow: don't repeat, take the next entry.
    assert sayings.of_the_day(db, TODAY + timedelta(days=1)).attribution == "Grace Hopper"

    sayings.set_feed(db, "https://riddles.example/atom", sayings.RIDDLE, NOW,
                     FakeWeb({"https://riddles.example/": ATOM}))
    r = sayings.of_the_day(db, TODAY + timedelta(days=2))
    assert (r.text, r.answer) == ("What has keys but can't open locks?", "A piano")

    with pytest.raises(sayings.SayingError, match="isn't an RSS"):
        sayings.parse_feed(b"<html>nope", sayings.QUOTE)
    with pytest.raises(sayings.SayingError, match="https://"):
        sayings.set_feed(db, "ftp://x", sayings.QUOTE, NOW)


def test_feeds_with_entities_are_refused(db):
    bomb = (b'<!DOCTYPE rss [<!ENTITY a "haha"><!ENTITY b "&a;&a;&a;">]>'
            b"<rss><channel><item><title>x</title><description>&b;</description></item>"
            b"</channel></rss>")
    local_file = bomb.replace(b'<!ENTITY a "haha">', b'<!ENTITY a SYSTEM "file:///etc/passwd">')
    for data in (bomb, local_file):
        with pytest.raises(sayings.SayingError, match="aren't safe"):
            sayings.parse_feed(data, sayings.QUOTE)

    # A feed that turns bad later keeps the last good entries.
    sayings.set_feed(db, "https://q.example/rss", sayings.QUOTE, NOW,
                     FakeWeb({"https://q.example/": RSS}))
    assert not sayings.refresh(db, NOW, FakeWeb({"https://q.example/": bomb}), force=True)
    assert len(sayings._candidates(sayings.source(db))) == 2
    assert "aren't safe" in sayings.source(db)["last_error"]


def test_feed_doctype_and_encodings():
    # Old RSS feeds have a DOCTYPE without entities of their own.
    old = RSS.replace(b'<rss version', b'<!DOCTYPE rss PUBLIC "-//Netscape//DTD RSS 0.91//EN"'
                      b' "http://my.netscape.com/publish/formats/rss-0.91.dtd"><rss version')
    assert len(sayings.parse_feed(old, sayings.QUOTE)) == 2
    for encoding in (b"nonsense-1", b"shift_jis"):
        with pytest.raises(sayings.SayingError, match="isn't an RSS"):
            sayings.parse_feed(RSS.replace(b'"1.0"', b'"1.0" encoding="' + encoding + b'"'),
                               sayings.QUOTE)


def test_feed_refreshes_every_few_hours(db):
    web = FakeWeb({"https://q.example/": RSS})
    sayings.set_feed(db, "https://q.example/rss", sayings.QUOTE, NOW, web)
    sayings.refresh(db, NOW + timedelta(hours=1), web)
    assert len(web.calls) == 1
    sayings.refresh(db, NOW + timedelta(hours=4), web)
    assert len(web.calls) == 2
    assert not sayings.refresh(db, NOW + timedelta(hours=8), FakeWeb({}), force=True)
    assert len(sayings._candidates(sayings.source(db))) == 2  # last good entries kept


# ---------- page and settings ----------

@pytest.fixture
def sclient(tmp_path):
    with time_machine.travel(NOW, tick=False), \
            TestClient(create_app(make_settings(tmp_path, seed_sample_data=False))) as c:
        c.app.state.web_fetcher = FakeWeb({weather.GEOCODE_URL: GEOCODE,
                                           weather.FORECAST_URL: FORECAST,
                                           "https://q.example/": RSS})
        yield c


def test_screensaver_page(sclient):
    db = connect(sclient.app.state.settings.db_path)
    with db:
        db.execute("INSERT INTO events (source, external_id, title, all_day, start_at, end_at)"
                   " VALUES ('test', 'x', 'Dentist', 0, '2026-12-16T19:15:00Z',"
                   " '2026-12-16T20:00:00Z')")
    household.save_meal(db, TODAY, "dinner", "Tacos", "")
    db.close()

    r = sclient.get("/screensaver?back=/household/lists")
    assert r.status_code == 200
    page = r.text
    assert 'class="saver" href="/household/lists"' in page
    assert "Dentist" in page and "2:15 PM" in page and "Tacos" in page and "Not planned" in page
    assert 'class="topbar"' not in page and "Riddle" not in page and "wx-now" not in page

    for bad in ("//evil.example", "https://evil.example", "/screensaver"):
        assert 'href="/week"' in sclient.get(f"/screensaver?back={bad}").text


def test_settings_weather_and_sayings(sclient):
    r = sclient.post("/settings/weather", data={"place": "Orlando", "units": "celsius"},
                     follow_redirects=False)
    assert "Weather%20for%20Orlando%2C%20Florida" in r.headers["location"]
    page = sclient.get("/settings").text
    assert "Orlando, Florida · °C" in page and "today partly cloudy, 68° / 50°" in page
    saver = sclient.get("/screensaver").text
    assert "wx-now" in saver and "61°C" in saver

    r = sclient.post("/settings/weather", data={"place": "  "})
    assert "Enter a town" in r.text

    r = sclient.post("/settings/sayings", data={"mode": "quote", "url": "https://q.example/rss"})
    assert "Feed has 2 quotes right now" in r.text
    saver = sclient.get("/screensaver").text
    assert "The more I study" in saver and "— Ada Lovelace" in saver

    r = sclient.post("/settings/sayings", data={"mode": "riddle"},
                     files={"file": ("r.txt", b"Riddle one? | Yes\n", "text/plain")})
    assert "Found 1 riddle" in r.text
    saver = sclient.get("/screensaver").text
    assert "Riddle of the day" in saver and "Riddle one?" in saver and "Yes" not in saver

    sclient.post("/settings/sayings/clear")
    sclient.post("/settings/weather/clear")
    saver = sclient.get("/screensaver").text
    assert "Riddle" not in saver and "wx-now" not in saver
