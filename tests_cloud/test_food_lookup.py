"""The lookup step: what it looks up, what it saves, and what happens when a person writes the food files meanwhile."""
from __future__ import annotations

import json
from collections.abc import Callable
from types import SimpleNamespace

import pytest
import yaml

from omni_pilot import sync
from omni_pilot.config import S3Config
from omni_pilot.s3 import S3Client
from omni_pilot.translator import set_mapping
from omni_pilot_cloud import (
    FOOD_DB_KEY,
    FOOD_FILES,
    GEMINI_KEY_PARAMETER,
    INDEX_KEY,
    MAPPINGS_KEY,
    RECIPES_KEY,
    USDA_KEY_PARAMETER,
)
from omni_pilot_cloud.errors import IngestError, WriteConflict
from omni_pilot_cloud.food_catalog import FoodFiles, read_food_files
from omni_pilot_cloud.food_lookup import WRITTEN_BY_US, GoneRecipe, Keys, LookedUp, Lookups, look_up_foods
from omni_pilot_cloud.indexer import rebuild
from tests_cloud.food_services import usda_food
from tests_cloud.helpers import before_put, export_file, food, food_files, store_exports, versions

KEYS = Keys("usda-key", "gemini-key")
NOTHING = LookedUp(0, {}, None, None)
BEANS, CORN, OATS = "Test Beans", "Test Corn", "Test Oats"
MATCH = {"macros": {"protein": 8, "carbs": 20}}
FLAKY = [f"Test {letter}" for letter in "ABCDEFGHI"]


@pytest.fixture(autouse=True)
def known_foods(services):
    services.texts = {BEANS: "beans, raw", CORN: "corn, raw", OATS: "oats, dry"}
    services.foods = {
        501: usda_food("Beans, raw", protein=8, carbs=20, iron_mg=2.5),
        502: usda_food("Corn, raw", protein=3, carbs=19),
        503: usda_food("Oats, dry", protein=13, fat=7, carbs=68),
        504: usda_food("Maize, raw", protein=3, carbs=19),
    }


def meal(name: str, day: str = "2026-01-03", grams: float = 250) -> dict:
    """A serving with the macros of the beans."""
    return food(day, name, 1.12 * grams, grams=grams, protein=0.08 * grams, carbs=0.2 * grams)


def share(store, *exports: bytes) -> None:
    """Bring exports into the Raw Archive and into the index, with the food files that are there."""
    store_exports(store, *exports)
    rebuild(store)


def log(store, *names: str) -> None:
    share(store, export_file(foods=[meal(name) for name in names]))


def put_all(store, files: dict[str, bytes]) -> None:
    for key in reversed(FOOD_FILES):  # the database first, like every writer
        if key in files:
            store.put(key, files[key])


def database(store) -> FoodFiles:
    return read_food_files({FOOD_DB_KEY: store.get(FOOD_DB_KEY).body})


def mappings(store) -> dict[str, str]:
    return yaml.safe_load(store.get(MAPPINGS_KEY).body)["mappings"]


def all_versions(store) -> list[int]:
    return [versions(store, key) for key in (FOOD_DB_KEY, MAPPINGS_KEY, RECIPES_KEY)]


def searches(services) -> list[object]:
    return [asked for kind, asked in services.requests if kind == "search"]


def change_match(store, name: str, change: Callable[[dict], object]) -> None:
    """Change a food's match in S3's database as a person or the daily review does."""
    whole = json.loads(store.get(FOOD_DB_KEY).body)
    change(next(entry for entry in whole["_default"].values() if entry["original_name"] == name))
    store.put(FOOD_DB_KEY, json.dumps(whole).encode())


def remove_match(store, name: str) -> None:
    whole = json.loads(store.get(FOOD_DB_KEY).body)
    whole["_default"] = {row: entry for row, entry in whole["_default"].items() if entry["original_name"] != name}
    store.put(FOOD_DB_KEY, json.dumps(whole).encode())


def set_text(store, folder, name: str, text: str) -> None:
    """What `make update-mapping` does."""
    paths = {key: folder / f"person-{key}" for key in (FOOD_DB_KEY, MAPPINGS_KEY)}
    for key, path in paths.items():
        stored = store.get(key)
        path.unlink(missing_ok=True)
        if stored is not None:
            path.write_bytes(stored.body)
    set_mapping(name, text, str(paths[FOOD_DB_KEY]), str(paths[MAPPINGS_KEY]))
    for key, path in paths.items():
        store.put(key, path.read_bytes())


@pytest.fixture
def clock(monkeypatch) -> SimpleNamespace:
    """The time as the lookup step sees it, in seconds."""
    clock = SimpleNamespace(now=1000)
    monkeypatch.setattr("omni_pilot_cloud.food_lookup.monotonic", lambda: clock.now)
    return clock


def slow(services, clock, seconds: int) -> None:
    """From now on, every request takes this long."""
    services.on_request = lambda: setattr(clock, "now", clock.now + seconds)


