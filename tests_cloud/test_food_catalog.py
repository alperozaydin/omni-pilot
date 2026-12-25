"""The Food Catalog: which state a logged food gets, and what a broken food file changes."""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable

import pytest

from omni_pilot_cloud import FOOD_DB_KEY, FOOD_FILES, MAPPINGS_KEY, RECIPES_KEY
from omni_pilot_cloud.errors import FieldError
from omni_pilot_cloud.food_catalog import read_food_files, update_catalog
from tests_cloud.helpers import connect, export_file, food, food_files

ETAGS = dict.fromkeys(FOOD_FILES, '"new"')
MATCH = {"nutrients": {"iron_mg": 2.5}, "macros": {"protein": 7}}
SALAD = {"salad": {"foods": ["Test Salad"], "ingredients": {11: 3, 12: 1}}}
INGREDIENTS = {11: {"nutrients": {"iron_mg": 1}, "macros": {"fat": 9}}, 12: MATCH}


def logged(*names: str) -> bytes:
    return export_file(foods=[food("2026-01-03", name) for name in names])


def catalog(connection: sqlite3.Connection) -> dict[str, dict]:
    return {row["food_name"]: dict(row) for row in connection.execute("SELECT * FROM food_catalog")}


def content(connection: sqlite3.Connection) -> list[list[tuple]]:
    return [sorted(map(tuple, connection.execute(f"SELECT * FROM {table}")), key=str)
            for table in ("food_files", "food_catalog", "recipe_ingredients", "indexed_sources")]


def files_state(connection: sqlite3.Connection) -> dict[str, tuple[str, str | None]]:
    return {row["source_key"]: (row["state"], row["reason"])
            for row in connection.execute("SELECT * FROM food_files")}


def held(connection: sqlite3.Connection) -> dict[str, str]:
    return {row["source_key"]: row["etag"] for row in connection.execute("SELECT * FROM indexed_sources")
            if row["source_key"] in FOOD_FILES}


def changed(files: dict[str, bytes], key: str, change: Callable[[dict], object]) -> dict[str, bytes]:
    """The same files with one JSON file changed in place."""
    whole = json.loads(files[key])
    change(whole)
    return {**files, key: json.dumps(whole).encode()}


@pytest.mark.parametrize(("name", "files", "state"), [
    ("Test Salad", food_files({}, SALAD, INGREDIENTS), "recipe"),
    ("Test Salad", food_files({}, SALAD, {11: MATCH}), "lookup_failed"),
    ("Test Salad", food_files({"Test Salad": {"text": "skip"}}, SALAD, INGREDIENTS), "recipe"),
    ("Test Salad", food_files({"Test Salad": {"text": "salad", **MATCH}}, SALAD, INGREDIENTS), "recipe"),
    ("Water", food_files({"Water": {"text": "skip"}}), "skipped"),
    ("Water", food_files({"Water": {"text": "skip", **MATCH}}), "skipped"),
    ("Feta", food_files({"Feta": {"text": "cheese, feta", **MATCH}}), "usda"),
    ("Feta", food_files({"Feta": {"text": "cheese, feta", **MATCH, "match_version": 0}}), "usda"),
    ("feta", food_files({"feta": MATCH}), "usda"),
    ("Feta", food_files({"Feta": {"text": "cheese", "not_found": True}}), "not_in_usda"),
    ("Feta", food_files({"Feta": {"text": "x", "not_found": True, "last_updated": "2020-01-05"}}), "not_in_usda"),
    ("feta", food_files({"feta": {"not_found": True}}), "not_in_usda"),
    ("Feta", food_files({"Feta": {"text": "cheese, feta"}}), "lookup_failed"),
    ("Feta", food_files({"Feta": {"text": "cheese, feta", **MATCH, "query": "Feta"}}), "lookup_failed"),
    ("Feta", food_files({"Feta": {"text": "cheese", "not_found": True, "query": "feta"}}), "lookup_failed"),
    ("Feta", food_files({"Feta": {**MATCH, "query": "cheese, feta"}}), "untranslated"),
    ("Feta", food_files({}), "untranslated"),
    ("skip", food_files({}), "untranslated"),
    ("Feta", {}, "untranslated"),
], ids=[
    "recipe", "an ingredient is missing", "recipe before skip", "recipe before a match", "skip",
    "skip before a match", "match", "old match version", "match under its own name", "not found", "old not found",
    "not found under its own name", "never looked up", "match for another text", "not found for another text",
    "no text and a match for one", "unknown food", "a food called skip", "no files",
])
def test_the_state_of_a_food(tmp_path, name, files, state):
    connection = connect(tmp_path, logged(name), food=files)
    assert {food_name: row["state"] for food_name, row in catalog(connection).items()} == {name: state}


