"""The Food Catalog: for every logged food whether it has nutrients and from where, and every recipe's ingredients.
No S3.

It is worked out from the app's three food files, which are always used together, because a food's state depends on
all of them. Nothing is looked up at USDA or translated here. A broken file keeps the last valid catalog as a whole.
This package only reads the files; they change on the user's devices and in the daily review.

Reasons and errors name the file and at most the number of a recipe, never a food, a recipe or a value: they end up in
logs and in the index.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace

import yaml

from omni_pilot.custom_foods import CustomFoods, CustomFoodsError, parse_custom_foods
from omni_pilot.food_db_merge import INGREDIENTS, MATCHES, TRANSLATIONS, UnmergeableDatabase, read_entries
from omni_pilot_cloud import FOOD_DB_KEY, FOOD_FILES, MAPPINGS_KEY, RECIPES_KEY
from omni_pilot_cloud.errors import FieldError
from omni_pilot_cloud.health_index import insert

_MACROS = ("protein_g", "fat_g", "carbs_g", "fiber_g")
_NOT_VALID = "not valid"


@dataclass(frozen=True)
class FoodFiles:
    states: dict[str, tuple[str, str | None]]
    """Key -> ok, missing or invalid, and the reason when invalid. Always has all three files."""
    recipes: CustomFoods
    texts: dict[str, str]  # food -> its lookup text
    matches: dict[str, dict]  # food -> its entry in the database: a match, or that USDA has none
    ingredients: dict[int, dict]  # USDA ID -> its entry in the database

    @property
    def error(self) -> str | None:
        """Why the files can't be used. The first reason, when several are broken."""
        return next((reason for key in FOOD_FILES if (reason := self.states[key][1]) is not None), None)

    def refused(self, reason: str) -> FoodFiles:
        """The same files, all of them broken for this reason: for an error that can't tell which one it is."""
        return replace(self, states={key: (state, None) if state == "missing" else ("invalid", reason)
                                     for key, (state, _) in self.states.items()})


def read_food_files(bodies: Mapping[str, bytes | None]) -> FoodFiles:
    """Read the three files. A missing one counts as empty, and a broken one is no error but a state."""
    states: dict[str, tuple[str, str | None]] = {}

    def read[Content](key: str, reader: Callable[[bytes], Content]) -> Content:
        body = bodies.get(key)
        states[key] = ("missing" if body is None else "ok", None)
        try:
            return reader(b"{}" if body is None else body)  # {} is an empty file of each kind
        except FieldError as error:
            states[key] = ("invalid", f"{key}: {error}")
        return reader(b"{}")

    recipes = read(RECIPES_KEY, _recipes)
    mapped = read(MAPPINGS_KEY, _mapped_texts)
    entries = read(FOOD_DB_KEY, _entries)
    # What is no text there is none for the app either, and `str` can fail on it, which only `read` may.
    stored = _texts({name: text for name, entry in entries[TRANSLATIONS].items()
                     if isinstance(text := entry.get("english"), str)})
    return FoodFiles(states, recipes, {**mapped, **stored}, entries[MATCHES], entries[INGREDIENTS])


def update_catalog(connection: sqlite3.Connection, files: FoodFiles, etags: Mapping[str, str]) -> bool:
    """Work the catalog out again for every logged food. Returns whether anything changed.

    With a broken file the catalog stays as it is, and only the states are written. That file is no longer held, so
    every check tries it again; the valid ones are held as they were when the catalog was worked out. The files that
    exist have an ETag in `etags`. Raises FieldError, and changes nothing, for what SQLite can't store.
    """
    before = _content(connection)
    try:
        with connection:  # one transaction
            _write(connection, files, etags)
    except (UnicodeEncodeError, OverflowError):  # half a character, or a whole number that is too big
        pass
    else:
        return _content(connection) != before
    raise FieldError("the food files have a text or number that doesn't fit the index")


def _write(connection: sqlite3.Connection, files: FoodFiles, etags: Mapping[str, str]) -> None:
    for key, (state, reason) in files.states.items():
        connection.execute("UPDATE food_files SET state = ?, reason = ? WHERE source_key = ?", (state, reason, key))
        if state == "invalid" or files.error is None:
            connection.execute("DELETE FROM indexed_sources WHERE source_key = ?", (key,))
    if files.error is not None:
        return
    for key, etag in etags.items():
        insert(connection, "indexed_sources", {"source_key": key, "etag": etag})

    connection.execute("DELETE FROM food_catalog")
    connection.execute("DELETE FROM recipe_ingredients")
    usable = {fdc_id: found for fdc_id, entry in files.ingredients.items() if (found := _ingredient(entry))}
    for name, in connection.execute("SELECT DISTINCT food_name FROM food_log_entries").fetchall():
        insert(connection, "food_catalog", {"food_name": name, **_catalog_row(name, files, usable)})
    for recipe in files.recipes["recipes"].values():
        for position, ingredient in enumerate(recipe["ingredients"], start=1):
            insert(connection, "recipe_ingredients", {
                "recipe_name": recipe["name"], "position": position, **ingredient,
                **usable.get(ingredient["fdc_id"], {})})