def meanwhile(services, action: Callable[[], object]) -> None:
    """Run `action` once, while the next request is on its way: after the food files were read, before any write."""

    def run():
        services.on_request = None
        action()

    services.on_request = run


def test_a_new_food_is_translated_matched_and_saved(store, services):
    log(store, BEANS)
    assert look_up_foods(store, KEYS, "model") == LookedUp(0, {"translated": 1, "matched": 1}, None, None, saved=True)
    assert database(store).matches[BEANS]["usda_fdc_id"] == 501
    assert database(store).matches[BEANS]["per_100g"]["iron_mg"] == 2.5
    assert mappings(store) == {BEANS: "beans, raw"}
    assert services.requests == [("gemini", [BEANS]), ("search", "beans, raw"), ("search", "bean")]
    assert services.keys == set(KEYS)
    assert [store.get(key).metadata for key in (FOOD_DB_KEY, MAPPINGS_KEY)] == [WRITTEN_BY_US] * 2


def test_all_logged_entries_count(store, services):
    """One meal has a placeholder weight, the other a real one, so the match is made by the real one."""
    photo = food("2026-01-03", BEANS, 900, grams=100, protein=5, fat=60, carbs=80)
    share(store, export_file(foods=[photo]), export_file(foods=[meal(BEANS, "2026-01-04")]))
    assert look_up_foods(store, KEYS, "model").counts["matched"] == 1
    match = database(store).matches[BEANS]
    assert (match["matched_by"], match["confidence"]) == ("per_100g", "good")
    assert match["macro_distance"] == pytest.approx(0, abs=0.001)


def test_a_food_with_only_placeholder_weights_is_matched_by_its_proportions(store, services):
    """100 g can't have these macros, but their proportions are those of the beans."""
    share(store, export_file(foods=[food("2026-01-03", BEANS, 560, grams=100, protein=40, carbs=100)]))
    look_up_foods(store, KEYS, "model")
    match = database(store).matches[BEANS]
    assert (match["usda_fdc_id"], match["matched_by"], match["confidence"]) == (501, "proportions", "good")


def test_a_day_whose_export_lacks_a_column_changes_no_match(store, services):
    incomplete = export_file(foods=[meal(BEANS, "2026-01-04", grams=2000), meal(CORN, "2026-01-04")],
                             rename={"Protein (g)": "Something else"})
    share(store, export_file(foods=[meal(BEANS)]), incomplete)
    assert look_up_foods(store, KEYS, "model") == LookedUp(0, {"translated": 1, "matched": 1}, None, None, saved=True)
    assert database(store).matches[BEANS]["macro_distance"] == pytest.approx(0, abs=0.001)
    assert services.requests == [("gemini", [BEANS]), ("search", "beans, raw"), ("search", "bean")]


def test_nothing_to_do_writes_nothing(store, services):
    log(store, BEANS)
    look_up_foods(store, KEYS, "model")
    services.requests.clear()
    assert look_up_foods(store, KEYS, "model") == NOTHING
    assert versions(store, FOOD_DB_KEY) == 1 and services.requests == []
    assert all_versions(store) == [1, 1, 0]


def test_without_a_food_no_file_is_created(store, services):
    rebuild(store)
    assert look_up_foods(store, KEYS, "model") == NOTHING
    assert (all_versions(store), services.requests) == ([0, 0, 0], [])


def test_missing_files_are_created(store, services, monkeypatch):
    log(store, BEANS)
    tried = before_put(store, monkeypatch, lambda: None)
    look_up_foods(store, KEYS, "model")
    assert tried == [FOOD_DB_KEY, MAPPINGS_KEY]


def test_a_file_created_meanwhile_is_not_replaced(store, services):
    log(store, BEANS)
    meanwhile(services, lambda: put_all(store, food_files({CORN: {"text": "corn, raw", **MATCH}})))
    look_up_foods(store, KEYS, "model")
    assert database(store).matches.keys() == mappings(store).keys() == {BEANS, CORN}


def test_texts_that_only_the_mappings_have_are_no_translations(store, services):
    log(store, BEANS)
    store.put(MAPPINGS_KEY, food_files({BEANS: {"text": "beans, raw"}})[MAPPINGS_KEY])
    assert look_up_foods(store, KEYS, "model") == LookedUp(0, {"matched": 1}, None, None, saved=True)
    assert database(store).texts == {BEANS: "beans, raw"}
    assert all_versions(store) == [1, 1, 0]


@pytest.mark.parametrize(("key", "body"), [(RECIPES_KEY, b"- a"), (MAPPINGS_KEY, b"["), (FOOD_DB_KEY, b"{")])
def test_a_broken_file_stops_before_any_request(store, services, key, body):
    log(store, BEANS)
    put_all(store, {**food_files({}), key: body})
    found = look_up_foods(store, KEYS, "model")
    assert found[:3] == (0, {}, None)
    assert found.broken.startswith(f"{key}: ")
    assert (all_versions(store), services.requests) == ([1, 1, 1], [])


