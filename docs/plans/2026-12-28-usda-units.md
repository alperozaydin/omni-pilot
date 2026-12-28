# Units of USDA's Nutrient Values Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (recommended for this plan) or superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every nutrient value in the food database is in the unit its key names, and a value in an unknown unit is never stored.

**Architecture:** `enricher.py` converts from USDA's `unitName` when it reads an answer, and refuses an answer whose units it doesn't know. EPA and DHA get new keys, so an old entry (grams under `omega3_epa_mg`) can be told from a new one. `enrich_all_foods` converts old entries in both tables before its lookups.

**Tech Stack:** Python 3.14, TinyDB, pytest, moto.

**Spec:** `docs/specs/2026-12-28-usda-units-design.md` (BAR-45, BAR-46). Read it first. Background: `CLAUDE.md`.

## Global Constraints

- `MATCH_VERSION` stays 2 and `SCHEMA_VERSION` stays 5.
- Stored keys are `epa_mg` and `dha_mg`. The reference nutrient stays `omega3_epa_dha_mg`.
- `omega3_epa_mg` and `omega3_dha_mg` always mean grams, and only the conversion of old entries knows them.
- `food_entries.py` imports only the standard library.
- No deploy, no AWS call, no real request to USDA or Gemini, no push, no pull request.
- This repo is public: made-up foods, figures and IDs only.
- Comments and docstrings in the style around them: plain English, only what the code can't say.
- Commit messages: one summary line, no body, no model name.
- Tests: `uv run pytest`, `uv run --group cloud pytest tests_cloud`, `make lint`. All pass before Task 1.

## Review Focus

1. **A nutrient we don't read in an unknown unit** (energy in `KCAL`, vitamin D in `IU` under its own number): the food is used as before (Task 1).
2. **A nutrient without an amount and without a unit:** not measured, no failed lookup (Task 1).
3. **An approved old match:** converted without a request, its review mark and every other field unchanged (Task 2).
4. **A second run over converted entries:** changes and writes nothing (Task 2).
5. **An old entry that is damaged:** doesn't stop the run, and is looked up again as before (Task 2).

---

### Task 1: Read USDA's values in the unit of the key

**Files:**
- Modify: `src/omni_pilot/enricher.py` (`USDA_NUTRIENT_MAP`, `_is_food`, `_is_search_result`, `_is_abridged_food`, `_nutrient_value`, `extract_micros_from_usda`, `_in_search_shape`)
- Modify: `src/omni_pilot/analyzer.py` (`COMBINED_NUTRIENTS`, the `* 1000.0` special case)
- Modify: `CLAUDE.md` (the `enricher.py` entry; the invariant about `omega3_epa_mg`)
- Test: `tests/test_enricher.py`, `tests/test_analyzer.py`, `tests/test_recipe_tool.py`, `tests_cloud/food_services.py`, `tests_cloud/test_micronutrients.py`, `tests_cloud/test_food_lookup.py`

**Interfaces:**
- Produces: `USDA_NUTRIENT_MAP["epa_mg"] == "629"`, `USDA_NUTRIENT_MAP["dha_mg"] == "621"`, the old two keys gone.
- Produces: `UNIT_BY_NUMBER: dict[str, str]` in `enricher.py`: USDA number → `"g"`, `"mg"` or `"mcg"`, from the ending of each key in `USDA_NUTRIENT_MAP`, plus `"g"` for 203, 204 and 205. The test fixtures use it.
- `extract_micros_from_usda(usda_food: dict) -> dict[str, float | None]` keeps its signature. It and `_nutrient_value` read one value the same way.

- [ ] **Step 1: Make the test fixtures send units, as USDA does**

In `_usda_hit` and `_abridged` of `tests/test_enricher.py`, `_usda_food`, the hand-written nutrients of that file, and the hit in `tests/test_recipe_tool.py`, give every nutrient the `unitName` USDA uses (`G`, `MG`, `UG`; `G` for 629 and 621). In `tests_cloud/food_services.py`, `_hits` and `_abridged` send a `unitName` too, and `usda_food` takes EPA and DHA in mg like its other nutrients, but the fake sends them in `G`, divided by 1000. The unusable answers in the two `cannot_be_read` tests keep their one fault: they get a valid unit where the fault is the amount.

Run: `uv run pytest tests/test_enricher.py tests/test_recipe_tool.py && uv run --group cloud pytest tests_cloud`
Expected: PASS for everything that doesn't use the new names yet, since units are still ignored.

- [ ] **Step 2: Write the failing tests**

In `TestExtractMicrosFromUsda`:

