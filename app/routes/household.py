"""Household pages: Lists (shopping and to-dos), Chores and Meals. Actions return the
re-rendered fragment, which app.js swaps into the page; managing chores is parent-only."""

from __future__ import annotations

import sqlite3
from datetime import UTC, date, datetime, timedelta
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.config import Settings
from app.deps import get_db, get_settings, require_parent, templates
from app.routes.common import page_context
from app.routes.views import week_label
from app.services import household as hh
from app.services.calendar import load_members
from app.services.timeutil import local_today, week_start

router = APIRouter(prefix="/household")


def _member_or_none(db: sqlite3.Connection, raw: str | int | None) -> int | None:
    if raw in (None, ""):
        return None
    ids = {m.id for m in load_members(db)}
    if not str(raw).isdigit() or int(raw) not in ids:
        raise HTTPException(422, "unknown person")
    return int(raw)


def week_nav(first: date, today: date) -> dict:
    return {
        "first": first,
        "range_label": week_label(first, first + timedelta(days=6)),
        "prev_start": (first - timedelta(days=7)).isoformat(),
        "next_start": (first + timedelta(days=7)).isoformat(),
        "is_current_week": first == week_start(today),
    }


@router.get("")
def index() -> RedirectResponse:
    return RedirectResponse("/household/lists")


# ---------- shopping and to-dos ----------

def lists_context(db: sqlite3.Connection, settings: Settings) -> dict:
    now = datetime.now(UTC)
    to_buy, bought = hh.shopping_list(db)
    todos, done = hh.todo_list(db, now)
    return {"to_buy": to_buy, "bought": bought, "todos": todos, "done": done,
            "today": local_today(settings.tz, now), "members": load_members(db)}


def _fragment(request: Request, db: sqlite3.Connection, settings: Settings,
              name: str) -> HTMLResponse:
    return templates.TemplateResponse(request, f"partials/{name}.html",
                                      lists_context(db, settings))