def test_only_what_changed_is_written(store, services):
    log(store, BEANS)
    put_all(store, food_files({BEANS: {"text": "beans, raw", "usda_id": 501, **MATCH}}))
    change_match(store, BEANS, lambda match: match["per_100g"].pop("retinol_mcg"))
    services.foods[501]["amounts"]["319"] = 7
    assert look_up_foods(store, KEYS, "model") == LookedUp(0, {"retinol": 1}, None, None, saved=True)
    assert database(store).matches[BEANS]["per_100g"]["retinol_mcg"] == 7
    assert services.requests == [("food", 501)]
    assert all_versions(store) == [3, 1, 1]


def back_to_old_units(store, *, without: str | None = None) -> None:
    """Give every match and ingredient EPA and DHA in grams under their old keys, as older code stored them."""
    whole = json.loads(store.get(FOOD_DB_KEY).body)
    for entry in [*whole["_default"].values(), *whole["usda_foods"].values()]:
        figures = entry["per_100g"]
        figures |= {f"omega3_{key}": figures.pop(key) / 1000 for key in ("epa_mg", "dha_mg")}
        figures.pop(without, None)
    store.put(FOOD_DB_KEY, json.dumps(whole).encode())


@pytest.fixture
def looked_up(store, services) -> None:
    """A food and an ingredient of a recipe, both already looked up."""
    services.foods[501] = usda_food("Beans, raw", protein=8, carbs=20, epa_mg=13, dha_mg=21)
    log(store, BEANS, "Test Salad")
    put_all(store, food_files({}, {"salad": {"foods": ["Test Salad"], "ingredients": {501: 1}}}))
    look_up_foods(store, KEYS, "model")
    services.requests.clear()


def test_old_units_are_converted_and_saved(store, services, looked_up):
    back_to_old_units(store)

    assert look_up_foods(store, KEYS, "model") == LookedUp(0, {}, None, None, saved=True)

    assert services.requests == []
    for entry in (database(store).matches[BEANS], database(store).ingredients[501]):
        figures = entry["per_100g"]
        assert (figures["epa_mg"], figures["dha_mg"]) == (pytest.approx(13), pytest.approx(21))
        assert not figures.keys() & {"omega3_epa_mg", "omega3_dha_mg"}
    assert look_up_foods(store, KEYS, "model") == NOTHING


def test_retinol_filled_into_an_old_entry_counts_as_retinol(store, services, looked_up):
    back_to_old_units(store, without="retinol_mcg")
    assert look_up_foods(store, KEYS, "model") == LookedUp(0, {"retinol": 2}, None, None, saved=True)


def test_a_food_that_usda_does_not_have(store, services):
    log(store, BEANS)
    services.foods.clear()
    assert look_up_foods(store, KEYS, "model") == LookedUp(
        0, {"translated": 1, "not_in_usda": 1}, None, None, saved=True)
    assert database(store).matches[BEANS]["not_found"] is True


def test_ingredients_of_a_recipe(store, services):
    """The answer for the group leaves out one that USDA has, and USDA doesn't know another."""
    log(store, "Test Salad")
    recipe = {"salad": {"foods": ["Test Salad"], "ingredients": {501: 1, 502: 1, 999: 1}}}
    put_all(store, food_files({}, recipe))
    services.left_out = {502}
    assert look_up_foods(store, KEYS, "model") == LookedUp(
        0, {"ingredients": 2, "gone": 1}, None, None, saved=True, gone=(GoneRecipe(1, "salad"),))
    assert database(store).ingredients.keys() == {501, 502}
    assert services.requests == [("foods", [501, 502, 999]), ("food", 502), ("food", 999)]


def test_a_wrong_id_that_is_the_only_one_missing_fails_no_run(store, services):
    """Otherwise a mistyped ID in a recipe would make every later run fail."""
    log(store, "Test Salad")
    put_all(store, food_files({}, {"salad": {"foods": ["Test Salad"], "ingredients": {999: 1}}}))
    assert look_up_foods(store, KEYS, "model") == NOTHING._replace(
        counts={"gone": 1}, gone=(GoneRecipe(1, "salad"),))
    assert services.requests == [("foods", [999]), ("food", 999)]


def test_without_a_usable_index_nothing_is_looked_up(store, services):
    store_exports(store, export_file(foods=[meal(BEANS)]))
    for body in (None, b"SECRET"):
        if body is not None:
            store.put(INDEX_KEY, body)
        with pytest.raises(IngestError) as error:
            look_up_foods(store, KEYS, "model")
        assert "Health Index" in str(error.value) and error.value.__context__ is None
    assert (all_versions(store), services.requests) == ([0, 0, 0], [])


def test_what_worked_is_saved_when_usda_stops(store, services):
    log(store, BEANS, CORN, OATS)
    services.statuses["corn, raw"] = 429
    assert look_up_foods(store, KEYS, "model") == LookedUp(
        2, {"translated": 3, "matched": 1}, "rate_limited", None, saved=True)
    assert database(store).matches.keys() == {BEANS}
    assert mappings(store) == services.texts
    assert searches(services) == ["beans, raw", "bean", "corn, raw"]