def test_the_rows(tmp_path):
    files = food_files(
        {"Feta": {"text": "cheese, feta", **MATCH, "confidence": "weak", "distance": 0.4, "usda_id": 77},
         "Water": {"text": "skip"}, "Never Logged": MATCH},
        {**SALAD, "soup": {"foods": ["Test Soup"], "ingredients": {13: 2}}}, INGREDIENTS)
    connection = connect(tmp_path, logged("Feta", "Water", "Test Salad", "Test Soup"), food=files)
    rows = catalog(connection)
    feta = rows.pop("Feta")
    nutrients, macros = json.loads(feta.pop("per_100g_json")), json.loads(feta.pop("macros_json"))
    assert feta == {"food_name": "Feta", "state": "usda", "recipe_name": None, "usda_fdc_id": 77,
                    "usda_name": "USDA Feta", "confidence": "weak", "macro_distance": 0.4}
    assert (nutrients["iron_mg"], nutrients["zinc_mg"], "retinol_mcg" in nutrients) == (2.5, None, True)
    assert macros == {"protein_g": 7, "fat_g": 0, "carbs_g": 0, "fiber_g": 0}
    others = {name: {column: value for column, value in row.items() if value is not None} for name, row in rows.items()}
    assert others == {
        "Water": {"food_name": "Water", "state": "skipped"},
        "Test Salad": {"food_name": "Test Salad", "state": "recipe", "recipe_name": "salad"},
        "Test Soup": {"food_name": "Test Soup", "state": "lookup_failed", "recipe_name": "soup"},
    }
    ingredients = [dict(row) for row in connection.execute(
        "SELECT * FROM recipe_ingredients ORDER BY recipe_name, position")]
    assert [(row["recipe_name"], row["position"], row["fdc_id"], row["share"], row["usda_name"])
            for row in ingredients] == [
        ("salad", 1, 11, 0.75, "USDA 11"), ("salad", 2, 12, 0.25, "USDA 12"), ("soup", 1, 13, 1, None)]
    assert json.loads(ingredients[0]["per_100g_json"])["iron_mg"] == 1
    assert json.loads(ingredients[0]["macros_json"])["fat_g"] == 9
    assert (ingredients[2]["per_100g_json"], ingredients[2]["macros_json"]) == (None, None)
    assert files_state(connection) == dict.fromkeys(FOOD_FILES, ("ok", None))
    assert held(connection) == dict.fromkeys(FOOD_FILES, '"e"')


def test_the_databases_text_beats_the_one_of_the_mappings(tmp_path):
    files = food_files({name: {"text": "cheese, feta", **MATCH} for name in ("Feta", "Gouda", "Brie")})
    files = changed(files, FOOD_DB_KEY, lambda whole: whole["translations"].update({
        "2": {"german": "Gouda", "english": "  "}, "3": {"german": "Brie"}}))  # these two have none
    files[MAPPINGS_KEY] = b"mappings:\n  Feta: skip\n  Gouda: ' skip '\n  Brie:\n  2024: skip\n"
    connection = connect(tmp_path, logged("Feta", "Gouda", "Brie", "2024"), food=files)
    assert {name: row["state"] for name, row in catalog(connection).items()} == {
        "Feta": "usda", "Gouda": "skipped", "Brie": "untranslated", "2024": "untranslated"}


# In a match and in an ingredient.
DAMAGE = [
    {"per_100g": None}, {"per_100g": ["SECRET"]}, {"per_100g": {"iron_mg": "SECRET"}}, {"per_100g": {"iron_mg": True}},
    {"per_100g": {"iron_mg": float("nan")}}, {"per_100g": {"iron_mg": 10**400}},
    {"usda_macros": "SECRET"}, {"usda_macros": {"protein_g": [], "fat_g": 1, "carbs_g": 1, "fiber_g": 1}},
    {"usda_name": {"SECRET": 1}},
]