```python
    @pytest.mark.parametrize(("number", "value", "unit", "key", "stored"), [
        ("629", 0.69, "G", "epa_mg", 690.0),
        ("621", 1.46, "G", "dha_mg", 1460.0),
        ("619", 0.15, "G", "omega3_ala_g", 0.15),
        ("320", 0.149, "MG", "vitamin_a_mcg", 149.0),
        ("303", 1190.0, "UG", "iron_mg", 1.19),
        ("303", 1.19, "mg", "iron_mg", 1.19),
        ("320", 149.0, "µg", "vitamin_a_mcg", 149.0),
        ("320", 149.0, "μg", "vitamin_a_mcg", 149.0),
        ("320", 149.0, "mcg", "vitamin_a_mcg", 149.0),
    ])
    def test_a_value_is_in_the_unit_of_its_key(self, number, value, unit, key, stored):
        food = {"foodNutrients": [{"nutrientNumber": number, "value": value, "unitName": unit}]}
        assert extract_micros_from_usda(food)[key] == pytest.approx(stored)

    def test_a_value_in_the_unit_of_its_key_is_not_changed(self):
        # No rounding by a conversion that isn't needed: assert == without approx for 1.19 MG iron
```

In `TestUsdaNutrientMap`: `test_every_key_ends_with_a_unit`: `set(UNIT_BY_NUMBER.values()) == {"g", "mg", "mcg"}`, and every number of `USDA_NUTRIENT_MAP` is in it.

Beside the `cannot_be_read` tests, with `UNKNOWN_UNITS = ["IU", "", None, 5, ["G"]]`, plus an iron value without the field:
- `test_an_unknown_unit_in_a_search_is_a_failed_lookup`: iron with the unit in one of two hits → `lookup_failed == {"A"}`, `run.failed == {"A"}`, `db.all() == []`.
- `test_an_unknown_unit_of_an_ingredient_is_a_failed_lookup`: the same for `usda.answers = {11: …}` → `run.failed == {11}`, `usda_foods` empty.
- `test_an_unknown_unit_of_a_macro_is_a_failed_lookup`: number 203 in `KJ`.
- `test_nutrients_we_do_not_read_may_have_any_unit`: 208 in `KCAL`, 324 in `IU`, one without a unit → the food is stored, `run.failed == set()`.
- `test_a_nutrient_without_an_amount_needs_no_unit`: iron with `value: None` and no unit → stored with `iron_mg` `None`, `run.failed == set()`.
- `test_epa_of_an_ingredient_is_stored_in_mg`: `usda.foods = {11: …}` with 629 at 0.69 `G` → `per_100g["epa_mg"] == pytest.approx(690.0)`. It covers `_in_search_shape`, which has to pass the unit on.