def test_a_text_with_half_a_character_costs_only_its_own_food(store, services):
    """One from Gemini isn't taken. One that is already stored can't be sent to USDA."""
    log(store, BEANS, CORN, OATS)
    put_all(store, food_files({OATS: {"text": "oats \ud83e"}}))
    services.texts[CORN] = "corn \ud83e"
    assert look_up_foods(store, KEYS, "model") == LookedUp(2, {"translated": 1, "matched": 1}, None, None, saved=True)
    assert database(store).matches.keys() == {BEANS}
    assert mappings(store) == {BEANS: "beans, raw", OATS: "oats \ud83e"}


def test_a_name_that_gemini_cannot_answer_costs_only_its_own_food(store, services, monkeypatch):
    """Its next run asks for it alone. A conflict in the first run doesn't make it ask again."""
    log(store, BEANS, CORN, OATS)
    services.answered_twice = {CORN}
    before_put(store, monkeypatch, lambda: put_all(store, food_files({})))
    assert look_up_foods(store, KEYS, "model") == LookedUp(1, {"translated": 2, "matched": 2}, None, None, saved=True)
    gemini = [("gemini", foods) for foods in ([BEANS, CORN, OATS], [BEANS, CORN], [OATS], [BEANS], [CORN])]
    assert [request for request in services.requests if request[0] == "gemini"] == gemini
    assert mappings(store) == {BEANS: "beans, raw", OATS: "oats, dry"}

    services.requests.clear()
    assert look_up_foods(store, KEYS, "model") == LookedUp(1, {}, None, None)
    assert services.requests == [("gemini", [CORN])]


APPROVED = {"usda_query": "maize, raw", "usda_id": 77, "reviewed_fdc_id": 77, **MATCH}


@pytest.mark.parametrize("keys", [KEYS, Keys(None, None)])
def test_an_approved_match_stays_when_its_lookup_text_is_lost(store, services, keys):
    log(store, BEANS)
    put_all(store, food_files({BEANS: APPROVED}))
    assert look_up_foods(store, keys, "model") == LookedUp(0, {}, None, None, saved=True)
    assert database(store).matches[BEANS]["usda_fdc_id"] == 77
    assert database(store).texts == mappings(store) == {BEANS: "maize, raw"}
    assert services.requests == []
    assert look_up_foods(store, keys, "model") == NOTHING


def test_a_match_that_is_approved_meanwhile_gets_its_lost_text_back(store, services):
    """Gemini gave a new text in the first attempt, which must not come back with the second."""
    log(store, BEANS)
    put_all(store, food_files({BEANS: {**APPROVED, "reviewed_fdc_id": None}}))
    meanwhile(services, lambda: change_match(store, BEANS, lambda match: match.update(reviewed_fdc_id=77)))
    assert look_up_foods(store, KEYS, "model") == LookedUp(0, {"kept": 1}, None, None, saved=True)
    assert database(store).matches[BEANS]["usda_fdc_id"] == 77
    assert database(store).texts == mappings(store) == {BEANS: "maize, raw"}
    assert [kind for kind, _ in services.requests].count("gemini") == 1


def test_without_a_usda_key(store, services):
    keys = Keys(None, "gemini-key")
    log(store, BEANS)
    put_all(store, food_files({BEANS: {"text": "beans, raw", **MATCH}}))
    assert look_up_foods(store, keys, "model") == NOTHING
    log(store, BEANS, CORN)
    assert look_up_foods(store, keys, "model") == LookedUp(
        1, {"translated": 1}, "no_key", None, saved=True, usda_key="missing")
    assert services.requests == [("gemini", [CORN])]


def test_without_a_gemini_key(store, services):
    log(store, BEANS, CORN)
    put_all(store, food_files({CORN: {"text": "corn, raw"}}))
    assert look_up_foods(store, Keys("usda-key", None), "model") == LookedUp(
        1, {"matched": 1}, None, None, saved=True, gemini_key="missing")
    assert searches(services) == ["corn, raw", "corn"] and len(services.requests) == 2
    assert database(store).matches.keys() == {CORN}


@pytest.mark.parametrize(("trouble", "said"), [
    ("wrong key", "rejected"), ("no key", "missing"), ("timeout", "unknown"), (429, "unknown"),
])
@pytest.mark.parametrize("service", ["usda", "gemini"])
def test_what_is_wrong_with_a_key(store, services, service, trouble, said):
    log(store, BEANS)
    if service == "usda":
        put_all(store, food_files({BEANS: {"text": "beans, raw"}}))
    if trouble == "no key":
        keys = KEYS._replace(**{service: None})
    else:
        keys = KEYS
        setattr(services, service, trouble)
    found = look_up_foods(store, keys, "model")
    assert found.failed == 1
    assert {"usda": found.usda_key, "gemini": found.gemini_key} == {"usda": None, "gemini": None, service: said}