@router.get("/lists", response_class=HTMLResponse)
def lists_page(
    request: Request,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    return templates.TemplateResponse(request, "household_lists.html", {
        **page_context(request, db, settings, "household"),
        **lists_context(db, settings), "section": "lists",
    })


@router.post("/shopping", response_class=HTMLResponse)
def add_shopping(
    request: Request,
    text: Annotated[str, Form(max_length=500)] = "",
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    hh.add_shopping(db, text)
    return _fragment(request, db, settings, "shopping")


@router.post("/shopping/clear", response_class=HTMLResponse)
def clear_shopping(
    request: Request,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    hh.clear_checked(db)
    return _fragment(request, db, settings, "shopping")


@router.post("/shopping/{item_id}/toggle", response_class=HTMLResponse)
def toggle_shopping(
    item_id: int,
    request: Request,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    hh.toggle_shopping(db, item_id, datetime.now(UTC))
    return _fragment(request, db, settings, "shopping")


def _todo_fields(db: sqlite3.Connection, title: str, member: str, due_date: str
                 ) -> tuple[str, int | None, date | None]:
    title = hh.clean(title)
    if not title:
        raise HTTPException(422, "title is required")
    try:
        due = date.fromisoformat(due_date) if due_date else None
    except ValueError:
        raise HTTPException(422, "bad date") from None
    return title, _member_or_none(db, member), due


@router.post("/todos", response_class=HTMLResponse)
def add_todo(
    request: Request,
    title: Annotated[str, Form(max_length=200)],
    member: Annotated[str, Form()] = "",
    due_date: Annotated[str, Form()] = "",
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    hh.add_todo(db, *_todo_fields(db, title, member, due_date))
    return _fragment(request, db, settings, "todos")


@router.get("/todos/{todo_id}/edit", response_class=HTMLResponse)
def edit_todo(
    todo_id: int,
    request: Request,
    db: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    """The edit sheet's body (#edit-todo-body)."""
    todo = hh.get_todo(db, todo_id)
    if todo is None:
        raise HTTPException(404)
    return templates.TemplateResponse(request, "partials/todo_edit.html", {
        "todo": todo, "members": load_members(db),
    })


@router.post("/todos/{todo_id}", response_class=HTMLResponse)
def update_todo(
    todo_id: int,
    request: Request,
    title: Annotated[str, Form(max_length=200)],
    member: Annotated[str, Form()] = "",
    due_date: Annotated[str, Form()] = "",
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    if hh.get_todo(db, todo_id) is None:
        raise HTTPException(404)
    hh.update_todo(db, todo_id, *_todo_fields(db, title, member, due_date))
    return _fragment(request, db, settings, "todos")


@router.post("/todos/{todo_id}/toggle", response_class=HTMLResponse)
def toggle_todo(
    todo_id: int,
    request: Request,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    hh.toggle_todo(db, todo_id, datetime.now(UTC))
    return _fragment(request, db, settings, "todos")


@router.post("/todos/{todo_id}/delete", response_class=HTMLResponse)
def delete_todo(
    todo_id: int,
    request: Request,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    hh.delete_todo(db, todo_id)
    return _fragment(request, db, settings, "todos")


# ---------- chores ----------

def chores_context(db: sqlite3.Connection, settings: Settings, member: int | None,
                   start: date | None) -> dict:
    today = local_today(settings.tz)
    first = week_start(start or today)
    member = _member_or_none(db, member)
    return {
        "rows": hh.chore_week(db, first, member),
        "days": [first + timedelta(days=i) for i in range(7)],
        "members": load_members(db), "member": member,
        "today": today, "any_chores": bool(hh.load_chores(db)),
        **week_nav(first, today),
    }


@router.get("/chores", response_class=HTMLResponse)
def chores_page(
    request: Request,
    member: int | None = None,
    start: date | None = None,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    return templates.TemplateResponse(request, "household_chores.html", {
        **page_context(request, db, settings, "household"),
        **chores_context(db, settings, member, start), "section": "chores",
    })


@router.post("/chores/{chore_id}/check", response_class=HTMLResponse)
def check_chore(
    chore_id: int,
    request: Request,
    day: Annotated[date, Query()],
    member: int | None = None,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    try:
        hh.toggle_chore(db, chore_id, day, today=local_today(settings.tz),
                        now=datetime.now(UTC))
    except hh.ChoreError as e:
        raise HTTPException(422, str(e)) from None
    return templates.TemplateResponse(request, "partials/chores.html",
                                      chores_context(db, settings, member, day))


@router.get("/chores/manage", response_class=HTMLResponse,
            dependencies=[Depends(require_parent)])
def manage_chores(
    request: Request,
    edit: int | None = None,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    """The chore list (edit, reorder, delete) and the form, which adds a chore or, with
    ?edit=<id>, changes that one."""
    chores = hh.load_chores(db)
    return templates.TemplateResponse(request, "household_chores_manage.html", {
        **page_context(request, db, settings, "household"),
        "chores": chores, "members": load_members(db),
        "editing": next((c for c in chores if c.id == edit), None),
        "day_names": hh.DAY_NAMES, "section": "chores",
        "error": request.query_params.get("error"),
    })


def _manage(error: str = "", edit: int | None = None) -> RedirectResponse:
    query = "&".join(q for q in (f"edit={edit}" if edit and error else "",
                                 f"error={quote(error)}" if error else "") if q)
    return RedirectResponse("/household/chores/manage" + (f"?{query}" if query else ""),
                            status_code=303)


async def _chore_form(request: Request, db: sqlite3.Connection
                      ) -> tuple[str, int | None, str, set[int]]:
    form = await request.form()
    title = hh.clean(str(form.get("title", "")))[:100]
    if not title:
        raise hh.ChoreError("Give the chore a name")
    days = {int(d) for d in form.getlist("days") if str(d) in "0123456" and len(str(d)) == 1}
    return (title, _member_or_none(db, str(form.get("member", ""))),
            str(form.get("schedule", "")), days)


@router.post("/chores", dependencies=[Depends(require_parent)])
async def add_chore(
    request: Request,
    db: sqlite3.Connection = Depends(get_db),
) -> RedirectResponse:
    try:
        hh.add_chore(db, *await _chore_form(request, db))
    except hh.ChoreError as e:
        return _manage(str(e))
    return _manage()


@router.post("/chores/{chore_id}", dependencies=[Depends(require_parent)])
async def update_chore(
    chore_id: int,
    request: Request,
    db: sqlite3.Connection = Depends(get_db),
) -> RedirectResponse:
    try:
        hh.update_chore(db, chore_id, *await _chore_form(request, db))
    except hh.ChoreError as e:
        return _manage(str(e), chore_id)
    return _manage()


@router.post("/chores/{chore_id}/move", dependencies=[Depends(require_parent)])
def move_chore(
    chore_id: int,
    step: Annotated[int, Form()],
    db: sqlite3.Connection = Depends(get_db),
) -> RedirectResponse:
    hh.move_chore(db, chore_id, -1 if step < 0 else 1)
    return _manage()


@router.post("/chores/{chore_id}/delete", dependencies=[Depends(require_parent)])
def delete_chore(chore_id: int, db: sqlite3.Connection = Depends(get_db)) -> RedirectResponse:
    hh.delete_chore(db, chore_id)
    return _manage()


# ---------- meals ----------

def meals_context(db: sqlite3.Connection, settings: Settings, start: date | None,
                  notice: str = "") -> dict:
    today = local_today(settings.tz)
    first = week_start(start or today)
    return {
        "meals": hh.meal_week(db, first), "slots": hh.SLOTS,
        "days": [first + timedelta(days=i) for i in range(7)],
        "today": today, "notice": notice, **week_nav(first, today),
    }


@router.get("/meals", response_class=HTMLResponse)
def meals_page(
    request: Request,
    start: date | None = None,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    return templates.TemplateResponse(request, "household_meals.html", {
        **page_context(request, db, settings, "household"),
        **meals_context(db, settings, start), "section": "meals",
    })


def _slot(slot: str) -> str:
    if slot not in hh.SLOTS:
        raise HTTPException(422, "unknown meal")
    return slot


def meal_form(request: Request, db: sqlite3.Connection, day: date, slot: str,
              notice: str = "", recipe: hh.Recipe | None = None) -> HTMLResponse:
    """The meal sheet's body; with `recipe`, filled in from it but not saved yet."""
    meal = hh.get_meal(db, day, slot)
    if recipe:
        meal = hh.Meal(day, slot, recipe.name, recipe.ingredients)
    return templates.TemplateResponse(request, "partials/meal_form.html", {
        "day": day, "slot": slot, "meal": meal, "notice": notice,
        "recipes": hh.load_recipes(db), "picked": recipe,
    })


@router.get("/meals/edit", response_class=HTMLResponse)
def edit_meal(
    request: Request,
    day: date,
    slot: str,
    recipe: int | None = None,
    db: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    picked = hh.get_recipe(db, recipe) if recipe is not None else None
    if recipe is not None and picked is None:
        raise HTTPException(404)
    return meal_form(request, db, day, _slot(slot), recipe=picked)


@router.post("/meals", response_class=HTMLResponse)
def save_meal(
    request: Request,
    day: Annotated[date, Form()],
    slot: Annotated[str, Form()],
    title: Annotated[str, Form(max_length=200)] = "",
    ingredients: Annotated[str, Form(max_length=4000)] = "",
    as_recipe: Annotated[bool, Form()] = False,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    hh.save_meal(db, day, _slot(slot), title, ingredients)
    if as_recipe:
        hh.save_meal_as_recipe(db, title, ingredients)
    return templates.TemplateResponse(request, "partials/meals.html",
                                      meals_context(db, settings, day))


def _added(n: int) -> str:
    if n == 0:
        return "Everything is already on the shopping list"
    return f"Added {n} item{'' if n == 1 else 's'} to the shopping list"


@router.post("/meals/shop", response_class=HTMLResponse)
def shop_meal(
    request: Request,
    day: date,
    slot: str,
    db: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    """One meal's ingredients to the shopping list, from its sheet."""
    meal = hh.get_meal(db, day, _slot(slot))
    n = hh.send_to_shopping(db, [meal] if meal else [])
    return meal_form(request, db, day, slot, _added(n))


@router.post("/meals/shop-week", response_class=HTMLResponse)
def shop_week(
    request: Request,
    start: date,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    """Every ingredient for the week; for the current week, only from today on."""
    today = local_today(settings.tz)
    first = week_start(start)
    meals = [m for m in hh.meal_week(db, first).values()
             if first != week_start(today) or m.day >= today]
    n = hh.send_to_shopping(db, meals)
    return templates.TemplateResponse(request, "partials/meals.html",
                                      meals_context(db, settings, first, _added(n)))



# ---------- recipes ----------

@router.get("/meals/recipes", response_class=HTMLResponse)
def recipes_page(
    request: Request,
    edit: int | None = None,
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    return _recipes(request, db, settings, edit)


def _recipes(request: Request, db: sqlite3.Connection, settings: Settings,
             edit: int | None = None, error: str = "", name: str | None = None,
             ingredients: str | None = None) -> HTMLResponse:
    """The recipe list and the form, which adds a recipe or changes the one being edited.
    After an error the form keeps what was typed."""
    editing = hh.get_recipe(db, edit) if edit is not None else None
    if name is None:
        name = editing.name if editing else ""
        ingredients = "\n".join(editing.ingredients) if editing else ""
    return templates.TemplateResponse(request, "household_recipes.html", {
        **page_context(request, db, settings, "household"),
        "recipes": hh.load_recipes(db), "editing": editing, "section": "meals",
        "error": error, "name": name, "ingredients": ingredients,
    }, status_code=422 if error else 200)


@router.post("/meals/recipes", response_class=HTMLResponse)
@router.post("/meals/recipes/{recipe_id}", response_class=HTMLResponse)
def save_recipe(
    request: Request,
    recipe_id: int | None = None,
    name: Annotated[str, Form(max_length=200)] = "",
    ingredients: Annotated[str, Form(max_length=4000)] = "",
    db: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    if recipe_id is not None and hh.get_recipe(db, recipe_id) is None:
        raise HTTPException(404)
    try:
        hh.save_recipe(db, name, ingredients, recipe_id)
    except hh.RecipeError as e:
        return _recipes(request, db, settings, recipe_id, str(e), name, ingredients)
    return RedirectResponse("/household/meals/recipes", status_code=303)


@router.post("/meals/recipes/{recipe_id}/delete")
def delete_recipe(recipe_id: int, db: sqlite3.Connection = Depends(get_db)) -> RedirectResponse:
    hh.delete_recipe(db, recipe_id)
    return RedirectResponse("/household/meals/recipes", status_code=303)