@pytest.mark.parametrize("damage", [
    *DAMAGE, {"usda_macros": []}, {"usda_fdc_id": "SECRET"}, {"confidence": ["SECRET"]}, {"macro_distance": "SECRET"},
    {"macro_distance": 10**400},
], ids=str)
def test_a_damaged_match_counts_as_if_it_were_not_there(tmp_path, damage):
    """The other foods aren't touched."""
    files = food_files({"Feta": {"text": "cheese", **MATCH, **damage}, "Gouda": {"text": "cheese", **MATCH}})
    connection = connect(tmp_path, logged("Feta", "Gouda"), food=files)
    assert {name: row["state"] for name, row in catalog(connection).items()} == {
        "Feta": "lookup_failed", "Gouda": "usda"}
    assert files_state(connection)[FOOD_DB_KEY] == ("ok", None)


@pytest.mark.parametrize("damage", [*DAMAGE, {"usda_macros": None}, {"usda_macros": {"protein_g": 1}}], ids=str)
def test_a_damaged_ingredient_counts_as_if_it_were_not_there(tmp_path, damage):
    """Also one without all four macros, which a recipe can't do without."""
    files = food_files({"Gouda": {"text": "cheese", **MATCH}}, SALAD, INGREDIENTS)
    connection = connect(tmp_path, logged("Gouda", "Test Salad"),
                         food=changed(files, FOOD_DB_KEY, lambda whole: whole["usda_foods"]["1"].update(damage)))
    assert {name: row["state"] for name, row in catalog(connection).items()} == {
        "Gouda": "usda", "Test Salad": "lookup_failed"}
    assert files_state(connection)[FOOD_DB_KEY] == ("ok", None)


@pytest.mark.parametrize("without", [
    ("usda_macros", "match_version", "macro_distance", "matched_by"), ("usda_macros", "usda_fdc_id", "confidence")])
def test_an_old_match_without_macros_is_a_match(tmp_path, without):
    """The app counts it too, and only has nothing to fit a placeholder weight to."""
    files = changed(food_files({"Feta": {"text": "cheese", **MATCH}}), FOOD_DB_KEY,
                    lambda whole: [whole["_default"]["1"].pop(field) for field in without])
    row = catalog(connect(tmp_path, logged("Feta"), food=files))["Feta"]
    assert (row["state"], row["macros_json"], json.loads(row["per_100g_json"])["iron_mg"]) == ("usda", None, 2.5)


@pytest.mark.parametrize(("stored", "expected"), [
    (None, None),
    ({"protein_g": 7, "fat_g": 1, "carbs_g": 2}, {"protein_g": 7, "fat_g": 1, "carbs_g": 2, "fiber_g": None}),
    ({"fat_g": 1}, {"protein_g": None, "fat_g": 1, "carbs_g": None, "fiber_g": None}),
])
def test_a_macro_that_a_match_lacks_has_no_value(tmp_path, stored, expected):
    """With all four keys, matcher.py can read them."""
    row = catalog(connect(tmp_path, logged("Feta"), food=food_files(
        {"Feta": {"text": "cheese", **MATCH, "usda_macros": stored}})))["Feta"]
    assert (row["state"], row["macros_json"] and json.loads(row["macros_json"])) == ("usda", expected)


@pytest.mark.parametrize("text", [None, 5, True, ["skip"], {"SECRET": 1}])
def test_a_lookup_text_in_the_database_that_is_no_text_counts_as_none(text):
    files = food_files({"Feta": {"text": "skip"}})
    files = changed(files, FOOD_DB_KEY, lambda whole: whole["translations"]["1"].update({"english": text}))
    assert read_food_files({**files, MAPPINGS_KEY: None}).texts == {}
    assert read_food_files(files).texts == {"Feta": "skip"}