def test_a_key_that_no_food_needs_is_not_looked_at(store, services):
    log(store, BEANS)
    put_all(store, food_files({BEANS: {"text": "beans, raw", **MATCH}}))
    assert look_up_foods(store, Keys(None, None), "model") == NOTHING


def test_a_refused_lookup_text_shows_that_the_key_works(store, services):
    log(store, CORN)
    services.statuses = {"corn, raw": 400, "corn": 400}
    found = look_up_foods(store, KEYS, "model")
    assert (found.failed, found.usda_key, found.gemini_key) == (1, None, None)


def test_a_food_that_gemini_has_no_text_for_shows_that_the_key_works(store, services):
    log(store, "Test Unknown")
    found = look_up_foods(store, KEYS, "model")
    assert (found.failed, found.usda_key, found.gemini_key) == (1, None, None)


def test_recipes_with_a_missing_id(store, services):
    """The third one was never logged. With USDA down, nobody knows if an ID is missing."""
    log(store, "Test Salad", "Test Soup")
    put_all(store, food_files({}, {
        "salad": {"foods": ["Test Salad"], "ingredients": {501: 1}},
        "soup": {"foods": ["Test Soup"], "ingredients": {501: 1, 999: 1}},
        "stew": {"foods": ["Test Stew"], "ingredients": {999: 1}},
    }))
    services.usda = 500
    found = look_up_foods(store, KEYS, "model")
    assert (found.gone, found.gone_unknown) == ((), True)
    services.usda = 200
    found = look_up_foods(store, KEYS, "model")
    assert (found.gone, found.gone_unknown) == ((GoneRecipe(2, "soup"), GoneRecipe(3, "stew")), False)


def test_an_ingredient_that_only_lacks_retinol_is_not_missing(store, services):
    log(store, "Test Salad")
    put_all(store, food_files({}, {"salad": {"foods": ["Test Salad"], "ingredients": {501: 1}}}))
    look_up_foods(store, KEYS, "model")
    whole = json.loads(store.get(FOOD_DB_KEY).body)
    for entry in whole["usda_foods"].values():
        del entry["per_100g"]["retinol_mcg"]
    store.put(FOOD_DB_KEY, json.dumps(whole).encode())
    services.usda = 500
    found = look_up_foods(store, KEYS, "model")
    assert (found.failed, found.gone_unknown) == (1, False)


def test_a_recipe_corrected_meanwhile_has_no_missing_id(store, services):
    """The recipes of the last attempt count."""
    log(store, BEANS, "Test Salad")
    put_all(store, food_files({}, {"salad": {"foods": ["Test Salad"], "ingredients": {999: 1}}}))
    corrected = food_files({CORN: {"text": "corn, raw", **MATCH}},
                           {"salad": {"foods": ["Test Salad"], "ingredients": {501: 1}}})
    meanwhile(services, lambda: put_all(store, corrected))
    found = look_up_foods(store, KEYS, "model")
    assert (found.gone, found.counts["gone"]) == ((), 1)


@pytest.mark.parametrize("edit", ["approve", "defer", "set the text", "remove the match"])
def test_a_persons_change_of_the_same_food_wins(store, services, tmp_path, edit):
    """The food's match is an old one, so the first attempt picks a new one while the person looks at the old one."""
    log(store, BEANS)
    put_all(store, food_files({BEANS: {"text": "beans, raw", "usda_id": 77, "match_version": 0, **MATCH}}))
    edits = {
        "approve": lambda: change_match(store, BEANS, lambda match: match.update(reviewed_fdc_id=77)),
        "defer": lambda: change_match(store, BEANS, lambda match: match.update(deferred_fdc_id=77)),
        "set the text": lambda: set_text(store, tmp_path, BEANS, "maize, raw"),
        "remove the match": lambda: remove_match(store, BEANS),
    }
    meanwhile(services, edits[edit])
    found = look_up_foods(store, KEYS, "model")

    looked_up_again = {} if edit == "approve" else {"matched": 1}
    assert found == LookedUp(0, {"kept": 1, **looked_up_again}, None, None, saved=edit != "approve")
    match = database(store).matches[BEANS]
    assert {field: match.get(field) for field in ("usda_fdc_id", "usda_query", "reviewed_fdc_id", "deferred_fdc_id")} \
        == {"usda_fdc_id": 501, "usda_query": "beans, raw", "reviewed_fdc_id": None, "deferred_fdc_id": None} | {
            "approve": {"usda_fdc_id": 77, "reviewed_fdc_id": 77},
            "defer": {"deferred_fdc_id": 77},
            "set the text": {"usda_fdc_id": 504, "usda_query": "maize, raw"},
            "remove the match": {},
        }[edit]
    assert mappings(store) == {BEANS: "maize, raw" if edit == "set the text" else "beans, raw"}


