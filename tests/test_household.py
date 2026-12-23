import re
from datetime import UTC, date, datetime, timedelta

import pytest
import time_machine
from fastapi.testclient import TestClient

from app.db import connect
from app.main import create_app
from app.services import household as hh
from app.services import parent
from tests.conftest import make_settings

NOW = datetime(2026, 12, 16, 17, 0, tzinfo=UTC)  # Wed Dec 16, noon in New York
TODAY = date(2026, 12, 16)
SUNDAY = date(2026, 12, 13)


def mid(db, name):
    return db.execute("SELECT id FROM members WHERE name = ?", (name,)).fetchone()[0]


# ---------- shopping ----------

def names(items):
    return [i.name for i in items]


def test_shopping_add_check_and_clear(db):
    assert hh.add_shopping(db, "Milk,  eggs , ,bread") == 3
    assert hh.add_shopping(db, "milk") == 0  # already on the list (any case)
    to_buy, bought = hh.shopping_list(db)
    assert names(to_buy) == ["Milk", "eggs", "bread"] and bought == []

    hh.toggle_shopping(db, to_buy[0].id, NOW)
    hh.toggle_shopping(db, to_buy[2].id, NOW + timedelta(minutes=1))
    to_buy, bought = hh.shopping_list(db)
    assert names(to_buy) == ["eggs"] and names(bought) == ["bread", "Milk"]

    assert hh.add_shopping(db, "MILK") == 1  # a checked item goes back on the list
    hh.clear_checked(db)
    to_buy, bought = hh.shopping_list(db)
    assert names(to_buy) == ["Milk", "eggs"] and bought == []


# ---------- to-dos ----------

def test_todos_sort_by_date_and_done_ones_fade_out(db):
    alpha = mid(db, "Alpha")
    hh.add_todo(db, "Someday", None, None)
    late = hh.add_todo(db, "Plumber", alpha, date(2026, 12, 20))
    hh.add_todo(db, "Taxes", None, date(2026, 12, 18))
    todos, done = hh.todo_list(db, NOW)
    assert [t.title for t in todos] == ["Taxes", "Plumber", "Someday"]
    assert todos[1].member.name == "Alpha"

    hh.toggle_todo(db, late, NOW)
    todos, done = hh.todo_list(db, NOW)
    assert [t.title for t in done] == ["Plumber"] and len(todos) == 2
    _, done = hh.todo_list(db, NOW + timedelta(days=8))
    assert done == []  # gone from view after a week (still stored)
    hh.toggle_todo(db, late, NOW)
    assert len(hh.todo_list(db, NOW)[0]) == 3


# ---------- chores ----------

def test_chore_schedules_and_labels(db):
    hh.add_chore(db, "Feed cat", None, hh.DAILY, set())
    hh.add_chore(db, "Trash", mid(db, "Bravo"), hh.DAYS, {1, 4})  # Mon, Thu
    hh.add_chore(db, "Vacuum", None, hh.WEEKLY, {3})  # days ignored for weekly
    hh.add_chore(db, "Every day really", None, hh.DAYS, set(range(7)))
    chores = {c.title: c for c in hh.load_chores(db)}
    assert chores["Trash"].label == "Mon, Thu"
    assert chores["Vacuum"].days == frozenset() and chores["Vacuum"].label == "Once a week"
    assert chores["Every day really"].schedule == hh.DAILY
    with pytest.raises(hh.ChoreError, match="at least one day"):
        hh.add_chore(db, "Nope", None, hh.DAYS, set())

    rows = {r.chore.title: r for r in hh.chore_week(db, SUNDAY)}
    assert rows["Trash"].cells == [None, False, None, None, False, None, None]
    assert rows["Feed cat"].cells == [False] * 7
    assert rows["Vacuum"].cells == []
    assert [r.chore.title for r in hh.chore_week(db, SUNDAY, mid(db, "Bravo"))] == ["Trash"]


