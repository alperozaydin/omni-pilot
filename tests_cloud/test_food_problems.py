"""What is wrong with the food lookups, and on how many mornings. The checks start on Mon 12 Jan 2026."""
from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from hashlib import sha256

import pytest

from omni_pilot_cloud import FOOD_DB_KEY, FOOD_FILES, MAPPINGS_KEY, RECIPES_KEY
from omni_pilot_cloud.food_lookup import GoneRecipe, LookedUp
from omni_pilot_cloud.food_problems import FoodProblems, find_food_problems
from omni_pilot_cloud.jobs import LookupRun
from omni_pilot_cloud.open_problems import Affected, Mornings, Problem, Status, write_status
from omni_pilot_cloud.repair import FailedFile, Repaired
from tests_cloud.helpers import connect, export_file, food, food_files

UPLOADED = datetime(2026, 1, 11, 12, tzinfo=UTC)
FINE = Repaired(0, [], [], [], None)
BEANS, CORN, OATS, SALAD, TEA = "Test Beans", "Test Corn", "Test Oats", "Test Salad", "Test Tea"
MATCH = {"macros": {"protein": 8, "carbs": 20}}
EXPORT = export_file(foods=[food(f"2026-01-0{day}", name) for day, name in (
    (1, BEANS), (2, CORN), (3, CORN), (5, CORN), (6, TEA), (7, SALAD))])
RECIPES = {"stew": {"foods": ["Test Stew"], "ingredients": {7777: 1}},  # never logged
           "salad": {"foods": [SALAD], "ingredients": {7777: 1}}}
# Beans have nutrients. Corn waits for USDA, and so does the salad with its ingredient. Tea waits for Gemini.
FILES = food_files({BEANS: {"text": "beans, raw", **MATCH}, CORN: {"text": "corn, raw"}}, RECIPES)
ALL_FOUND = food_files({name: {"text": "beans, raw", **MATCH} for name in (BEANS, CORN, SALAD, TEA)})
ONLY_CORN = food_files({BEANS: {"text": "beans, raw", **MATCH}, CORN: {"text": "corn, raw"},
                        SALAD: {"text": "skip"}, TEA: {"text": "tea", "not_found": True}})
CORN_DAYS = (("2026-01-02", "2026-01-03"), ("2026-01-05", "2026-01-05"))
SALAD_DAY, TEA_DAY = (("2026-01-07", "2026-01-07"),), (("2026-01-06", "2026-01-06"),)
ASK = "Ask Claude Code in the omni-pilot repo to look at it."
SET_KEYS = "Run `make set-api-keys` in the omni-pilot repo."


def looked_up(**found: object) -> LookupRun:
    return LookupRun(None, LookedUp(0, {}, None, None)._replace(**found), None)


CRASH = LookupRun("the lookups failed: ClientError AccessDenied", None, "ClientError AccessDenied")
BROKEN = looked_up(broken="food_mappings.yaml: not valid")
GONE = looked_up(gone=(GoneRecipe(1, "stew"), GoneRecipe(2, "salad")))


def hashed(name: str) -> str:
    return sha256(name.encode()).hexdigest()[:8]


def on(*spans: tuple[str, str]) -> tuple[Affected, ...]:
    return tuple(Affected("micronutrients", *span) for span in spans)


@pytest.fixture
def find(tmp_path):
    def find(run: LookupRun, day: int = 12, before: Status | None = None, files: dict[str, bytes] = FILES,
             repaired: Repaired = FINE, export: bytes = EXPORT) -> FoodProblems:
        return find_food_problems(connect(tmp_path, export, food=files), repaired, run, before, date(2026, 1, day))

    return find


def status(found: FoodProblems) -> Status:
    """What the next check finds."""
    return Status(UPLOADED, tuple(found.problems), found.failing, found.crashed)


@pytest.fixture
def mornings(find):
    """mornings((day, run), …) → what each of these checks finds, every one with the status of the one before."""
    def mornings(*runs: tuple, files: dict[str, bytes] = ONLY_CORN) -> list[FoodProblems]:
        found, before = [], None
        for day, run, *other_files in runs:
            found.append(find(run, day, before, *other_files or [files]))
            before = status(found[-1])
        return found

    return mornings