def test_a_change_to_another_food_is_kept_too(store, services):
    log(store, BEANS, CORN)
    put_all(store, food_files({CORN: {"text": "corn, raw", "usda_id": 502, **MATCH}}))
    meanwhile(services, lambda: change_match(store, CORN, lambda match: match.update(reviewed_fdc_id=502)))
    assert look_up_foods(store, KEYS, "model") == LookedUp(0, {"translated": 1, "matched": 1}, None, None, saved=True)
    matches = database(store).matches
    assert (matches[BEANS]["usda_fdc_id"], matches[CORN]["reviewed_fdc_id"]) == (501, 502)
    assert mappings(store) == {BEANS: "beans, raw", CORN: "corn, raw"}
    assert services.requests == [("gemini", [BEANS]), ("search", "beans, raw"), ("search", "bean")]


def test_a_lookup_text_set_meanwhile_is_looked_up_in_the_same_run(store, services, tmp_path):
    log(store, BEANS, CORN)
    meanwhile(services, lambda: set_text(store, tmp_path, CORN, "maize, raw"))
    assert look_up_foods(store, KEYS, "model") == LookedUp(
        0, {"translated": 1, "matched": 2, "kept": 1}, None, None, saved=True)
    assert services.requests[0] == ("gemini", [BEANS, CORN]) and len(services.requests) == 7
    assert searches(services) == ["beans, raw", "bean", "corn, raw", "corn", "maize, raw", "maize"]
    assert database(store).matches[CORN]["usda_fdc_id"] == 504
    assert mappings(store) == {BEANS: "beans, raw", CORN: "maize, raw"}


def test_a_recipe_added_meanwhile_counts(store, services):
    """Its food failed in the first attempt, which counts no longer."""
    log(store, BEANS, "Test Salad")
    services.texts["Test Salad"] = "salad, raw"
    services.statuses["salad, raw"] = 500
    recipe = {"salad": {"foods": ["Test Salad"], "ingredients": {501: 1, 502: 1}}}
    meanwhile(services, lambda: put_all(store, food_files({OATS: {"text": "oats, dry", **MATCH}}, recipe)))
    assert look_up_foods(store, KEYS, "model") == LookedUp(
        0, {"translated": 2, "matched": 1, "ingredients": 2}, None, None, saved=True)
    assert services.requests[-1] == ("foods", [501, 502])
    assert database(store).ingredients.keys() == {501, 502}


def test_a_conflict_on_the_mappings_after_the_database_was_saved(store, services, monkeypatch, tmp_path):
    log(store, BEANS, CORN)

    def edit():
        if tried == [FOOD_DB_KEY, MAPPINGS_KEY]:
            set_text(store, tmp_path, CORN, "maize, raw")

    tried = before_put(store, monkeypatch, edit, times=2)
    assert look_up_foods(store, KEYS, "model") == LookedUp(0, {"translated": 2, "matched": 3}, None, None, saved=True)
    assert tried == [FOOD_DB_KEY, MAPPINGS_KEY] * 2
    assert searches(services) == ["beans, raw", "bean", "corn, raw", "corn", "maize, raw", "maize"]
    assert {name: match["usda_fdc_id"] for name, match in database(store).matches.items()} == {BEANS: 501, CORN: 504}
    assert mappings(store) == {BEANS: "beans, raw", CORN: "maize, raw"}


def test_a_database_put_back_after_it_was_saved_is_looked_up_anew(store, services, monkeypatch):
    """What was saved once is not written again as if it were still to be saved."""
    log(store, BEANS)
    before = food_files({CORN: {"text": "corn, raw", **MATCH}})

    def put_back():
        if tried == [FOOD_DB_KEY, MAPPINGS_KEY]:
            services.texts[BEANS] = "maize, raw"
            put_all(store, before)

    tried = before_put(store, monkeypatch, put_back, times=2)
    look_up_foods(store, KEYS, "model")
    assert database(store).matches[BEANS]["usda_fdc_id"] == 504
    assert mappings(store) == {BEANS: "maize, raw", CORN: "corn, raw"}


def test_four_conflicts_in_a_row(store, services, monkeypatch):
    log(store, BEANS)
    put_all(store, food_files({CORN: {"text": "corn, raw", **MATCH}}))
    tried = before_put(store, monkeypatch, lambda: change_match(
        store, CORN, lambda match: match.update(reviewed_fdc_id=len(tried))), times=4)
    with pytest.raises(WriteConflict) as error:
        look_up_foods(store, KEYS, "model")
    assert (str(error.value), error.value.__context__) == ("the food files in S3 kept changing", None)
    assert tried == [FOOD_DB_KEY] * 4
    assert {name: match["reviewed_fdc_id"] for name, match in database(store).matches.items()} == {CORN: 4}
    assert mappings(store) == {CORN: "corn, raw"}
    assert len(services.requests) == 3