In `tests/test_analyzer.py`, replace the gram values by the new keys in mg and keep every expected result: 690.0 and 1460.0 → 2150.0; `epa_mg: 20.0, dha_mg: None`; mozzarella 10.0 and 20.0 → 15.0; Lachs 500.0 and 1000.0 → 1500.0. Rename `test_combined_epa_dha_converts_grams_to_mg` to `test_combined_epa_dha_is_the_sum_in_mg` and correct its comments. In `tests_cloud/test_micronutrients.py`: `"epa_mg": 13, "dha_mg": 21`.

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_enricher.py tests/test_analyzer.py`
Expected: FAIL (`UNIT_BY_NUMBER` can't be imported).

- [ ] **Step 4: Implement**

- Rename the two keys in `USDA_NUTRIENT_MAP` and `COMBINED_NUTRIENTS`. Drop the "in g from USDA" comments and the analyzer's special case (`contribution = sum(component_values)`).
- Convert by the size of each unit in µg as whole numbers (`g` 1_000_000, `mg` 1_000, `ug`, `mcg`, `µg` and `μg` 1), as `value * (from / to)`: the factor is then exactly 1.0 for the same unit and 1000.0 from g to mg. USDA's units are compared in lower case.
- `_is_food` also refuses a food with a nutrient whose number is in `UNIT_BY_NUMBER`, whose amount isn't `None`, and whose `unitName` is no text we know. Its callers pass the name of the number's field (`nutrientNumber` or `number`) beside that of the amount.
- `_in_search_shape` passes `unitName` on.
- `extract_micros_from_usda` and `_nutrient_value` share one function for a nutrient's value. A unit it doesn't know gives `None` there: such an answer is refused before.

- [ ] **Step 5: Run all tests**

Run: `uv run pytest && uv run --group cloud pytest tests_cloud && make lint`
Expected: PASS. `grep -rn "omega3_epa_mg\|omega3_dha_mg" src tests tests_cloud .agents` finds nothing.

- [ ] **Step 6: Update `CLAUDE.md`**

Replace the invariant about `omega3_epa_mg`/`omega3_dha_mg`: a stored value is in the unit its key ends with, converted from `unitName` when the answer is read; a nutrient we read in any unit other than g, mg or µg makes the answer unreadable, so nothing is stored and the food is retried (name the tests). In the list of failed requests that are never cached, add the unknown unit to "has unusable fields".

- [ ] **Step 7: Commit**

```bash
git add -A src tests tests_cloud CLAUDE.md docs
git commit -m "fix: read USDA's values in the unit their key names (BAR-45, BAR-46)"
```

### Task 2: Convert the stored entries

**Files:**
- Modify: `src/omni_pilot/food_entries.py`, `src/omni_pilot/enricher.py` (`enrich_all_foods`), `src/omni_pilot_cloud/food_lookup.py` (`_changes`)
- Modify: `CLAUDE.md`
- Test: `tests/test_food_entries.py`, `tests/test_enricher.py`, `tests_cloud/test_food_lookup.py`

**Interfaces:**
- Consumes: the keys `epa_mg` and `dha_mg` from Task 1.
- Produces: `with_key_units(entry: dict) -> dict` in `food_entries.py`: the match or ingredient with `omega3_epa_mg` and `omega3_dha_mg` (grams) replaced by `epa_mg` and `dha_mg` (times 1000, `None` stays `None`). It never changes the entry it gets, and returns that same object when it has no old key or its `per_100g` isn't usable (`_are_figures`). When an entry has the old and the new key, the new one's value stays.

- [ ] **Step 1: Write the failing tests**

`tests/test_food_entries.py`:
- `test_old_epa_and_dha_are_converted_from_grams`: `{"omega3_epa_mg": 0.69, "omega3_dha_mg": None, "iron_mg": 1.0}` → `{"epa_mg": approx(690.0), "dha_mg": None, "iron_mg": 1.0}`; every other field of the entry is equal, and the given entry is unchanged.
- `test_nothing_to_convert_gives_the_same_entry`: `is` for a converted entry, a not-found record without `per_100g`, `per_100g: None`, `per_100g: []` and `per_100g: {"omega3_epa_mg": "x"}`.
- `test_a_new_value_wins_over_an_old_one`: `{"omega3_epa_mg": 0.5, "epa_mg": 7.0}` → `{"epa_mg": 7.0}`.

`tests/test_enricher.py`, class `TestOldUnits` with the fixtures `usda`, `db`, `run`:
- `test_every_stored_entry_is_converted_without_a_request`: an approved match, a match of a food that isn't in `food_names`, a not-found record and an ingredient in `usda_foods`. After `enrich_all_foods`: `usda.sent == []`; each entry equals its old self except for the two keys in `per_100g` (so `reviewed_fdc_id`, `last_updated` and `match_version` stay); `result["profiles"]["A"]["epa_mg"] == approx(690.0)`.
- `test_converted_entries_are_not_written_again`: after a first run, spy on the storage's `write` (`mocker.spy(db.storage, "write")`); a second run writes nothing.
- `test_a_damaged_old_entry_is_looked_up_again`: `per_100g: {"omega3_epa_mg": "x"}` → no error, `usda.sent` has the food's lookup text.

`tests_cloud/test_food_lookup.py`:
- `test_old_units_are_converted_and_saved`: a stored match and an ingredient, both rewritten in S3 to the old keys. `look_up_foods(store, KEYS, "model") == LookedUp(0, {}, None, None, saved=True)`, `services.requests == []`, the database in S3 has only the new keys with the values in mg, and a second call has `saved=False`.

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/test_food_entries.py tests/test_enricher.py && uv run --group cloud pytest tests_cloud/test_food_lookup.py`
Expected: FAIL (`with_key_units` can't be imported).

- [ ] **Step 3: Implement**

- `with_key_units` as above.
- `_convert_old_units(db: TinyDB) -> None` in `enricher.py`, called by `enrich_all_foods` before `fetch_missing_ingredients`. For the main table and `usda_foods`, one `table.update` with a function and a condition, and only when an entry needs it: TinyDB writes the whole file with every update, and there are hundreds of entries.
- `_changes` compares each entry with `with_key_units` of its old version, so that a conversion counts neither as `matched` nor as `ingredients`, and filled-in retinol still counts as `retinol`.

- [ ] **Step 4: Run all tests**

Run: `make test && make test-cloud && make lint`
Expected: PASS.

- [ ] **Step 5: Update `CLAUDE.md`**

In the invariant from Task 1, add: old entries have EPA and DHA in grams as `omega3_epa_mg` and `omega3_dha_mg`; `enrich_all_foods` converts all of them first, without asking USDA (name the tests), and until then the analysis has no value for them. In the `food_entries.py` entry, mention `with_key_units`. In the invariant about `usda_foods`, "An entry changes only when …" also names this conversion.

- [ ] **Step 6: Commit**

```bash
git add -A src tests tests_cloud CLAUDE.md
git commit -m "fix: convert stored EPA and DHA from grams to mg (BAR-45)"
```