def test_checking_chores(db):
    daily = hh.add_chore(db, "Feed cat", None, hh.DAILY, set())
    trash = hh.add_chore(db, "Trash", None, hh.DAYS, {1})
    weekly = hh.add_chore(db, "Vacuum", None, hh.WEEKLY, set())
    tick = dict(today=TODAY, now=NOW)

    hh.toggle_chore(db, daily, date(2026, 12, 14), **tick)  # an earlier day is fine
    hh.toggle_chore(db, weekly, TODAY, **tick)
    rows = {r.chore.title: r for r in hh.chore_week(db, SUNDAY)}
    assert rows["Feed cat"].cells[1] is True and rows["Vacuum"].week_done
    assert not hh.chore_week(db, SUNDAY + timedelta(days=7))[2].week_done  # next week fresh

    hh.toggle_chore(db, daily, date(2026, 12, 14), **tick)  # un-check
    assert hh.chore_week(db, SUNDAY)[0].cells[1] is False
    with pytest.raises(hh.ChoreError, match="hasn't come"):
        hh.toggle_chore(db, daily, TODAY + timedelta(days=1), **tick)
    with pytest.raises(hh.ChoreError, match="Not a day"):
        hh.toggle_chore(db, trash, TODAY, **tick)

    hh.delete_chore(db, daily)
    assert db.execute("SELECT COUNT(*) FROM chore_checks WHERE chore_id = ?",
                      (daily,)).fetchone()[0] == 0


def test_editing_a_chore_keeps_its_check_marks(db):
    dishes = hh.add_chore(db, "Dishes", None, hh.DAILY, set())
    trash = hh.add_chore(db, "Trash", None, hh.DAYS, {1})
    tick = dict(today=TODAY, now=NOW)
    hh.toggle_chore(db, dishes, date(2026, 12, 14), **tick)  # Mon
    hh.toggle_chore(db, dishes, date(2026, 12, 15), **tick)  # Tue

    hh.update_chore(db, dishes, "Load the dishwasher", mid(db, "Bravo"), hh.DAYS, {1, 3})
    row = hh.chore_week(db, SUNDAY)[0]
    assert row.chore.title == "Load the dishwasher" and row.chore.member.name == "Bravo"
    assert row.chore.label == "Mon, Wed"
    assert row.cells[1] is True and row.cells[2] is None  # Tue off the schedule: hidden
    hh.update_chore(db, dishes, "Load the dishwasher", None, hh.DAILY, set())
    assert hh.chore_week(db, SUNDAY)[0].cells[2] is True  # ...and back when it's picked again

    # Weekly checks are per week, so switching to or from weekly starts fresh.
    hh.update_chore(db, dishes, "Load the dishwasher", None, hh.WEEKLY, set())
    assert not hh.chore_week(db, SUNDAY)[0].week_done
    assert db.execute("SELECT COUNT(*) FROM chore_checks").fetchone()[0] == 0

    with pytest.raises(hh.ChoreError, match="at least one day"):
        hh.update_chore(db, trash, "Trash", None, hh.DAYS, set())
    with pytest.raises(hh.ChoreError, match="No such chore"):
        hh.update_chore(db, 999, "Ghost", None, hh.DAILY, set())


def test_reordering_chores(db):
    a, b, c = (hh.add_chore(db, t, None, hh.DAILY, set()) for t in "ABC")

    def order():
        return "".join(ch.title for ch in hh.load_chores(db))

    hh.move_chore(db, c, -1)
    assert order() == "ACB"
    hh.move_chore(db, a, -1)  # already first: stays
    assert order() == "ACB"
    hh.move_chore(db, a, 1)
    assert order() == "CAB"
    hh.move_chore(db, 999, 1)  # gone: nothing happens
    assert order() == "CAB" and [r.chore.title for r in hh.chore_week(db, SUNDAY)] == list("CAB")


def test_editing_a_todo(db):
    t = hh.add_todo(db, "Call school", None, None)
    hh.toggle_todo(db, t, NOW)
    hh.update_todo(db, t, "Call the school office", mid(db, "Alpha"), TODAY)
    todo = hh.get_todo(db, t)
    assert (todo.title, todo.member.name, todo.due_date, todo.done) == (
        "Call the school office", "Alpha", TODAY, True)  # still done
    hh.update_todo(db, t, "Call the school office", None, None)
    todo = hh.get_todo(db, t)
    assert todo.member is None and todo.due_date is None
    assert hh.get_todo(db, 999) is None