def test_a_change_that_a_person_takes_back_stays_taken_back(store, services, monkeypatch):
    """The second attempt starts from the change, but must not count it as its own result."""
    log(store, BEANS)
    put_all(store, food_files({CORN: {"text": "corn, raw", **MATCH}}))
    original = store.get(FOOD_DB_KEY).body
    edits = [lambda: change_match(store, CORN, lambda match: match.update(reviewed_fdc_id=1001)),
             lambda: store.put(FOOD_DB_KEY, original)]
    before_put(store, monkeypatch, lambda: edits.pop(0)(), times=2)
    assert look_up_foods(store, KEYS, "model") == LookedUp(0, {"translated": 1, "matched": 1}, None, None, saved=True)
    matches = database(store).matches
    assert matches.keys() == {BEANS, CORN} and "reviewed_fdc_id" not in matches[CORN]


def test_a_stopped_run_stays_stopped_after_a_conflict(store, services, monkeypatch):
    """Both services work again at the time of the conflict, but the run asks neither."""
    log(store, BEANS, CORN, OATS)
    put_all(store, food_files({BEANS: {"text": "beans, raw"}, CORN: {"text": "corn, raw"}}))
    services.gemini, services.statuses["corn, raw"] = 500, 429

    def edit():
        services.gemini = 200
        services.statuses.clear()
        services.requests.clear()
        put_all(store, food_files({BEANS: {"text": "beans, raw"}, CORN: {"text": "maize, raw"}}))

    before_put(store, monkeypatch, edit)
    assert look_up_foods(store, KEYS, "model") == LookedUp(
        2, {"matched": 1}, "rate_limited", None, saved=True, gemini_key="unknown")
    assert services.requests == []
    assert database(store).matches.keys() == {BEANS}


def test_a_flaky_usda_stops_the_lookups_at_the_time_limit(store, services, clock):
    """Every third lookup works, so there are never 3 failures in a row. The next run goes on with what is left."""
    log(store, *FLAKY)
    texts = {name: name.replace(" ", "").lower() for name in FLAKY}  # one word, so one search is enough
    put_all(store, food_files({name: {"text": text} for name, text in texts.items()}))
    services.foods = {number: usda_food(text) for number, text in enumerate(texts.values(), start=1)}
    services.statuses = {text: "timeout" for name, text in texts.items() if name[-1] not in "CFI"}
    slow(services, clock, 40)
    assert look_up_foods(store, KEYS, "model") == LookedUp(7, {"matched": 2}, "time", None, saved=True)
    assert searches(services) == list(texts.values())[:8]
    assert database(store).matches.keys() == {"Test C", "Test F"}

    services.statuses.clear()
    services.requests.clear()
    assert look_up_foods(store, KEYS, "model") == LookedUp(0, {"matched": 7}, None, None, saved=True)
    assert searches(services) == [text for name, text in texts.items() if name[-1] not in "CF"]


@pytest.mark.parametrize(("text", "matched"), [("skip", {}), ("beans", {"matched": 50})])
def test_translating_has_a_shorter_limit(store, services, clock, text, matched):
    """USDA still has its turn. The log says why foods have no text, whether USDA was asked or not."""
    foods = [f"Test {number}" for number in range(10, 70)]
    log(store, *foods)
    services.texts = dict.fromkeys(foods, text)
    services.on_request = lambda: setattr(clock, "now", clock.now + (60 if len(services.requests) <= 2 else 1))
    assert look_up_foods(store, KEYS, "model") == LookedUp(10, {"translated": 50, **matched}, "time", None, saved=True)
    assert [request for request in services.requests if request[0] == "gemini"] \
        == [("gemini", foods[:25]), ("gemini", foods[25:50])]
    assert mappings(store).keys() == set(foods[:50])


@pytest.mark.parametrize(("status", "failed", "matched", "stopped"), [
    (200, 10, 1, "time"),
    (400, 11, 0, "time"),  # a refused lookup alone stops nothing, so it must not hide the reason
    (429, 11, 0, "rate_limited"),
])
def test_without_a_usable_answer_from_gemini_usda_is_still_asked(store, services, clock, status, failed, matched,
                                                                 stopped):
    foods = [f"Test {number}" for number in range(10, 20)]
    log(store, BEANS, "Test Salad", *foods)
    recipe = {"salad": {"foods": ["Test Salad"], "ingredients": {502: 1}}}
    put_all(store, food_files({BEANS: {"text": "beans, raw"}}, recipe))
    services.no_candidates = True
    services.statuses["beans, raw"] = status
    slow(services, clock, 5)
    counts = {"matched": 1, "ingredients": 1} if matched else {"ingredients": 1}
    assert look_up_foods(store, KEYS, "model") == LookedUp(failed, counts, stopped, None, saved=True)
    assert database(store).ingredients.keys() == {502}
    assert (BEANS in database(store).matches) == bool(matched)


def test_a_conflict_gives_the_translating_no_new_time(store, services, clock, monkeypatch):
    """The food that needs a text only appears with the second attempt, when a person has removed its own."""
    log(store, BEANS)
    put_all(store, food_files({BEANS: {"text": "beans, raw"}}))

    def edit():
        clock.now += 120
        put_all(store, food_files({}))

    before_put(store, monkeypatch, edit)
    found = look_up_foods(store, KEYS, "model")
    assert (found.failed, found.stopped) == (1, "time")
    assert [kind for kind, _ in services.requests] == ["search", "search"]