def kinds(found: FoodProblems) -> list[str]:
    return [problem.kind for problem in found.problems]


# The texts and the affected days.

def test_without_anything_wrong_there_is_no_problem(find):
    assert find(looked_up(), files=ALL_FOUND) == FoodProblems([], {}, None)


@pytest.mark.parametrize(("key", "advice"), [
    (RECIPES_KEY, "Run `make pull` in the omni-pilot repo, correct the file and run `make push`."),
    (MAPPINGS_KEY, ASK), (FOOD_DB_KEY, ASK)])
def test_an_invalid_food_file(find, key, advice):
    assert find(looked_up(broken=f"{key}: not valid"), files={**FILES, key: b"["}).problems == [Problem(
        f"food_file:{key}", "food_file", True, f"{key} can't be used: {_reason(key)}.", advice,
        f"{key} can't be used, so changes to foods don't count yet", (Affected("micronutrients"),))]


def _reason(key: str) -> str:
    return "the food database is no JSON object" if key == FOOD_DB_KEY else "not valid"


def test_an_invalid_recipe_is_named_by_its_number(find):
    files = {**FILES, RECIPES_KEY: FILES[RECIPES_KEY] + b"third: {foods: []}\n"}
    [problem] = find(looked_up(broken="x"), files=files).problems
    assert problem.text == "custom_foods.yaml can't be used: recipe 3 isn't valid."


def test_a_text_that_the_index_cannot_store_is_in_all_three_files(tmp_path):
    """SQLite's error doesn't tell which file it is from. The lookups didn't notice it, but the catalog is an old one,
    so it can't tell which foods fail."""
    connection = connect(tmp_path, EXPORT, food=FILES)
    reason = "the food files have a text or number that doesn't fit the index"
    connection.execute("UPDATE food_files SET state = 'invalid', reason = ?", (reason,))
    found = find_food_problems(connection, FINE, looked_up(), None, date(2026, 1, 12))
    assert [(one.id, one.text) for one in found.problems] == [
        (f"food_file:{key}", f"{key} can't be used: {reason}.") for key in FOOD_FILES]
    assert found.failing == {}


def test_a_file_that_could_not_be_indexed(find):
    """After the lookup step brought the catalog up to date, the file is in it after all."""
    repaired = replace(FINE, not_indexed=[FailedFile(RECIPES_KEY, "ClientError SlowDown", UPLOADED)])
    [problem] = find(CRASH, repaired=repaired).problems
    assert (problem.kind, problem.text) == ("food_file", "custom_foods.yaml can't be used: ClientError SlowDown.")
    assert find(looked_up(), repaired=repaired).problems == []


def test_a_valid_file_is_not_blamed_for_a_broken_one(find):
    """The run of every food file fails when one of them is broken."""
    repaired = replace(FINE, not_indexed=[
        FailedFile(key, "custom_foods.yaml: not valid", UPLOADED) for key in (RECIPES_KEY, MAPPINGS_KEY)])
    assert [problem.id for problem in find(CRASH, files={**FILES, RECIPES_KEY: b"["}, repaired=repaired).problems] == [
        "food_file:custom_foods.yaml"]


@pytest.mark.parametrize(("gone", "text", "affects"), [
    ([GoneRecipe(2, "salad")], "Recipe 2 in custom_foods.yaml uses a USDA food that no longer exists.", SALAD_DAY),
    ([GoneRecipe(1, "stew")], "Recipe 1 in custom_foods.yaml uses a USDA food that no longer exists.", ()),
    ([GoneRecipe(1, "stew"), GoneRecipe(2, "salad")],
     "Recipes 1 and 2 in custom_foods.yaml use USDA foods that no longer exist.", SALAD_DAY),
    ([GoneRecipe(1, "stew"), GoneRecipe(3, "x"), GoneRecipe(7, "y")],
     "Recipes 1, 3 and 7 in custom_foods.yaml use USDA foods that no longer exist.", ()),
], ids=["one", "never logged", "two", "three"])
def test_a_missing_usda_id(find, gone, text, affects):
    assert find(looked_up(gone=tuple(gone))).problems == [Problem(
        "food_file:custom_foods.yaml", "missing_id", True, text,
        "Ask Claude Code in the omni-pilot repo to find another one.",
        "a recipe uses a USDA food that no longer exists, so its foods aren't counted", on(*affects))]