# ---------- meals ----------

def test_meals_and_ingredients_to_shopping(db):
    hh.save_meal(db, TODAY, "dinner", " Tacos ", "Tortillas\n\n beef \ncheese, shredded")
    hh.save_meal(db, TODAY, "lunch", "Leftovers", "")
    meal = hh.get_meal(db, TODAY, "dinner")
    assert meal.title == "Tacos" and meal.ingredients == ("Tortillas", "beef", "cheese, shredded")

    hh.add_shopping(db, "Beef")
    assert hh.send_to_shopping(db, [meal]) == 2  # beef is already there
    assert names(hh.shopping_list(db)[0]) == ["Beef", "Tortillas", "cheese shredded"]

    hh.save_meal(db, TODAY, "dinner", "", "")
    assert hh.get_meal(db, TODAY, "dinner") is None
    assert set(hh.meal_week(db, SUNDAY)) == {(TODAY, "lunch")}


# ---------- pages ----------

@pytest.fixture
def hclient(tmp_path):
    with time_machine.travel(NOW, tick=False), \
            TestClient(create_app(make_settings(tmp_path, seed_sample_data=False))) as c:
        yield c


def test_household_pages_render(hclient):
    assert hclient.get("/household", follow_redirects=False).headers["location"] == \
        "/household/lists"
    for path, text in [("/household/lists", "Nothing to buy"),
                       ("/household/chores", "No chores yet"),
                       ("/household/meals", "Breakfast")]:
        r = hclient.get(path)
        assert r.status_code == 200 and text in r.text
        assert 'href="/household" aria-current="page">Household' in r.text


def test_lists_actions_return_fragments(hclient):
    r = hclient.post("/household/shopping", data={"text": "apples, pears"})
    assert r.text.lstrip().startswith('<div id="shopping"') and "pears" in r.text
    item = re.search(r"/household/shopping/(\d+)/toggle", r.text).group(1)
    r = hclient.post(f"/household/shopping/{item}/toggle")
    assert "In the cart · 1" in r.text
    r = hclient.post("/household/shopping/clear")
    assert "In the cart" not in r.text and "apples" not in r.text

    r = hclient.post("/household/todos", data={"title": "  Call  school ", "member": "1",
                                                "due_date": "2026-12-15"})
    assert r.text.lstrip().startswith('<div id="todos"')
    assert "Call school" in r.text and "Overdue · Tue Dec 15" in r.text and "Alpha" in r.text
    assert hclient.post("/household/todos", data={"title": "x", "member": "99"}).status_code == 422
    assert hclient.post("/household/todos", data={"title": "  "}).status_code == 422


def test_chores_need_a_parent_to_manage(hclient):
    db = connect(hclient.app.state.settings.db_path)
    parent.set_pin(db, "1234")
    db.close()
    r = hclient.get("/household/chores/manage", follow_redirects=False)
    assert r.headers["location"].startswith("/parent/unlock?next=/household/chores/manage")
    r = hclient.post("/household/chores", data={"title": "Dishes", "schedule": "daily"},
                     follow_redirects=False)
    assert r.headers["location"].startswith("/parent/unlock")

    hclient.post("/parent/unlock", data={"pin": "1234"})
    r = hclient.post("/household/chores", data={"title": "Dishes", "schedule": "days",
                                                 "days": ["3", "5"], "member": "2"})
    assert "Dishes" in r.text and "Wed, Fri" in r.text
    r = hclient.post("/household/chores", data={"title": "Bad", "schedule": "days"})
    assert "Pick at least one day" in r.text

    # Anyone can check one off; the chart comes back for the same person.
    chart = hclient.get("/household/chores?member=2").text
    url = re.search(r'data-post="(/household/chores/\d+/check\?day=2026-12-16&amp;member=2)"',
                    chart).group(1).replace("&amp;", "&")
    r = hclient.post(url)
    assert r.text.lstrip().startswith('<div id="chores"') and 'aria-pressed="true"' in r.text
    future = url.replace("2026-12-16", "2026-12-18")
    assert hclient.post(future).status_code == 422