def test_all_attempts_share_the_time_limit(store, services, clock, monkeypatch, tmp_path):
    """The time is up when a person's new text for the corn comes in, and what is stored needs no time."""
    log(store, BEANS, CORN)
    put_all(store, food_files({CORN: {"text": "corn, raw", **MATCH}}))

    def edit():
        clock.now += 300
        set_text(store, tmp_path, CORN, "maize, raw")

    before_put(store, monkeypatch, edit)
    assert look_up_foods(store, KEYS, "model") == LookedUp(
        1, {"translated": 1, "matched": 1}, "time", None, saved=True)
    assert searches(services) == ["beans, raw", "bean"]
    assert mappings(store) == {BEANS: "beans, raw", CORN: "maize, raw"}


def test_after_the_time_limit_with_nothing_to_ask_nothing_has_stopped(store, services, clock, monkeypatch):
    log(store, BEANS)
    before_put(store, monkeypatch, lambda: (setattr(clock, "now", 9999), put_all(store, food_files({}))))
    assert look_up_foods(store, KEYS, "model") == LookedUp(0, {"translated": 1, "matched": 1}, None, None, saved=True)


def test_the_recipes_are_never_written(store, services, monkeypatch):
    log(store, BEANS, "Test Salad")
    recipes = food_files({}, {"salad": {"foods": ["Test Salad"], "ingredients": {501: 1}}})[RECIPES_KEY]
    store.put(RECIPES_KEY, recipes)
    tried = before_put(store, monkeypatch, lambda: None, times=0)
    assert look_up_foods(store, KEYS, "model").counts == {"translated": 1, "matched": 1, "ingredients": 1}
    assert tried == [FOOD_DB_KEY, MAPPINGS_KEY]
    assert store.get(RECIPES_KEY).body == recipes and versions(store, RECIPES_KEY) == 1


def test_push_works_after_the_cloud_found_a_deferred_food(store, services, tmp_path):
    """The daily review had left a food for the user that wasn't in USDA. Meanwhile, a review on a device adds the
    reason to the mark, and approves another food. If the cloud dropped the mark, the push would be refused."""
    log(store, BEANS, CORN)
    put_all(store, food_files({BEANS: {"text": "beans, raw", "not_found": True, "deferred_query": "beans, raw"},
                               CORN: {"text": "corn, raw", "usda_id": 502, **MATCH}}))
    client = S3Client(S3Config("omni-pilot-data", "eu-central-1", "made-up", "made-up", "settings.yaml"))
    files = sync.data_files(*(str(tmp_path / key) for key in (FOOD_DB_KEY, MAPPINGS_KEY, RECIPES_KEY)))
    state = sync.state_path(files[0].path)
    sync.pull(client, files, state)

    assert look_up_foods(store, KEYS, "model") == LookedUp(0, {"matched": 1}, None, None, saved=True)
    match = database(store).matches[BEANS]
    assert (match["usda_fdc_id"], match["deferred_query"]) == (501, "beans, raw")
    local = tmp_path / FOOD_DB_KEY
    whole = json.loads(local.read_bytes())
    whole["_default"]["1"]["deferred_reason"] = "no_macros"
    whole["_default"]["2"]["reviewed_fdc_id"] = 502
    local.write_text(json.dumps(whole))
    sync.push(client, files, state)

    matches = database(store).matches
    assert (matches[BEANS]["deferred_reason"], matches[CORN]["reviewed_fdc_id"]) == ("no_macros", 502)


def test_the_keys_are_read_from_ssm(ssm):
    lookups = Lookups(ssm, "model")
    assert (lookups.gemini_model, lookups.keys()) == ("model", Keys(None, None))
    ssm.put_parameter(Name=USDA_KEY_PARAMETER, Value="usda-key", Type="SecureString")
    assert lookups.keys() == Keys("usda-key", None)
    ssm.put_parameter(Name=GEMINI_KEY_PARAMETER, Value="gemini-key\n", Type="SecureString")
    assert lookups.keys() == KEYS
    ssm.put_parameter(Name=USDA_KEY_PARAMETER, Value=" ", Type="SecureString", Overwrite=True)
    assert lookups.keys() == Keys(None, "gemini-key")


@pytest.mark.parametrize("key", ["usda\u2013key", "usda key", "usda\tkey", "ключ"])
def test_a_key_that_cannot_be_sent_counts_as_missing(ssm, key):
    ssm.put_parameter(Name=USDA_KEY_PARAMETER, Value=key, Type="SecureString")
    ssm.put_parameter(Name=GEMINI_KEY_PARAMETER, Value="gemini-key", Type="SecureString")
    assert Lookups(ssm, "model").keys() == Keys(None, "gemini-key")