def test_a_deeply_nested_lookup_text_raises_nothing():
    """Python may read the JSON and still fail to turn the text into one, or refuse the JSON."""
    nested = b"[" * 100_000 + b"]" * 100_000
    body = b'{"translations": {"1": {"german": "SECRET", "english": ' + nested + b"}}}"
    files = read_food_files({FOOD_DB_KEY: body})
    assert files.error in (None, "food_db.json: not valid")
    assert files.texts == {}


def test_a_match_without_macro_distance_is_a_match(tmp_path):
    """MacroFactor had no macros to compare."""
    files = food_files({"Feta": {"text": "cheese", **MATCH, "confidence": "no_macros", "distance": None}})
    row = catalog(connect(tmp_path, logged("Feta"), food=files))["Feta"]
    assert (row["state"], row["confidence"], row["macro_distance"]) == ("usda", "no_macros", None)


GOOD_RECIPE = b"%s:\n  foods: [%s]\n  ingredients: [{fdc_id: 11, amount: 1}]\n"
TWO_RECIPES = GOOD_RECIPE % (b"a", b"A") + GOOD_RECIPE % (b"b", b"B")
DEEP = b"[" * 5000 + b"]" * 5000
NO_RECIPES = "custom_foods.yaml: not valid"
NO_MAPPINGS = "food_mappings.yaml: not valid"


@pytest.mark.parametrize(("key", "body", "reason"), [
    (RECIPES_KEY, TWO_RECIPES + b"SECRET:\n  foods: [SECRET]\n", "custom_foods.yaml: recipe 3 isn't valid"),
    (RECIPES_KEY, TWO_RECIPES + GOOD_RECIPE % (b"SECRET", b"A"), "custom_foods.yaml: recipe 3 isn't valid"),
    (RECIPES_KEY, b"SECRET: [", NO_RECIPES),
    (RECIPES_KEY, b"[SECRET]", NO_RECIPES),
    (RECIPES_KEY, b"SECRET: 1\nSECRET: 2", NO_RECIPES),
    (RECIPES_KEY, b"SECRET: 2024-99-99", NO_RECIPES),
    (RECIPES_KEY, b"? [SECRET]\n: 1", NO_RECIPES),
    (RECIPES_KEY, b"SECRET: " + DEEP, NO_RECIPES),
    (RECIPES_KEY, b"SECRET: !!bool SECRET", NO_RECIPES),
    (RECIPES_KEY, GOOD_RECIPE.replace(b"amount: 1", b"amount: 1" + b"0" * 400) % (b"SECRET", b"SECRET"), NO_RECIPES),
    (RECIPES_KEY, b"SECRET \xff", NO_RECIPES),
    (MAPPINGS_KEY, b"SECRET: [", NO_MAPPINGS),
    (MAPPINGS_KEY, b"[SECRET]", NO_MAPPINGS),
    (MAPPINGS_KEY, b"mappings: SECRET", NO_MAPPINGS),
    (MAPPINGS_KEY, b"SECRET: 2024-99-99", NO_MAPPINGS),
    (MAPPINGS_KEY, b"? [SECRET]\n: 1", NO_MAPPINGS),
    (MAPPINGS_KEY, b"SECRET: " + DEEP, NO_MAPPINGS),
    (MAPPINGS_KEY, b"SECRET: !!bool SECRET", NO_MAPPINGS),
    (FOOD_DB_KEY, b"SECRET", "food_db.json: the food database is no JSON object"),
    (FOOD_DB_KEY, b"", "food_db.json: the food database is no JSON object"),
    (FOOD_DB_KEY, b'{"SECRET": {}}', "food_db.json: the food database has an unknown table"),
    (FOOD_DB_KEY, b'{"_default": {"1": {"SECRET": 1}}}',
     "food_db.json: _default has an entry without a usable original_name"),
    (FOOD_DB_KEY, b'{"SECRET": ' + b"[" * 200_000 + b"]" * 200_000 + b"}", "food_db.json: not valid"),
])
def test_a_broken_file(key, body, reason):
    files = read_food_files({**food_files({}), key: body})
    assert files.states == {**dict.fromkeys(FOOD_FILES, ("ok", None)), key: ("invalid", reason)}
    assert files.error == reason
    assert "SECRET" not in reason


