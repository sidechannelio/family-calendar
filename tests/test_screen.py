import json
import re
from urllib.parse import urlencode

FORM = {"content-type": "application/x-www-form-urlencoded"}


def post_form(client, pairs, **kwargs):
    """Repeated field names, as a browser sends a checkbox after its hidden 0."""
    return client.post("/settings/options", content=urlencode(pairs), headers=FORM, **kwargs)


def screen_config(client, path="/week"):
    raw = re.search(r"data-screen='([^']*)'", client.get(path).text).group(1)
    return json.loads(raw.replace("&#34;", '"'))


def test_screen_schedule_is_off_by_default(client):
    assert screen_config(client) == {"dim": None, "sleep": None, "wakeMinutes": 5, "saver": 10}


def test_screen_schedule_saved_in_settings(client):
    # Checkbox fields send a hidden 0 first; a ticked box's 1 comes last and wins.
    r = post_form(client, [
        ("section", "screen"),
        ("dim_enabled", "0"), ("dim_enabled", "1"),
        ("dim_start", "20:30"), ("dim_end", "07:00"), ("dim_brightness", "30"),
        ("sleep_enabled", "0"),
        ("sleep_start", "23:15"), ("sleep_end", "05:45"), ("wake_minutes", "3"),
    ], follow_redirects=False)
    assert "msg=Saved" in r.headers["location"] and "at=screen" in r.headers["location"]
    # Every page carries the schedule, including Settings itself.
    for path in ("/week", "/month", "/homework", "/settings"):
        assert screen_config(client, path) == {
            "dim": ["20:30", "07:00", 30], "sleep": None, "wakeMinutes": 3, "saver": 10}

    page = client.get("/settings").text
    assert re.search(r'name="dim_enabled" type="checkbox" value="1" checked', page)
    assert re.search(r'name="sleep_enabled" type="checkbox" value="1">', page)
    assert 'type="time" required value="23:15"' in page

    post_form(client, [("section", "screen"), ("dim_enabled", "0"),
                       ("sleep_enabled", "0"), ("sleep_enabled", "1")])
    assert screen_config(client) == {"dim": None, "sleep": ["23:15", "05:45"],
                                     "wakeMinutes": 3, "saver": 10}


def test_bad_screen_times_are_rejected(client):
    r = client.post("/settings/options", data={"section": "screen", "dim_start": "25:00"})
    assert "Dim from" in r.text and "use a time like 21:30" in r.text
    r = client.post("/settings/options", data={"section": "screen", "dim_brightness": "5"})
    assert "Brightness while dimmed" in r.text
    assert screen_config(client)["dim"] is None


def test_pages_load_the_keyboard_and_screen_scripts(client):
    page = client.get("/week").text
    for name in ("keyboard.js", "screen.js"):
        src = re.search(rf'src="(/static/{name}[^"]*)"', page).group(1)
        assert client.get(src).status_code == 200
    assert 'id="screen-sleep"' in page and 'id="screen-dim"' in page
    assert 'id="wall-display-switch"' in client.get("/settings").text


def test_theme_defaults_to_light_and_is_saved_in_settings(client):
    assert '<html lang="en" data-theme="light">' in client.get("/week").text
    r = client.post("/settings/options", data={"section": "appearance", "theme": "dark"},
                    follow_redirects=False)
    assert "msg=Saved" in r.headers["location"] and "at=appearance" in r.headers["location"]
    for path in ("/week", "/settings", "/homework"):
        assert 'data-theme="dark"' in client.get(path).text
    page = client.get("/settings").text
    assert 'name="theme" value="dark" checked' in page


def test_unknown_theme_is_rejected(client):
    r = client.post("/settings/options", data={"section": "appearance", "theme": "neon"},
                    follow_redirects=False)
    assert "msg=Saved" not in r.headers["location"]
    assert 'data-theme="light"' in client.get("/week").text


def test_no_color_is_defined_as_itself(client):
    """`--danger: var(--danger)` is a cycle: the browser drops the color without a word."""
    page = client.get("/week").text
    css = client.get(re.search(r'href="(/static/app.css[^"]*)"', page).group(1)).text
    assert re.findall(r"(--[\w-]+):\s*var\(\1\)", css) == []