@pytest.mark.parametrize(("found", "service", "text", "note", "affects"), [
    ({"usda_key": "rejected"}, "usda", "USDA rejects the API key, so new foods can't be looked up.",
     "USDA rejects the API key, so new foods aren't counted", CORN_DAYS + SALAD_DAY),
    ({"usda_key": "missing"}, "usda", "The USDA key is missing, so new foods can't be looked up.",
     "the USDA key is missing, so new foods aren't counted", CORN_DAYS + SALAD_DAY),
    ({"gemini_key": "rejected"}, "gemini", "Gemini rejects the API key, so new foods can't be translated.",
     "Gemini rejects the API key, so new foods aren't counted", TEA_DAY),
    ({"gemini_key": "missing"}, "gemini", "The Gemini key is missing, so new foods can't be translated.",
     "the Gemini key is missing, so new foods aren't counted", TEA_DAY),
], ids=str)
def test_a_key_that_does_not_work(find, found, service, text, note, affects):
    assert find(looked_up(**found)).problems == [
        Problem(f"api_key:{service}", "api_key", True, text, SET_KEYS, note, on(*affects))]


NOTHING_OR_ASK = ("Nothing, if USDA or Gemini has an outage.\n"
                  "Otherwise ask Claude Code in the omni-pilot repo to give them a lookup text or a recipe.")


@pytest.mark.parametrize(("files", "text", "note", "affects"), [
    (ONLY_CORN, "1 food still can't be looked up or translated after 3 mornings or more.",
     "1 food still can't be looked up, so it isn't counted", CORN_DAYS),
    ({**FILES, RECIPES_KEY: b"{}"}, "3 foods still can't be looked up or translated after 3 mornings or more.",
     "3 foods still can't be looked up, so they aren't counted", (("2026-01-02", "2026-01-03"),
                                                                  ("2026-01-05", "2026-01-07"))),
], ids=["one", "three"])
def test_foods_that_keep_failing(mornings, files, text, note, affects):
    *_, last = mornings(*((day, looked_up()) for day in (12, 13, 14)), files=files)
    assert last.problems == [
        Problem("failing_foods", "failing_foods", True, text, NOTHING_OR_ASK, note, on(*affects))]


def test_lookups_that_keep_crashing(mornings):
    *_, last = mornings(*((day, CRASH) for day in (12, 13, 14)), files=FILES)
    assert last.problems == [Problem(
        "lookups", "lookups", True, "The food lookups haven't worked for 3 mornings: ClientError AccessDenied.", ASK,
        "the food lookups don't work at the moment, so new foods aren't counted",
        on(("2026-01-02", "2026-01-03"), ("2026-01-05", "2026-01-07")))]


def test_the_order(mornings):
    """The worst comes first."""
    everything = looked_up(gone=(GoneRecipe(2, "salad"),), gemini_key="missing", usda_key="rejected")
    [found] = mornings((12, everything), files=FILES)
    assert [problem.id for problem in found.problems] == [
        "food_file:custom_foods.yaml", "api_key:usda", "api_key:gemini"]


# When a morning counts.

def test_the_third_morning(mornings):
    first, again, second, third, fourth = mornings(
        *((day, looked_up()) for day in (12, 12, 13, 15, 16)))  # no check ran on the 14th
    assert first.failing == again.failing == {hashed(CORN): Mornings(1, "2026-01-12")}
    assert second.failing == {hashed(CORN): Mornings(2, "2026-01-13")}
    assert third.failing == {hashed(CORN): Mornings(3, "2026-01-15")}
    assert [kinds(found) for found in (first, again, second, third, fourth)] == [
        [], [], [], ["failing_foods"], ["failing_foods"]]


def test_a_food_that_recovers_starts_again(mornings):
    *_, recovered, _, _, last = mornings(
        (12, looked_up()), (13, looked_up()), (14, looked_up(), ALL_FOUND), (15, looked_up()), (16, looked_up()),
        (17, looked_up()))
    assert recovered.failing == {}
    assert last.failing == {hashed(CORN): Mornings(3, "2026-01-17")}
    assert kinds(last) == ["failing_foods"]