def test_edit_and_reorder_chores_from_manage(hclient):
    db = connect(hclient.app.state.settings.db_path)
    parent.set_pin(db, "1234")
    first = hh.add_chore(db, "Dishes", None, hh.DAILY, set())
    second = hh.add_chore(db, "Trash", None, hh.DAYS, {1})
    db.close()
    # Parent-only, like adding.
    for url in (f"/household/chores/{first}", f"/household/chores/{first}/move"):
        r = hclient.post(url, data={"title": "x", "schedule": "daily", "step": "1"},
                         follow_redirects=False)
        assert r.headers["location"].startswith("/parent/unlock")

    hclient.post("/parent/unlock", data={"pin": "1234"})
    r = hclient.get(f"/household/chores/manage?edit={first}")
    assert "Edit “Dishes”" in r.text and f'action="/household/chores/{first}"' in r.text
    assert 'value="Dishes"' in r.text and 'value="daily" checked' in r.text

    r = hclient.post(f"/household/chores/{first}",
                     data={"title": " Load  dishwasher ", "schedule": "days", "days": ["2", "4"],
                           "member": "2"})
    assert "Load dishwasher" in r.text and "Tue, Thu" in r.text and "Add a chore" in r.text
    # A bad edit stays on that chore's form with the message.
    r = hclient.post(f"/household/chores/{first}", data={"title": "Load", "schedule": "days"},
                     follow_redirects=False)
    assert r.headers["location"] == (f"/household/chores/manage?edit={first}"
                                     "&error=Pick%20at%20least%20one%20day")
    assert hclient.post(f"/household/chores/{first}",
                        data={"title": "x", "schedule": "daily", "member": "99"}
                        ).status_code == 422

    r = hclient.post(f"/household/chores/{second}/move", data={"step": "-1"})
    assert r.text.index("Trash") < r.text.index("Load dishwasher")
    chart = hclient.get("/household/chores").text
    assert chart.index("Trash") < chart.index("Load dishwasher")


def test_edit_a_todo_from_its_sheet(hclient):
    hclient.post("/household/todos", data={"title": "Call school", "due_date": "2026-12-18"})
    tid = re.search(r'/household/todos/(\d+)/edit', hclient.get("/household/lists").text).group(1)
    sheet = hclient.get(f"/household/todos/{tid}/edit").text
    assert sheet.lstrip().startswith('<div id="edit-todo-body"')
    assert 'value="Call school"' in sheet and 'value="2026-12-18"' in sheet
    assert f'action="/household/todos/{tid}"' in sheet

    r = hclient.post(f"/household/todos/{tid}", data={"title": "Call the office", "member": "1",
                                                      "due_date": ""})
    assert r.text.lstrip().startswith('<div id="todos"')
    assert "Call the office" in r.text and "Alpha" in r.text and "Fri Dec 18" not in r.text
    assert hclient.post(f"/household/todos/{tid}", data={"title": " "}).status_code == 422
    assert hclient.post("/household/todos/999", data={"title": "x"}).status_code == 404
    assert hclient.get("/household/todos/999/edit").status_code == 404


def test_meal_sheet_and_shop_week(hclient):
    r = hclient.get("/household/meals/edit?day=2026-12-16&slot=dinner")
    assert r.text.lstrip().startswith('<div id="meal-body"')
    assert "Dinner, Wednesday December 16" in r.text
    assert hclient.get("/household/meals/edit?day=2026-12-16&slot=snack").status_code == 422
    r = hclient.post("/household/meals", data={"day": "2026-12-16", "slot": "dinner",
                                               "title": "Soup", "ingredients": "Leeks\nPotatoes"})
    assert r.text.lstrip().startswith('<div id="meals"')
    assert "Soup" in r.text and "2 ingredients" in r.text
    hclient.post("/household/meals", data={"day": "2026-12-14", "slot": "dinner",
                                           "title": "Pasta", "ingredients": "Penne"})
    # This week: only from today on, so Monday's penne isn't added.
    r = hclient.post("/household/meals/shop-week?start=2026-12-13")
    assert "Added 2 items to the shopping list" in r.text
    r = hclient.post("/household/meals/shop?day=2026-12-16&slot=dinner")
    assert "Everything is already on the shopping list" in r.text
    shopping = hclient.get("/household/lists").text
    assert "Leeks" in shopping and "Penne" not in shopping


