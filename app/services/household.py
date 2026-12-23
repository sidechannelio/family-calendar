"""Household lists: shopping, to-dos, recurring chores (checked off per day) and meals."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from app.models import Member
from app.services.timeutil import to_utc_str, week_start


def clean(text: str) -> str:
    return " ".join(text.split())


def _members(conn: sqlite3.Connection) -> dict[int, Member]:
    rows = conn.execute("SELECT id, name, color FROM members")
    return {r["id"]: Member(r["id"], r["name"], r["color"]) for r in rows}


# ---------- shopping ----------

@dataclass(frozen=True)
class ShoppingItem:
    id: int
    name: str
    checked: bool


def shopping_list(conn: sqlite3.Connection) -> tuple[list[ShoppingItem], list[ShoppingItem]]:
    """(to buy, in the order added; checked, most recently checked first)."""
    rows = conn.execute(
        "SELECT * FROM shopping_items ORDER BY checked_at IS NOT NULL, checked_at DESC, id"
    ).fetchall()
    items = [ShoppingItem(r["id"], r["name"], r["checked_at"] is not None) for r in rows]
    return [i for i in items if not i.checked], [i for i in items if i.checked]


def add_shopping(conn: sqlite3.Connection, text: str) -> int:
    """Add items ("milk, eggs" adds two). One already on the list isn't added again; a
    checked one goes back on the list. Returns how many are newly on the list."""
    added = 0
    with conn:
        for name in (clean(part) for part in text.split(",")):
            if not name:
                continue
            row = conn.execute("SELECT id, checked_at FROM shopping_items"
                               " WHERE name = ? COLLATE NOCASE", (name,)).fetchone()
            if row is None:
                conn.execute("INSERT INTO shopping_items (name) VALUES (?)", (name[:100],))
            elif row["checked_at"] is not None:
                conn.execute("UPDATE shopping_items SET checked_at = NULL WHERE id = ?",
                             (row["id"],))
            else:
                continue
            added += 1
    return added


def toggle_shopping(conn: sqlite3.Connection, item_id: int, now: datetime) -> None:
    with conn:
        conn.execute(
            "UPDATE shopping_items SET checked_at = CASE WHEN checked_at IS NULL THEN ?"
            " ELSE NULL END WHERE id = ?", (to_utc_str(now), item_id))


def clear_checked(conn: sqlite3.Connection) -> None:
    with conn:
        conn.execute("DELETE FROM shopping_items WHERE checked_at IS NOT NULL")


# ---------- to-dos ----------

@dataclass(frozen=True)
class Todo:
    id: int
    title: str
    member: Member | None
    due_date: date | None
    done: bool


def todo_list(conn: sqlite3.Connection, now: datetime, done_days: int = 7
              ) -> tuple[list[Todo], list[Todo]]:
    """(open, by due date with undated last; done in the last few days, newest first)."""
    members = _members(conn)
    since = to_utc_str(now - timedelta(days=done_days))
    rows = conn.execute(
        "SELECT * FROM todos WHERE done_at IS NULL OR done_at >= ?"
        " ORDER BY done_at IS NOT NULL, done_at DESC, due_date IS NULL, due_date, id",
        (since,),
    ).fetchall()
    todos = [Todo(r["id"], r["title"], members.get(r["member_id"]),
                  date.fromisoformat(r["due_date"]) if r["due_date"] else None,
                  r["done_at"] is not None) for r in rows]
    return [t for t in todos if not t.done], [t for t in todos if t.done]


def add_todo(conn: sqlite3.Connection, title: str, member_id: int | None,
             due: date | None) -> int:
    with conn:
        return conn.execute(
            "INSERT INTO todos (title, member_id, due_date) VALUES (?, ?, ?)",
            (title, member_id, due.isoformat() if due else None),
        ).lastrowid


def get_todo(conn: sqlite3.Connection, todo_id: int) -> Todo | None:
    r = conn.execute("SELECT * FROM todos WHERE id = ?", (todo_id,)).fetchone()
    if r is None:
        return None
    return Todo(r["id"], r["title"], _members(conn).get(r["member_id"]),
                date.fromisoformat(r["due_date"]) if r["due_date"] else None,
                r["done_at"] is not None)


def update_todo(conn: sqlite3.Connection, todo_id: int, title: str, member_id: int | None,
                due: date | None) -> None:
    """Change the text, person and date; done or not stays as it was."""
    with conn:
        conn.execute("UPDATE todos SET title = ?, member_id = ?, due_date = ? WHERE id = ?",
                     (title, member_id, due.isoformat() if due else None, todo_id))


def toggle_todo(conn: sqlite3.Connection, todo_id: int, now: datetime) -> None:
    with conn:
        conn.execute("UPDATE todos SET done_at = CASE WHEN done_at IS NULL THEN ? ELSE NULL END"
                     " WHERE id = ?", (to_utc_str(now), todo_id))


def delete_todo(conn: sqlite3.Connection, todo_id: int) -> None:
    with conn:
        conn.execute("DELETE FROM todos WHERE id = ?", (todo_id,))


# ---------- chores ----------

DAILY, DAYS, WEEKLY = "daily", "days", "weekly"
DAY_NAMES = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")


def dow(d: date) -> int:
    """Day of the week with Sunday = 0, matching the Sunday-first week."""
    return (d.weekday() + 1) % 7


@dataclass(frozen=True)
class Chore:
    id: int
    title: str
    member: Member | None
    schedule: str
    days: frozenset[int] = frozenset()

    def on(self, d: date) -> bool:
        return self.schedule == DAILY or (self.schedule == DAYS and dow(d) in self.days)

    @property
    def label(self) -> str:
        if self.schedule == DAILY:
            return "Every day"
        if self.schedule == WEEKLY:
            return "Once a week"
        if self.days == {1, 2, 3, 4, 5}:
            return "Weekdays"
        if self.days == {0, 6}:
            return "Weekends"
        return ", ".join(DAY_NAMES[i] for i in sorted(self.days))


@dataclass
class ChoreRow:
    chore: Chore
    # Daily and chosen-days chores: one entry per day of the week, None when not that day.
    # Weekly chores: empty, see week_done.
    cells: list[bool | None] = field(default_factory=list)
    week_done: bool = False


def load_chores(conn: sqlite3.Connection, member_id: int | None = None) -> list[Chore]:
    members = _members(conn)
    sql = "SELECT * FROM chores"
    args: tuple = ()
    if member_id is not None:
        sql += " WHERE member_id = ?"
        args = (member_id,)
    rows = conn.execute(sql + " ORDER BY sort_order, id", args).fetchall()
    return [Chore(r["id"], r["title"], members.get(r["member_id"]), r["schedule"],
                  frozenset(int(c) for c in r["days"])) for r in rows]


def chore_week(conn: sqlite3.Connection, first: date, member_id: int | None = None
               ) -> list[ChoreRow]:
    """Chores (optionally one person's) with what's checked for the week from `first`."""
    last = first + timedelta(days=6)
    checked = {(r["chore_id"], r["day"]) for r in conn.execute(
        "SELECT chore_id, day FROM chore_checks WHERE day BETWEEN ? AND ?",
        (first.isoformat(), last.isoformat()))}
    rows = []
    for chore in load_chores(conn, member_id):
        row = ChoreRow(chore)
        if chore.schedule == WEEKLY:
            row.week_done = (chore.id, first.isoformat()) in checked
        else:
            for i in range(7):
                d = first + timedelta(days=i)
                row.cells.append((chore.id, d.isoformat()) in checked if chore.on(d) else None)
        rows.append(row)
    return rows


class ChoreError(ValueError):
    pass


def toggle_chore(conn: sqlite3.Connection, chore_id: int, day: date, *, today: date,
                 now: datetime) -> None:
    """Check or un-check a chore for a day (weekly chores: for that day's week). Days
    that haven't come yet can't be checked."""
    chore = next((c for c in load_chores(conn) if c.id == chore_id), None)
    if chore is None:
        raise ChoreError("No such chore")
    if day > today:
        raise ChoreError("That day hasn't come yet")
    if chore.schedule == WEEKLY:
        day = week_start(day)
    elif not chore.on(day):
        raise ChoreError("Not a day for this chore")
    with conn:
        cur = conn.execute("DELETE FROM chore_checks WHERE chore_id = ? AND day = ?",
                           (chore_id, day.isoformat()))
        if cur.rowcount == 0:
            conn.execute("INSERT INTO chore_checks (chore_id, day, checked_at) VALUES (?, ?, ?)",
                         (chore_id, day.isoformat(), to_utc_str(now)))


def _schedule(schedule: str, days: set[int]) -> tuple[str, str]:
    """Check a schedule; returns (schedule, days as stored). All seven days is daily."""
    if schedule not in (DAILY, DAYS, WEEKLY):
        raise ChoreError("Pick how often")
    if schedule == DAYS:
        if not days:
            raise ChoreError("Pick at least one day")
        if len(days) == 7:
            schedule, days = DAILY, set()
    else:
        days = set()
    return schedule, "".join(str(d) for d in sorted(days))


def add_chore(conn: sqlite3.Connection, title: str, member_id: int | None, schedule: str,
              days: set[int]) -> int:
    schedule, stored = _schedule(schedule, days)
    with conn:
        order = conn.execute("SELECT COALESCE(MAX(sort_order), -1) + 1 FROM chores").fetchone()[0]
        return conn.execute(
            "INSERT INTO chores (title, member_id, schedule, days, sort_order)"
            " VALUES (?, ?, ?, ?, ?)",
            (title, member_id, schedule, stored, order),
        ).lastrowid


def update_chore(conn: sqlite3.Connection, chore_id: int, title: str, member_id: int | None,
                 schedule: str, days: set[int]) -> None:
    """Change a chore in place. Its check marks stay: a day dropped from the schedule just
    isn't shown, and comes back checked if the day is picked again. Switching to or from
    once a week clears them, since weekly checks are kept per week, not per day."""
    schedule, stored = _schedule(schedule, days)
    row = conn.execute("SELECT schedule FROM chores WHERE id = ?", (chore_id,)).fetchone()
    if row is None:
        raise ChoreError("No such chore")
    with conn:
        conn.execute(
            "UPDATE chores SET title = ?, member_id = ?, schedule = ?, days = ? WHERE id = ?",
            (title, member_id, schedule, stored, chore_id))
        if (row["schedule"] == WEEKLY) != (schedule == WEEKLY):
            conn.execute("DELETE FROM chore_checks WHERE chore_id = ?", (chore_id,))


def move_chore(conn: sqlite3.Connection, chore_id: int, step: int) -> None:
    """Move a chore up (-1) or down (+1) in the chart, renumbering them all."""
    ids = [c.id for c in load_chores(conn)]
    if chore_id not in ids:
        return
    i = ids.index(chore_id)
    j = max(0, min(len(ids) - 1, i + step))
    ids.insert(j, ids.pop(i))
    with conn:
        for order, cid in enumerate(ids):
            conn.execute("UPDATE chores SET sort_order = ? WHERE id = ?", (order, cid))


def delete_chore(conn: sqlite3.Connection, chore_id: int) -> None:
    with conn:
        conn.execute("DELETE FROM chores WHERE id = ?", (chore_id,))


# ---------- meals ----------

SLOTS = ("breakfast", "lunch", "dinner")


@dataclass(frozen=True)
class Meal:
    day: date
    slot: str
    title: str
    ingredients: tuple[str, ...] = ()


def _ingredients(text: str) -> tuple[str, ...]:
    return tuple(i for i in (clean(line) for line in text.splitlines()) if i)


def meal_week(conn: sqlite3.Connection, first: date, days: int = 7
              ) -> dict[tuple[date, str], Meal]:
    rows = conn.execute("SELECT * FROM meals WHERE day BETWEEN ? AND ?",
                        (first.isoformat(), (first + timedelta(days=days - 1)).isoformat()))
    meals = {}
    for r in rows:
        meal = Meal(date.fromisoformat(r["day"]), r["slot"], r["title"],
                    _ingredients(r["ingredients"]))
        meals[(meal.day, meal.slot)] = meal
    return meals


def get_meal(conn: sqlite3.Connection, day: date, slot: str) -> Meal | None:
    return meal_week(conn, day, 1).get((day, slot))


def save_meal(conn: sqlite3.Connection, day: date, slot: str, title: str,
              ingredients: str) -> None:
    """Set a meal; a blank title clears it."""
    if slot not in SLOTS:
        raise ValueError("unknown meal")
    title = clean(title)
    with conn:
        if not title:
            conn.execute("DELETE FROM meals WHERE day = ? AND slot = ?", (day.isoformat(), slot))
            return
        conn.execute(
            "INSERT INTO meals (day, slot, title, ingredients) VALUES (?, ?, ?, ?)"
            " ON CONFLICT (day, slot) DO UPDATE SET title = excluded.title,"
            " ingredients = excluded.ingredients",
            (day.isoformat(), slot, title, "\n".join(_ingredients(ingredients))),
        )


def send_to_shopping(conn: sqlite3.Connection, meals) -> int:
    """Put the meals' ingredients on the shopping list. Returns how many were added."""
    names = [i.replace(",", " ") for meal in meals for i in meal.ingredients]
    return add_shopping(conn, ",".join(names)) if names else 0



# ---------- recipes ----------

@dataclass(frozen=True)
class Recipe:
    id: int
    name: str
    ingredients: tuple[str, ...] = ()


class RecipeError(ValueError):
    pass


def load_recipes(conn: sqlite3.Connection) -> list[Recipe]:
    rows = conn.execute("SELECT * FROM recipes ORDER BY name").fetchall()
    return [Recipe(r["id"], r["name"], _ingredients(r["ingredients"])) for r in rows]


def get_recipe(conn: sqlite3.Connection, recipe_id: int) -> Recipe | None:
    return next((r for r in load_recipes(conn) if r.id == recipe_id), None)


def save_recipe(conn: sqlite3.Connection, name: str, ingredients: str,
                recipe_id: int | None = None) -> None:
    """Add a recipe, or change the one with `recipe_id`. Names are unique, in any case."""
    name = clean(name)
    if not name:
        raise RecipeError("Give the recipe a name")
    stored = "\n".join(_ingredients(ingredients))
    try:
        with conn:
            if recipe_id is None:
                conn.execute("INSERT INTO recipes (name, ingredients) VALUES (?, ?)",
                             (name, stored))
            else:
                conn.execute("UPDATE recipes SET name = ?, ingredients = ? WHERE id = ?",
                             (name, stored, recipe_id))
    except sqlite3.IntegrityError:
        raise RecipeError(f"There's already a recipe called “{name}”") from None


def save_meal_as_recipe(conn: sqlite3.Connection, name: str, ingredients: str) -> None:
    """Keep a meal as a recipe, updating the one with the same name if there is one. A meal
    without ingredients never empties a saved recipe."""
    name, stored = clean(name), "\n".join(_ingredients(ingredients))
    if not name:
        return
    with conn:
        conn.execute(
            "INSERT INTO recipes (name, ingredients) VALUES (?, ?)"
            " ON CONFLICT (name) DO UPDATE SET name = excluded.name, ingredients ="
            " CASE excluded.ingredients WHEN '' THEN ingredients ELSE excluded.ingredients END",
            (name, stored))


def delete_recipe(conn: sqlite3.Connection, recipe_id: int) -> None:
    with conn:
        conn.execute("DELETE FROM recipes WHERE id = ?", (recipe_id,))