def test_another_food_changes_only_the_number(mornings):
    both = food_files({BEANS: {"text": "beans, raw"}, CORN: {"text": "corn, raw"}, SALAD: {"text": "skip"},
                       TEA: {"text": "skip"}})
    days = [(day, looked_up()) for day in (12, 13, 14)] + [(day, looked_up(), both) for day in (15, 16, 17)]
    *_, first, one_more, _, last = [found.problems for found in mornings(*days)]
    assert [problem.id for problem in first + one_more + last] == ["failing_foods"] * 3
    assert [problem.text.partition(" still")[0] for problem in first + one_more + last] == [
        "1 food", "1 food", "2 foods"]


@pytest.mark.parametrize(("cause", "name"), [
    ({"usda_key": "rejected"}, CORN), ({"usda_key": "missing"}, CORN), ({"gemini_key": "rejected"}, TEA),
    ({"gemini_key": "missing"}, TEA),
], ids=str)
def test_foods_that_wait_for_a_key_are_left_out(mornings, cause, name):
    """That morning says nothing about them, so their number stays, and one without a number gets none."""
    first, *_, left_out, last = mornings(
        (12, looked_up(**cause)), (13, looked_up()), (14, looked_up()), (15, looked_up(**cause)), (16, looked_up()),
        files=FILES)
    assert hashed(name) not in first.failing
    assert left_out.failing[hashed(name)] == Mornings(2, "2026-01-14")
    assert last.failing[hashed(name)] == Mornings(3, "2026-01-16")
    assert "failing_foods" in kinds(last)


def test_a_food_whose_ingredient_does_not_exist_starts_again(mornings):
    """USDA answered, so that wasn't a failed lookup. Only outages in a row count, or a flaky USDA would cause an email
    about failing foods every few days, for as long as the recipe isn't corrected."""
    gone, down = looked_up(gone=(GoneRecipe(2, "salad"),)), looked_up(usda_key="unknown", gone_unknown=True)
    flaky = mornings(*((day, down if day % 2 else gone) for day in range(12, 22)), files=FILES)
    assert [found.failing.get(hashed(SALAD)) for found in flaky[-2:]] == [None, Mornings(1, "2026-01-21")]
    *_, last = mornings((12, gone), (13, down), (14, down), (15, down), files=FILES)
    assert last.failing[hashed(SALAD)] == Mornings(3, "2026-01-15")


def test_a_known_cause_leaves_the_other_foods_in(mornings):
    [found] = mornings((12, looked_up(gemini_key="rejected", gone=(GoneRecipe(2, "salad"),))), files=FILES)
    assert found.failing.keys() == {hashed(CORN)}
    [found] = mornings((12, looked_up(usda_key="rejected")), files=FILES)
    assert found.failing.keys() == {hashed(TEA)}


def test_a_key_problem_that_is_only_kept_leaves_foods_out_too(mornings):
    _, kept = mornings((12, looked_up(usda_key="rejected")), (13, looked_up(usda_key="unknown")))
    assert (kinds(kept), kept.failing) == (["api_key"], {})


def test_a_key_that_nobody_knows_about_leaves_no_food_out(mornings):
    [found] = mornings((12, looked_up(usda_key="unknown")))
    assert (kinds(found), found.failing.keys()) == ([], {hashed(CORN)})


def test_a_crash_and_a_broken_file_leave_the_numbers_alone(mornings):
    """After a crash the foods may still fail. A broken file is a cause of its own."""
    days = [(day, looked_up()) for day in (12, 13, 14)]
    *_, before, crashed = mornings(*days, (15, CRASH, ALL_FOUND))
    assert crashed == FoodProblems(before.problems, before.failing, Mornings(1, "2026-01-15"))
    *_, before, broken = mornings(*days, (15, BROKEN))
    assert broken == FoodProblems([], before.failing, None)


def test_crashes_are_counted_like_failing_foods(mornings):
    found = mornings((12, CRASH), (12, CRASH), (13, CRASH), (14, looked_up()), (15, CRASH), (16, CRASH), (19, CRASH))
    assert [one.crashed and one.crashed.count for one in found] == [1, 1, 2, None, 1, 2, 3]
    assert [kinds(one) for one in found] == [[]] * 6 + [["lookups"]]