def _content(connection: sqlite3.Connection) -> list[list[tuple]]:
    """Every row that an update can change."""
    places = ", ".join("?" * len(FOOD_FILES))
    return [
        connection.execute("SELECT * FROM food_files ORDER BY source_key").fetchall(),
        connection.execute("SELECT * FROM food_catalog ORDER BY food_name").fetchall(),
        connection.execute("SELECT * FROM recipe_ingredients ORDER BY recipe_name, position").fetchall(),
        connection.execute(f"SELECT * FROM indexed_sources WHERE source_key IN ({places}) ORDER BY source_key",
                           FOOD_FILES).fetchall(),
    ]


def _catalog_row(name: str, files: FoodFiles, usable: Mapping[int, dict]) -> dict[str, object]:
    """The state of a logged food, by the first rule that fits, and what belongs to it.

    An old match or an old "not found" counts like a new one, because nothing is looked up here.
    """
    recipe_name = files.recipes["by_food"].get(name)
    if recipe_name is not None:
        ingredients = files.recipes["recipes"][recipe_name]["ingredients"]
        complete = all(ingredient["fdc_id"] in usable for ingredient in ingredients)
        return {"state": "recipe" if complete else "lookup_failed", "recipe_name": recipe_name}
    text = files.texts.get(name)
    if text == "skip":
        return {"state": "skipped"}
    entry = files.matches.get(name, {})
    if entry.get("usda_query") == (text or name):  # without a text, the app searches for the food's own name
        if entry.get("not_found"):
            return {"state": "not_in_usda"}
        match = _match(entry)
        if match is not None:
            return {"state": "usda", **match}
    return {"state": "lookup_failed" if text else "untranslated"}


def _match(entry: dict) -> dict[str, object] | None:
    """The columns of a food's match. None when a field isn't usable: one damaged entry stops no other food.

    A match from before the app stored macros counts, as in the app, without any. A single macro that is missing gets no
    value, because matcher.py reads all of them.
    """
    found, macros = _usda_food(entry), entry.get("usda_macros")
    fdc_id, confidence, distance = (entry.get(field) for field in ("usda_fdc_id", "confidence", "macro_distance"))
    if (found is None or not (macros is None or _are_figures(macros)) or type(fdc_id) not in (int, type(None))
            or not isinstance(confidence, str | None) or not _is_figure(distance)):
        return None
    if macros is not None:
        found["macros_json"] = json.dumps({**dict.fromkeys(_MACROS), **macros})
    return {**found, "usda_fdc_id": fdc_id, "confidence": confidence, "macro_distance": distance}


def _ingredient(entry: dict) -> dict[str, object] | None:
    """The columns of an ingredient. None when they aren't usable, or a macro is missing: a recipe needs all four."""
    found, macros = _usda_food(entry), entry.get("usda_macros")
    if found is None or not _are_figures(macros) or not macros.keys() >= set(_MACROS):
        return None
    return {**found, "macros_json": json.dumps(macros)}


def _usda_food(entry: dict) -> dict[str, object] | None:
    """The name and nutrients of a match or an ingredient. None when they aren't usable."""
    name, nutrients = entry.get("usda_name"), entry.get("per_100g")
    if not (isinstance(name, str | None) and _are_figures(nutrients)):
        return None
    return {"usda_name": name, "per_100g_json": json.dumps(nutrients)}


def _are_figures(value: object) -> bool:
    return isinstance(value, dict) and all(map(_is_figure, value.values()))


def _is_figure(value: object) -> bool:
    """Whether it is a finite number, or None: USDA has no value."""
    return value is None or type(value) in (int, float) and abs(value) <= sys.float_info.max


def _recipes(body: bytes) -> CustomFoods:
    reason = _NOT_VALID
    try:
        return parse_custom_foods(body)
    except CustomFoodsError as error:  # its own text has names and values
        if error.recipe_number is not None:
            reason = f"recipe {error.recipe_number} isn't valid"
    except Exception:  # noqa: BLE001 - a date or a tag that can't be read, or deep nesting: YAML raises many kinds
        pass
    raise FieldError(reason)


def _mapped_texts(body: bytes) -> dict[str, str]:
    """The lookup texts in food_mappings.yaml, as `config.load_food_mappings` finds them."""
    try:
        content = yaml.safe_load(body)
        mappings = ({} if content is None else content).get("mappings")
        return _texts({} if mappings is None else mappings)
    except Exception:  # noqa: BLE001 - as above, and what is no mapping
        pass
    raise FieldError(_NOT_VALID)


def _texts(given: dict) -> dict[str, str]:
    """Without empty ones, as `translator.stored_mappings` reads them."""
    return {name: str(text).strip() for name, text in given.items() if text and str(text).strip()}


def _entries(body: bytes) -> dict[str, dict]:
    reason = _NOT_VALID
    try:
        return read_entries(body)
    except UnmergeableDatabase as error:  # its text never holds content of the file
        reason = str(error)
    except RecursionError:  # thousands of brackets in each other
        pass
    raise FieldError(reason)