def test_what_is_no_mistake():
    """As the app reads them."""
    for body in (b"", b"# nothing", b"mappings:", b"other: 1"):
        assert read_food_files({RECIPES_KEY: b"", MAPPINGS_KEY: body, FOOD_DB_KEY: b"{}"}).error is None


def test_missing_files_and_the_first_error():
    files = read_food_files({RECIPES_KEY: None, FOOD_DB_KEY: b"broken", MAPPINGS_KEY: b"["})
    assert files.states[RECIPES_KEY] == ("missing", None)
    assert files.error == NO_MAPPINGS


BEFORE = food_files({"Feta": {"text": "cheese", **MATCH}}, SALAD, INGREDIENTS)


def test_a_broken_file_keeps_the_catalog(tmp_path):
    connection = connect(tmp_path, logged("Feta", "Test Salad", "Gouda"), food=BEFORE)
    old = catalog(connection)
    newer = {**food_files({"Feta": {"text": "skip"}, "Gouda": MATCH}), RECIPES_KEY: b"["}
    assert update_catalog(connection, read_food_files(newer), ETAGS) is True
    assert catalog(connection) == old
    assert files_state(connection) == {
        RECIPES_KEY: ("invalid", NO_RECIPES), MAPPINGS_KEY: ("ok", None), FOOD_DB_KEY: ("ok", None)}
    assert held(connection) == {MAPPINGS_KEY: '"e"', FOOD_DB_KEY: '"e"'}

    before = content(connection)
    assert update_catalog(connection, read_food_files(newer), ETAGS) is False
    assert content(connection) == before

    assert update_catalog(connection, read_food_files({**newer, RECIPES_KEY: b""}), ETAGS) is True
    assert {name: row["state"] for name, row in catalog(connection).items()} == {
        "Feta": "skipped", "Gouda": "usda", "Test Salad": "untranslated"}
    assert connection.execute("SELECT COUNT(*) FROM recipe_ingredients").fetchone()[0] == 0
    assert held(connection) == ETAGS


def test_the_same_files_again_change_nothing(tmp_path):
    connection = connect(tmp_path, logged("Feta"), food=BEFORE)
    assert update_catalog(connection, read_food_files(BEFORE), dict.fromkeys(FOOD_FILES, '"e"')) is False
    assert update_catalog(connection, read_food_files(BEFORE), ETAGS) is True


def test_a_missing_file_is_not_held(tmp_path):
    connection = connect(tmp_path, logged("Test Salad"), food=BEFORE)
    without = {**BEFORE, RECIPES_KEY: None}
    etags = {key: etag for key, etag in ETAGS.items() if key != RECIPES_KEY}
    assert update_catalog(connection, read_food_files(without), etags) is True
    assert files_state(connection)[RECIPES_KEY] == ("missing", None)
    assert held(connection) == etags
    assert catalog(connection)["Test Salad"]["state"] == "untranslated"


@pytest.mark.parametrize("files", [
    {**BEFORE, RECIPES_KEY: GOOD_RECIPE % (b'"\\ud800"', b"A")},
    {**BEFORE, RECIPES_KEY: (GOOD_RECIPE % (b"a", b"A")).replace(b"11", b"1" + b"0" * 30)},
    food_files({"Feta": {"text": "cheese", **MATCH, "usda_name": "\ud800"}}),
    food_files({"Feta": {"text": "cheese", **MATCH, "usda_id": 2**70}}),
], ids=["recipe", "ingredient", "USDA name", "USDA ID"])
def test_what_sqlite_refuses_changes_nothing(tmp_path, files):
    connection = connect(tmp_path, logged("Feta", "Test Salad"), food=BEFORE)
    before = content(connection)
    with pytest.raises(FieldError) as raised:
        update_catalog(connection, read_food_files(files), ETAGS)
    assert str(raised.value) == "the food files have a text or number that doesn't fit the index"
    assert raised.value.__cause__ is None and raised.value.__context__ is None
    assert content(connection) == before

    refused = read_food_files({**files, MAPPINGS_KEY: None}).refused(str(raised.value))
    assert refused.states == {
        RECIPES_KEY: ("invalid", str(raised.value)), MAPPINGS_KEY: ("missing", None),
        FOOD_DB_KEY: ("invalid", str(raised.value))}