def test_a_catalog_that_could_not_be_updated_is_a_crash(mornings):
    """The lookups themselves worked, but the catalog doesn't know it."""
    run = looked_up()._replace(error="ClientError SlowDown")
    [found] = mornings((12, run))
    assert found == FoodProblems([], {}, Mornings(1, "2026-01-12"))


def test_a_day_whose_export_lacks_a_column_has_no_failing_food(find):
    """Its foods are never looked up, and the missing column is a problem of its own."""
    export = export_file(foods=[food("2026-01-02", CORN)], rename={"Protein (g)": "Something else"})
    assert find(looked_up(), files=ONLY_CORN, export=export) == FoodProblems([], {}, None)


@pytest.mark.parametrize("state", [{"text": "x", "not_found": True}, {"text": "x", "confidence": "weak", **MATCH},
                                   {"text": "skip"}], ids=["not in USDA", "weak", "skipped"])
def test_foods_that_usda_does_not_have_are_no_problem(mornings, state):
    files = food_files(dict.fromkeys((BEANS, CORN, SALAD, TEA), state))
    assert mornings(*((day, looked_up()) for day in (12, 13, 14)), files=files) == [FoodProblems([], {}, None)] * 3


# A problem closes only when a run shows that it is solved.

@pytest.mark.parametrize(("problem", "cannot_tell"), [
    ({"usda_key": "rejected"}, looked_up(usda_key="unknown")),
    ({"usda_key": "rejected"}, CRASH),
    ({"usda_key": "rejected"}, BROKEN),
    ({"gemini_key": "missing"}, looked_up(gemini_key="unknown")),
    ({"gemini_key": "missing"}, CRASH),
    ({"gemini_key": "missing"}, BROKEN),
    ({"gone": (GoneRecipe(2, "salad"),)}, looked_up(gone_unknown=True)),
    ({"gone": (GoneRecipe(2, "salad"),)}, CRASH),
    ({"gone": (GoneRecipe(2, "salad"),)}, BROKEN),
], ids=str)
def test_what_a_run_cannot_tell_stays_open(find, mornings, problem, cannot_tell):
    before, after = mornings((12, looked_up(**problem)), (13, cannot_tell), files=FILES)
    assert len(before.problems) == 1 and after.problems == before.problems
    assert find(cannot_tell).problems == []


def test_a_key_that_works_again(mornings):
    _, after = mornings((12, looked_up(usda_key="rejected")), (13, looked_up(usda_key=None)))
    assert after == FoodProblems([], {hashed(CORN): Mornings(1, "2026-01-13")}, None)


def test_a_corrected_recipe(mornings):
    _, after = mornings((12, GONE), (13, looked_up()), files=FILES)
    assert after.problems == []


def test_a_key_from_missing_to_rejected_is_the_same_problem(mornings):
    [missing], [rejected] = [found.problems for found in mornings(
        (12, looked_up(gemini_key="missing")), (13, looked_up(gemini_key="rejected")))]
    assert missing.id == rejected.id == "api_key:gemini"
    assert rejected.text.startswith("Gemini rejects the API key")


def test_an_invalid_file_and_a_missing_id_have_one_id(mornings):
    invalid = {**FILES, RECIPES_KEY: b"["}
    broken = looked_up(broken="custom_foods.yaml: not valid")
    found = mornings((12, broken, invalid), (13, GONE, FILES), (14, broken, invalid),
                     (15, looked_up(gone_unknown=True)))
    assert [[(problem.id, problem.kind) for problem in one.problems] for one in found] == [
        [("food_file:custom_foods.yaml", kind)] for kind in ("food_file", "missing_id", "food_file")] + [[]]


def test_nothing_names_a_food(mornings):
    files = {**FILES, MAPPINGS_KEY: b"SECRET: ["}
    found = mornings(
        *((day, GONE) for day in (12, 13, 14)), (15, looked_up(usda_key="rejected", gemini_key="missing")),
        (16, BROKEN, files), *((day, CRASH) for day in (17, 18, 19)), files=FILES)
    assert {kind for one in found for kind in kinds(one)} == {
        "food_file", "missing_id", "api_key", "failing_foods", "lookups"}
    text = "".join(write_status(status(one)).decode() for one in found)
    for private in ("Test ", "salad", "stew", "corn, raw", "7777", "SECRET"):
        assert private not in text