# ---------- recipes ----------

def test_recipes_are_unique_by_name_and_sorted(db):
    hh.save_recipe(db, " Tacos ", "Tortillas\n\n Beef ")
    hh.save_recipe(db, "chili", "Beans")
    chili, tacos = hh.load_recipes(db)
    assert chili.name == "chili" and tacos.ingredients == ("Tortillas", "Beef")
    with pytest.raises(hh.RecipeError, match="already a recipe"):
        hh.save_recipe(db, "TACOS", "")
    with pytest.raises(hh.RecipeError, match="already a recipe"):
        hh.save_recipe(db, "tacos", "", chili.id)
    with pytest.raises(hh.RecipeError, match="a name"):
        hh.save_recipe(db, "  ", "Beans")
    hh.save_recipe(db, "Chili", "Beans\nOnion", chili.id)  # its own name, new case
    assert hh.get_recipe(db, chili.id).ingredients == ("Beans", "Onion")


def test_saving_a_meal_as_a_recipe_updates_the_same_name(db):
    hh.save_meal_as_recipe(db, "Tacos", "Tortillas")
    hh.save_meal_as_recipe(db, "tacos", "Tortillas\nBeef")
    hh.save_meal_as_recipe(db, "Tacos", "")  # nothing typed: the saved ingredients stay
    hh.save_meal_as_recipe(db, " ", "Beef")
    [tacos] = hh.load_recipes(db)
    assert tacos.name == "Tacos" and tacos.ingredients == ("Tortillas", "Beef")


def test_plan_a_meal_from_a_recipe(hclient):
    meal = {"day": "2026-12-16", "slot": "dinner"}
    edit = "/household/meals/edit?day=2026-12-17&slot=dinner"
    assert "Use a recipe" not in hclient.get(edit).text  # none yet
    hclient.post("/household/meals", data={**meal, "title": "Soup", "ingredients": "Leeks"})
    assert "No recipes yet" in hclient.get("/household/meals/recipes").text
    hclient.post("/household/meals", data={**meal, "title": "Soup", "ingredients": "Leeks",
                                           "as_recipe": "1"})
    rid = re.search(r"\?edit=(\d+)", hclient.get("/household/meals/recipes").text).group(1)

    # Picking fills in the sheet; nothing is planned until it's saved, so there's no
    # button yet to send that meal's ingredients to the shopping list.
    sheet = hclient.get(f"{edit}&recipe={rid}").text
    assert 'value="Soup"' in sheet and ">Leeks</textarea>" in sheet
    assert f'<option value="{rid}" selected>' in sheet and "/meals/shop?" not in sheet
    assert 'value="Soup"' not in hclient.get(edit).text
    assert hclient.get(f"{edit}&recipe=999").status_code == 404

    # Changing or deleting the recipe leaves the planned meal alone.
    hclient.post(f"/household/meals/recipes/{rid}", data={"name": "Stew", "ingredients": "Beef"})
    hclient.post(f"/household/meals/recipes/{rid}/delete")
    sheet = hclient.get("/household/meals/edit?day=2026-12-16&slot=dinner").text
    assert 'value="Soup"' in sheet and ">Leeks</textarea>" in sheet


def test_recipes_page(hclient):
    url = "/household/meals/recipes"
    r = hclient.post(url, data={"name": "Shepherd's pie", "ingredients": "Lamb\nPotatoes"})
    assert "Lamb, Potatoes" in r.text
    assert 'data-confirm="Delete “Shepherd&#39;s pie”?' in r.text
    rid = re.search(r"\?edit=(\d+)", r.text).group(1)
    assert "Lamb\nPotatoes</textarea>" in hclient.get(f"{url}?edit={rid}").text

    # A name that's taken: the message, and what was typed is kept.
    r = hclient.post(url, data={"name": "shepherd's PIE", "ingredients": "Beef"})
    assert r.status_code == 422 and "already a recipe" in r.text and "Beef</textarea>" in r.text
    assert hclient.post(f"{url}/999", data={"name": "x"}).status_code == 404
    assert "No recipes yet" in hclient.post(f"{url}/{rid}/delete").text
