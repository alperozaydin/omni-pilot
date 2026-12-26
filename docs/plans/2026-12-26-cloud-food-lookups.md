# Cloud Food Lookups Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Behind a switch that stays off, the `ingest` function translates and matches new and changed foods itself and saves the results to the food files (BAR-191).

**Architecture:** The app's own loop (`translator.resolve_and_sync_mappings`, then `enricher.enrich_all_foods`) gets the new rules directly, without settings. A new cloud module `food_lookup.py` runs that loop on a temporary copy of the food files, merges the result with `merge_food_db` and saves it. The handler runs it at most once per event, after the event's files are indexed, and then the Food Catalog is worked out again.

**Tech Stack:** Python 3.14, requests, tenacity, TinyDB, sqlite3, boto3, AWS CDK, pytest, moto.

**Spec:** `docs/specs/2026-12-26-cloud-food-lookups-design.md`

## Global Constraints

- `MICRONUTRIENTS_SWITCHED_ON` stays `False`. With the switch off, no key is read, no request is sent and no food file is written.
- The function writes only `food_db.json` and `food_mappings.yaml` of the food files, always conditionally, never `custom_foods.yaml`.
- No name of a food or a recipe, no lookup text and no key in a log line, an error or an email. Errors are raised outside of `except` blocks.
- `omni_pilot` never imports `omni_pilot_cloud`.
- `recipe_tool.py` (in `.agents/skills/`) doesn't change, and every name it imports from the app keeps its signature.
- `analyze` still runs. It follows the new rules too, and its tests are changed where a rule changed.
- The index tables and `SCHEMA_VERSION` don't change. The server's package doesn't change.
- No test calls AWS, USDA or Gemini.
- This repo is public: only made-up foods, figures, accounts and keys in code, tests and docs.
- No deploy, no real AWS call, no push, no pull request, no change in Linear.
- Commits: one summary line, conventional prefix, ending in `(BAR-191)`, plus the attribution lines your session asks for.
- Tests: `uv run pytest` for the app, `uv run --group cloud pytest tests_cloud` for the cloud, `uv run --group infra pytest infra/tests` for the stacks, `uv run ruff check .` before each commit.

## Review Focus

- USDA answers 200 with a body that is no JSON (a maintenance page): a failed lookup, no crash (Task 1).
- Gemini gives `null` or a number for one food: only this food stays untranslated (Task 2).
- `food_mappings.yaml` has an empty `mappings:` or a number as a food's name: no crash, and the database stays readable (Task 2).
- S3 has no `food_db.json` or `food_mappings.yaml` yet: both are created, only if still absent (Task 5).
- A key pasted with a line break at its end is stored without it, and one with a space inside is refused (Task 8).

## Files

| File | Responsibility |
| -- | -- |
| `src/omni_pilot/food_entries.py` (new) | What makes a database entry usable or approved. Standard library only |
| `src/omni_pilot/enricher.py` | USDA requests, `UsdaRun`, matching, ingredients |
| `src/omni_pilot/translator.py` | Gemini in groups, lookup texts |
| `src/omni_pilot_cloud/food_lookup.py` (new) | The lookup step: keys, loop, merge, save, counts |
| `src/omni_pilot_cloud/indexer.py`, `jobs.py`, `handler.py` | Refreshing the catalog, running and logging the step, deciding when |
| `src/omni_pilot_cloud/api_keys.py` (new) | `make set-api-keys` |
| `infra/` | Switch, model, rights, package |

---

### Task 1: USDA requests say why they failed, and stop

**Files:**
- Modify: `src/omni_pilot/enricher.py`
- Test: `tests/test_enricher.py`

**Interfaces:**
- Produces, in `enricher.py`:
  - `class UsdaRun`, the USDA requests of one run:
    - `__init__(self, stopped: Stop | None = None)`, with `Stop = Literal["no_key", "key_refused", "rate_limited", "failures"]`
    - `stopped: Stop | None`, `failed: set[str | int]` (food names and USDA IDs whose last lookup failed), `gone: set[int]` (IDs USDA doesn't have; Task 4 fills it)
    - `lookup(self, *labels: str | int) -> ContextManager[None]`: one food or one group of ingredients. At its end the labels are added to or removed from `failed`, and the count of failures in a row is updated.
  - `USDA_FAILURES_IN_A_ROW = 3`
  - A last parameter `run: UsdaRun | None = None` on `_usda_get`, `search_usda`, `get_food_candidates`, `fetch_usda_food_or_miss`, `fetch_usda_food`, `fill_retinol`, `get_usda_food`, `_with_retinol`, `get_food_match` and `enrich_all_foods`. Without it, a function behaves as today, except for the wait after a 429. `enrich_all_foods` makes its own `UsdaRun()` when it gets none.

What one lookup does to the run:

| Requests in it | `failed` | Failures in a row | `stopped` |
| -- | -- | -- | -- |
| None (answered from the database) | removed | unchanged | – |
| All answered. A 404 of `/food/{id}` is an answer | removed | 0 | – |
| Timeout, no connection, 5xx, or no JSON | added | +1, once per lookup | `failures` at 3 |
| 429 | added | – | `rate_limited`, at once |
| 401 or 403 | added | – | `key_refused`, at once |
| Another 4xx | added | unchanged | – |
| Not sent, because the run has stopped | added | – | – |

- [ ] **Step 1: Write the failing tests** in a new class `TestUsdaRun`. They fake `enricher._SESSION.get` with a response per search text.

```python
def test_three_failures_in_a_row_stop_the_run(self, usda, db):          # every search: 500
    result = enrich_all_foods(list("ABCDE"), TEXTS, {}, db, "key", run=run)
    assert (run.stopped, run.failed, len(usda.sent)) == ("failures", set("ABCDE"), 3)
    assert result["lookup_failed"] == set("ABCDE")

def test_a_lookup_that_worked_starts_the_count_again(...)               # 500, 500, ok, 500, 500
    assert (run.stopped, run.failed) == (None, {"A", "B", "D", "E"})

def test_an_answer_from_the_database_does_not_reset_the_count(...)      # 500, 500, cached, 500
    assert run.stopped == "failures"

@pytest.mark.parametrize(("status", "stopped"), [(429, "rate_limited"), (401, "key_refused"), (403, "key_refused")])
def test_a_limit_or_a_refused_key_stops_at_once(...)
    assert (run.stopped, len(usda.sent), run.failed) == (stopped, 1, set("ABCDE"))

def test_refused_lookup_texts_do_not_block_the_foods_after_them(...)    # A, B, C: 400, then ok
    assert (run.stopped, run.failed) == (None, {"A", "B", "C"})
    assert set(result["profiles"]) == {"D", "E"}

def test_a_match_from_one_of_two_searches_counts_as_failed(...)         # full text ok, head words 500
    assert result["profiles"].keys() == {"A"} and run.failed == {"A"}

def test_retinol_that_could_not_be_filled_counts_as_failed(...)
def test_an_answer_that_is_no_json_is_a_failed_lookup(...)              # 200, json() raises requests.JSONDecodeError
    assert (result["lookup_failed"], run.failed) == ({"A"}, {"A"})

def test_a_stopped_run_sends_nothing(...)                               # UsdaRun(stopped="no_key")
    assert (usda.sent, run.failed) == ([], {"A"})
```

- [ ] **Step 2: Run them, expect failures:** `uv run pytest tests/test_enricher.py -k UsdaRun -v`, `ImportError: UsdaRun`.
- [ ] **Step 3: Implement.** `_usda_get` asks the run before sending and tells it the outcome after. For a stopped run it raises a `requests.RequestException`, which the callers already turn into their "failed" answer. `resp.json()` moves inside the `try` of `search_usda` and `fetch_usda_food_or_miss`.
- [ ] **Step 4: Remove the 5-second wait and the second try after a 429,** for all callers, and `import time`. Change `test_rate_limit_is_retried_once` to `test_rate_limit_is_not_retried` (`call_count == 1`, answer `None`), and expect one call in `test_429_after_retry_is_rate_limited`.
- [ ] **Step 5: Run** `uv run pytest`, expect PASS.
- [ ] **Step 6: Commit** `feat: stop asking USDA after a limit, a refused key or 3 failures (BAR-191)`

---

### Task 2: Gemini in groups, and never a German name in USDA

**Files:**
- Modify: `src/omni_pilot/translator.py`, `src/omni_pilot/config.py` (`load_food_mappings`), `src/omni_pilot/cli.py` (`cmd_analyze`)
- Create: `src/omni_pilot/food_entries.py`
- Test: `tests/test_translator.py`, `tests/test_cli.py`, `tests/test_config.py`, `tests/test_food_entries.py`

**Interfaces:**
- Produces:
  - `food_entries.is_approved(entry: dict) -> bool`: `reviewed_fdc_id` is not `None` and equals `usda_fdc_id`.
  - `translator.GEMINI_GROUP = 25`
  - `resolve_and_sync_mappings(foods, db_path, mappings_path, settings) -> tuple[dict[str, str], set[str]]`, as today. The set now holds every food of `foods` that has no lookup text after the run, whatever the reason, except those of the next line.
  - A food without a lookup text whose database entry `is_approved` and has the food's own name as `usda_query` is neither sent to Gemini nor in the set.

- [ ] **Step 1: Write the failing tests**

```python
def test_gemini_gets_at_most_25_foods_at_once(...)          # 60 foods
    assert [len(call.args[0]) for call in translate.call_args_list] == [25, 25, 10]

def test_a_bad_answer_costs_only_its_own_group(...)         # the 2nd of 3 groups: one answer too few
    assert untranslated == set(foods[25:50])

@pytest.mark.parametrize("error", [requests.ConnectionError(), requests.Timeout(), requests.HTTPError("403")])
def test_a_failed_request_ends_the_translating_and_keeps_what_worked(...)   # the 2nd of 3 groups raises
    assert translate.call_count == 2 and untranslated == set(foods[25:])
    assert stored_mappings(db_path, mappings_path).keys() == set(foods[:25])

@pytest.mark.parametrize("answer", [None, 7, ["beans"], "", "ERROR"])
def test_an_answer_that_is_no_text_leaves_only_this_food_untranslated(...)
@pytest.mark.parametrize("answer", [None, {"a": "b"}, "beans"])
def test_an_answer_that_is_no_list_leaves_the_group_untranslated(...)
def test_a_skip_of_gemini_is_stored_as_skip(...)            # "Skip " → "skip"

def test_without_a_key_every_new_food_is_untranslated(...)  # settings {}
    assert untranslated == {"Unknown Food"} and capsys.readouterr().out == ""

def test_a_match_approved_under_its_own_name_is_not_translated(...)
    assert (translate.call_count, untranslated) == (0, set())

def test_an_empty_mappings_file_and_a_number_as_a_name(...)
    # "mappings:\n" loads as {}. {"mappings": {123: "beans", "Test Tea": "tea"}} stores only Test Tea, and
    # food_db_merge.read_entries accepts the database afterwards.
def test_a_stored_text_that_is_no_text_counts_as_none(...)  # {"german": "A", "english": 5} and None
```

- [ ] **Step 2: Run them, expect failures:** `uv run pytest tests/test_translator.py -v`
- [ ] **Step 3: Implement.** A `requests.RequestException` from `translate_new_foods` ends the translating; a `ValueError`, `KeyError`, `IndexError` or `TypeError` costs the group. Texts go through `normalise_query`. Texts of one group are stored before the next request. Close the database with `with`. Remove every `print`.
- [ ] **Step 4: `cmd_analyze` prints instead** how many new foods were translated, and for untranslated foods without a key the hint `To set a food's lookup text: make update-mapping FOOD="..." QUERY="..."`. Replace `test_resolve_and_sync_mappings_missing_key_graceful` with the new test and one in `test_cli.py` for the hint.
- [ ] **Step 5: Run** `uv run pytest`, expect PASS.
- [ ] **Step 6: Commit** `feat: translate foods in groups and never search a German name (BAR-191)`

---

### Task 3: Approved matches stay, damaged ones are looked up again

**Files:**
- Modify: `src/omni_pilot/food_entries.py`, `src/omni_pilot/enricher.py`, `src/omni_pilot/cli.py`, `src/omni_pilot_cloud/food_catalog.py`
- Test: `tests/test_food_entries.py`, `tests/test_enricher.py`, `tests/test_cli.py`, `tests_cloud/test_micronutrients.py`

**Interfaces:**
- Consumes: `is_approved` (Task 2), `UsdaRun` (Task 1).
- Produces:
  - `food_entries.is_usable_match(entry: dict) -> bool` and `is_usable_ingredient(entry: dict) -> bool`: exactly the conditions under which `food_catalog._match` and `_ingredient` return something today. `food_catalog.py` uses them instead of its own checks, and its tests pass unchanged.
  - `enrich_all_foods(food_names, mappings, logged_macros, db, api_key, custom_foods=None, weight_unknown=None, run=None)`: the parameter `untranslated` is gone. A food without a mapping goes into `result["untranslated"]`, unless its approved match was found by its own name.

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("old", [{"match_version": 0}, {"matched_by": "proportions"}, {"confidence": "weak"}])
def test_an_approved_match_is_never_picked_again(...)       # the entry has reviewed_fdc_id == usda_fdc_id
    assert match["usda_name"] == "Old match" and searches == [] and count_outdated_matches(...) == 0

def test_a_mark_for_another_match_does_not_protect(...)     # reviewed_fdc_id 1, usda_fdc_id 2, match_version 0 → searched
def test_a_new_lookup_text_replaces_an_approved_match(...)  # the marks are gone
def test_retinol_is_filled_into_an_approved_match(...)      # no search, reviewed_fdc_id still there

def test_a_food_found_later_keeps_the_marks_of_its_not_found_record(...)
    # an expired not-found record with deferred_query and deferred_reason, now found
    assert (entry["deferred_query"], entry["deferred_reason"]) == ("beans", "impossible")
    assert "not_found" not in entry and entry["usda_fdc_id"] == 501

@pytest.mark.parametrize("damage", [{"per_100g": None}, {"per_100g": {"iron_mg": "x"}}, {"usda_macros": 5}])
def test_a_damaged_match_is_looked_up_again(...)            # found → replaced; request failed → "lookup_failed"
def test_a_match_version_that_is_no_number_is_an_old_one(...)   # "x" and None: picked again, kept if that fails
def test_a_damaged_ingredient_is_fetched_again(...)

def test_a_food_without_a_lookup_text_is_never_searched(...)
    assert (result["untranslated"], searches) == ({"Test Beans"}, [])
```

- [ ] **Step 2: Run them, expect failures.**
- [ ] **Step 3: Implement.** The kept marks are `food_db_merge.PERSON_MARKS`. A damaged match is no fallback when the new lookup fails.
- [ ] **Step 4: Change the callers and older tests** that pass `untranslated=` or rely on a search by the food's own name (`test_unmapped_food_gemini_was_not_asked_about_is_searched_as_is` goes). `test_the_same_figures_as_the_app` still has to compare every state; for an unapproved match under its own name the app now says untranslated while the Food Catalog keeps it, so its food needs a lookup text. `food_catalog._catalog_row` keeps its rules.
- [ ] **Step 5: Run** `uv run pytest` and `uv run --group cloud pytest tests_cloud`, expect PASS.
- [ ] **Step 6: Commit** `feat: never pick an approved match again (BAR-191)`

---

### Task 4: Recipe ingredients in groups of 20

**Files:**
- Modify: `src/omni_pilot/enricher.py`
- Test: `tests/test_enricher.py`, `tests/test_custom_foods_integration.py`

**Interfaces:**
- Consumes: `UsdaRun`, `is_usable_ingredient`.
- Produces:
  - `USDA_FOODS_URL = "https://api.nal.usda.gov/fdc/v1/foods"`, `USDA_GROUP = 20`
  - `fetch_missing_ingredients(custom_foods: CustomFoods, db: TinyDB, api_key: str, run: UsdaRun) -> None`: stores every ingredient of every recipe that the `usda_foods` table lacks or has damaged. `enrich_all_foods` calls it first and then takes ingredients only from the table, still filling in missing retinol (each a `run.lookup` of its own); a missing ingredient makes the recipe's foods `lookup_failed`.

The request is a `POST` with the JSON body `{"fdcIds": [11, 12], "format": "abridged"}`, the key in `X-Api-Key` and `USDA_TIMEOUT`. The answer is a list of foods in the form of the abridged `/food/{id}` answer, without the IDs USDA doesn't know. A 404 counts as an empty list.

- [ ] **Step 1: Write the failing tests**

```python
def test_ingredients_are_fetched_20_at_a_time(...)          # 45 missing IDs over 3 recipes, 5 more in the table
    assert [len(ids) for ids in usda.groups] == [20, 20, 5] and usda.single == []

def test_an_id_the_group_leaves_out_is_asked_for_alone(...) # 11 and 12 asked, 12 left out but known
    assert usda.single == [12] and stored(db) == {11, 12} and run.failed == set()

def test_an_id_usda_does_not_have(...)                      # 12: 404
    assert (run.gone, run.failed, run.stopped) == ({12}, set(), None)
    assert result["lookup_failed"] == {"Test Salad"}

def test_a_failed_group_counts_as_one_failure(...)          # 45 IDs, every POST 500
    assert (run.stopped, len(usda.groups), len(run.failed)) == ("failures", 3, 45)

def test_a_group_and_a_single_request_store_the_same(...)   # the two entries are equal
def test_nothing_missing_sends_no_request(...)
```

- [ ] **Step 2: Run them, expect failures.**
- [ ] **Step 3: Implement.** Share the conversion of an abridged food with `fetch_usda_food_or_miss`. IDs are asked for in ascending order.
- [ ] **Step 4: Give `FakeUsda` in `test_custom_foods_integration.py` the `POST`** and change the older tests that expect one request per ingredient.
- [ ] **Step 5: Run** `uv run pytest`, expect PASS.
- [ ] **Step 6: Commit** `feat: fetch recipe ingredients 20 at a time (BAR-191)`

---

### Task 5: The lookup step

**Files:**
- Create: `src/omni_pilot_cloud/food_lookup.py`, `tests_cloud/test_food_lookup.py`, `tests_cloud/food_services.py`
- Modify: `src/omni_pilot_cloud/__init__.py`, `src/omni_pilot_cloud/indexer.py`, `tests_cloud/conftest.py`, `pyproject.toml`, `uv.lock`

**Interfaces:**
- Consumes: Tasks 1 to 4, `merge_food_db`, `read_food_files`, `Store`, `indexer.reading`, `indexer._refresh_foods`.
- Produces:
  - In `__init__.py`: `USDA_KEY_PARAMETER = "/omni-pilot/secrets/usda_api_key"`, `GEMINI_KEY_PARAMETER = "/omni-pilot/secrets/gemini_api_key"`, `GEMINI_MODEL_SETTING = "GEMINI_MODEL"`. Its comments that nothing here writes the food files change.
  - In `food_lookup.py`:
    - `WRITTEN_BY_US = {"written-by": FUNCTION_NAME}`, the metadata of both files when the function writes them
    - `class Keys(NamedTuple): usda: str | None; gemini: str | None`
    - `class Lookups`: `__init__(self, ssm, gemini_model: str)`, `gemini_model`, `keys(self) -> Keys` (one `get_parameters` call with decryption; a missing or empty one is `None`)
    - `class LookedUp(NamedTuple): failed: int; counts: dict[str, int]; stopped: str | None; broken: str | None`. `counts` has only keys above zero of `translated`, `matched`, `not_in_usda`, `ingredients`, `retinol`, `gone`, `kept`. `broken` is `FoodFiles.error`.
    - `look_up_foods(store: Store, keys: Keys, gemini_model: str) -> LookedUp`
  - `indexer.refresh_catalog(store: Store) -> None`: `_refresh_foods` on the stored index, saved only if something changed. Without a usable index it builds it.
  - In `tests_cloud/food_services.py`, the only fake for USDA and Gemini, and the fixture `services` in `conftest.py`, which puts it in place of `requests.adapters.HTTPAdapter.send`:
    - `texts: dict[str, str]` (food → Gemini's answer), `foods: dict[int, dict]` (USDA ID → food, made with `usda_food(description, protein=0, fat=0, carbs=0, **nutrients)`, nutrients by our keys)
    - `usda: int | str = 200` and `gemini: int | str = 200`: another status, `"timeout"` or `"unreachable"` for every request; `statuses: dict[str, int]` for one search text; `left_out: set[int]` for groups
    - `requests: list[tuple[str, object]]`: `("gemini", [food, …])`, `("search", text)`, `("foods", [id, …])`, `("food", id)`; `keys: set[str]`, the keys it was sent; `on_request: Callable[[], None] | None`
    - A search finds every food whose description begins with the first word of the text. An unknown address raises `AssertionError`.

How the step works; the tests below don't determine it:

```python
usda = UsdaRun(stopped=None if keys.usda else "no_key")
for _ in range(MAX_ATTEMPTS):  # archiver.MAX_ATTEMPTS, 4
    found = {key: store.get(key) for key in FOOD_FILES}
    files = read_food_files(...)
    if files.error: return LookedUp(..., broken=files.error)
    theirs = body of the database, or b"{}"
    start = theirs if mine is None else merge_food_db(base, mine, theirs, winner="theirs").body  # its `lost` is `kept`
    # write `start` and the mappings to a temporary folder, run resolve_and_sync_mappings and enrich_all_foods there
    # if a food stayed untranslated, the next attempt gets no Gemini key: a stopped run stays stopped
    base, mine = theirs, body of the temporary database, or b"{}" when it is empty
    try:
        # merge_food_db(theirs, mine, theirs, winner="theirs").body, put when it isn't `theirs`, then add to `counts`
        # then the temporary mappings file, put when its bytes changed
        # both with if_match, or if_absent when S3 had none, and WRITTEN_BY_US
    except WriteConflict: continue
    return LookedUp(...)
raise WriteConflict("the food files in S3 kept changing")  # outside of the except block
```

- `failed` is the number of names in `usda.failed` and of foods still untranslated.
- `counts` compares `theirs` with what was saved: a new text is `translated`, a changed match is `matched`, or `not_in_usda`, or `retinol` when only the key `retinol_mcg` was added; the same for `ingredients`.
- The logged entries come from `food_log_entries`, joined with `food_log_days` and `macrofactor_exports`, `WHERE food_log_complete`. Empty numbers count as 0. Foods are looked up in the order of their names.

- [ ] **Step 1: Add** `requests>=2.31.0`, `tenacity>=9.1.4` and `tinydb>=4.8.0` to the group `ingest` in `pyproject.toml`, and run `uv lock`.
- [ ] **Step 2: Write the fake and the failing tests**

```python
def test_a_new_food_is_translated_matched_and_saved(store, services)
    assert look_up_foods(store, KEYS, "model") == LookedUp(0, {"translated": 1, "matched": 1}, None, None)
    assert database(store).matches["Test Beans"]["usda_fdc_id"] == 501
    assert mappings(store) == {"Test Beans": "beans, raw"}

def test_all_logged_entries_count(...)
    # two exports: one meal with a placeholder weight, one with a real weight → matched_by == "per_100g"
def test_a_day_whose_export_lacks_a_column_changes_no_match(...)
    # the same food on a complete and an incomplete day → the match and distance of the complete day alone;
    # a food only on the incomplete day → no request
def test_nothing_to_do_writes_nothing(...)          # run twice
    assert versions(store, FOOD_DB_KEY) == 1 and services.requests == []
def test_missing_files_are_created(...)             # neither database nor mappings in S3
def test_a_broken_file_stops_before_any_request(...)  # each of the three files
def test_only_what_changed_is_written(...)          # a match without retinol → food_mappings.yaml keeps 1 version

def test_what_worked_is_saved_when_usda_stops(...)  # the 2nd food: 429
def test_without_a_usda_key(...)                    # nothing to look up: failed == 0; a new food: failed == 1
def test_without_a_gemini_key(...)                  # untranslated, no search, and a food with a text is still matched

@pytest.mark.parametrize("edit", ["approve", "defer", "set the text", "remove the match"])
def test_a_persons_change_of_the_same_food_wins(...)     # pushed between reading and writing, by services.on_request
def test_a_change_to_another_food_is_kept_too(...)
def test_a_lookup_text_set_meanwhile_is_looked_up_in_the_same_run(...)
    # and foods finished in the first attempt aren't requested again
def test_a_recipe_added_meanwhile_counts(...)
def test_a_conflict_on_the_mappings_after_the_database_was_saved(...)
def test_four_conflicts_in_a_row(...)               # WriteConflict; S3 has the person's last version
def test_a_stopped_run_stays_stopped_after_a_conflict(...)

def test_the_recipes_are_never_written(...)
def test_push_works_after_the_cloud_found_a_deferred_food(...)
    # sync.pull, look_up_foods, then a local approval of another food and sync.push: no refusal, both are in S3
def test_the_keys_are_read_from_ssm(ssm)            # both, one missing, one empty
```

- [ ] **Step 3: Run them, expect failures:** `uv run --group cloud pytest tests_cloud/test_food_lookup.py -v`
- [ ] **Step 4: Implement** `food_lookup.py` and `refresh_catalog`.
- [ ] **Step 5: Run** the cloud tests, expect PASS.
- [ ] **Step 6: Commit** `feat: look up foods in the cloud and merge the results (BAR-191)`

---

### Task 6: When the step runs, and what it logs

**Files:**
- Modify: `src/omni_pilot_cloud/handler.py`, `src/omni_pilot_cloud/jobs.py`, `src/omni_pilot_cloud/store.py`, `tests_cloud/helpers.py`
- Test: `tests_cloud/test_handler.py`, `tests_cloud/test_food_lookup.py`, `tests_cloud/test_integration.py`, `tests_cloud/test_store.py`

**Interfaces:**
- Consumes: `Lookups`, `look_up_foods`, `WRITTEN_BY_US`, `refresh_catalog`.
- Produces:
  - `Store.head(key: str, version_id: str | None = None) -> StoredObject | None`
  - `jobs.starts_lookups(store: Store, key: str, version_id: str | None) -> bool`: `True` for a file in `EXPORTS_PREFIX`, for `RECIPES_KEY`, and for `MAPPINGS_KEY` unless the event's version has the metadata `WRITTEN_BY_US`. A version that is gone, or an error of S3, gives `True`.
  - `jobs.run_lookups(store: Store, lookups: Lookups) -> str | None`: runs the step, refreshes the catalog, logs one line, raises nothing. Returns why the run has to fail: `"3 lookups failed"`, or `"the lookups failed: …"` with what `describe` allows. `None` when all is well and for a broken food file.
  - `handler.run(event, store, topic=None, now=None, lookups: Lookups | None = None)`: `None` is the switch turned off. `handler.handler` makes it from the environment, only when `MICRONUTRIENTS_SETTING` is `on`.
  - `helpers.deliver(store, lookups=None)`.

The handler runs the step once, after all files of the event, when at least one file that `starts_lookups` was neither `failed` nor `ignored`. Then it raises one `IngestError` for failed files, failed lookups or both. The log line has `job="lookup"`, the `outcome` (`failed`, `stopped` for a broken food file with its reason as `error`, `saved`, or `unchanged`), `failed`, `stopped` and the counts.

- [ ] **Step 1: Write the failing tests** for cases 1 to 7, 13 and 14 of BAR-185, through `run` and `deliver`

```python
def test_a_shared_export_is_enough(...)                     # case 1, with ask_micronutrients
    assert not_counted(answer) is None and shown(answer)[0] == "25 mg"
def test_calories_arrive_during_an_outage_and_the_retry_completes_the_figures(...)   # case 2
    with pytest.raises(IngestError, match="lookups failed"): run(event, store, lookups=lookups)
    assert calories(store) == {"2026-01-05": 2000}
    services.usda = 200; run(event, store, lookups=lookups)  # the same event: the export is "unchanged"
    assert catalog(store) == {"Test Beans": "usda"}
def test_a_limit_keeps_what_worked(...)                     # case 3
def test_a_changed_recipe_or_text_needs_no_export(...)      # case 4
def test_the_functions_own_write_starts_no_lookup(...)      # case 5: requests of `deliver` == those of one step
def test_the_retry_of_a_persons_change_after_an_own_write(...)
    # the person's food_mappings.yaml: one food works (own write), one fails. The own write's event sends nothing,
    # the person's event again asks for the failed food
def test_a_newer_match_version_leaves_approved_matches_alone(...)   # case 7, MATCH_VERSION patched
def test_with_the_switch_off(...)                           # case 14: handler() with the variable off and absent
    assert services.requests == [] and no SSM call and versions of the food files unchanged

def test_several_files_of_one_event_cause_one_step(...)     # 3 exports, one "lookup" line
def test_what_starts_no_lookups(...)                        # an upload, a workout, a config file, the check, a rebuild
def test_a_broken_recipe_file(...)                          # its own event fails; an export's event doesn't, "stopped"
def test_a_run_with_nothing_to_do_writes_nothing(...)       # also not the index
def test_the_line_of_a_step(...)
    assert without_duration(line) == {"job": "lookup", "outcome": "saved", "translated": 1, "matched": 1}

def test_no_name_text_or_key_is_logged(...)                 # case 13, through handler.handler
    # foods, recipe, texts and keys contain SECRET; USDA 500, 400, timeout and no JSON, Gemini 403 and a bad answer,
    # and a crash inside enrich_all_foods. stdout, stderr, the raised error and its __cause__/__context__ are checked
```

- [ ] **Step 2: Run them, expect failures.**
- [ ] **Step 3: Implement.** `handler.handler` calls `logging.disable(logging.CRITICAL)` before the job. A fixture in `conftest.py` calls `logging.disable(logging.NOTSET)` after every test. The tests that nothing is looked up and no food file is written stay as they are.
- [ ] **Step 4: Run** the cloud tests, expect PASS.
- [ ] **Step 5: Commit** `feat: look up foods after an export, a recipe or a lookup text (BAR-191)`

---

### Task 7: Switch, rights and package

**Files:**
- Modify: `infra/app.py`, `infra/omni_pilot_infra/ingest_stack.py`, `infra/build.sh`
- Test: `infra/tests/test_ingest_stack.py`, `infra/tests/test_server_stack.py`, `infra/tests/test_build.py`

**Interfaces:**
- Consumes: the names of Task 5 in `omni_pilot_cloud/__init__.py`.
- Produces: `OmniPilotIngestStack(..., micronutrients_switched_on: bool, gemini_model: str)`; in `app.py` `GEMINI_MODEL = "gemini-3.1-flash-lite"`. The comment at `MICRONUTRIENTS_SWITCHED_ON` says that it covers the tool and the lookups.

- [ ] **Step 1: Write the failing tests**

```python
settings = {"BUCKET": …, "TOPIC_ARN": …, "MICRONUTRIENTS": "off", "GEMINI_MODEL": "test-model"}  # test_function
def test_the_switch_changes_only_its_variable(...)   # like the one in test_server_stack.py
# test_role_reads_and_writes_only_what_it_needs:
"s3:PutObject": objects of ("archive/*", "exports/*", "index/*", "food_db.json", "food_mappings.yaml"),
"ssm:GetParameters": the ARNs of parameter/omni-pilot/secrets/usda_api_key and …/gemini_api_key
# test_the_switch_is_off: app.py passes the switch to both stacks, and GEMINI_MODEL is the line above
```

- [ ] **Step 2: Run them, expect failures:** `uv run --group infra pytest infra/tests -v`
- [ ] **Step 3: Implement.** In `build.sh`, `ingest` gains the app's `config`, `enricher`, `food_entries`, `parser` and `translator`, and the cloud's `food_lookup`. `test_holds_exactly_the_modules_the_function_imports` has the last word. Change `test_each_function_has_only_the_code_of_the_app_it_uses` and `test_holds_the_function_and_only_what_lambda_lacks` (`requests`, `tenacity`, `tinydb` in `ingest`).
- [ ] **Step 4: Run them,** expect PASS, also that the server's package holds the same files as before.
- [ ] **Step 5: Commit** `feat: give ingest the keys, the food files and the switch (BAR-191)`

---

### Task 8: `make set-api-keys`

**Files:**
- Create: `src/omni_pilot_cloud/api_keys.py`, `tests_cloud/test_api_keys.py`
- Modify: `src/omni_pilot_cloud/commands.py`, `Makefile`, `README.md`

**Interfaces:**
- Consumes: `USDA_KEY_PARAMETER`, `GEMINI_KEY_PARAMETER`.
- Produces: `api_keys.set_api_keys(ssm, ask: Callable[[str], str] = ask_hidden) -> int` (exit code) and `ask_hidden(prompt: str) -> str`, which uses `getpass` and raises `CannotHide` instead of showing what is typed (`getpass.GetPassWarning` as an error). The command `set-api-keys` in `commands.py`, and the target `set-api-keys` in the `Makefile` with a line in `help`.

- [ ] **Step 1: Write the failing tests**

```python
def test_both_keys_are_stored_and_none_is_printed(ssm, capsys)   # SecureString; neither key in out or err
def test_an_empty_answer_keeps_the_stored_key(ssm, capsys)       # "" for USDA: only Gemini changes
def test_two_empty_answers_change_nothing(ssm)                   # exit code 0
def test_a_line_break_at_the_end_is_dropped(ssm)                 # "KEY\n" → "KEY"
@pytest.mark.parametrize("key", ["MADE UP", "MADE\tUP", "MÄDE-UP"])
def test_a_key_that_cannot_be_right_is_refused(ssm, capsys, key) # exit 1, nothing stored, the key isn't repeated
def test_an_error_of_aws_shows_only_its_code(capsys)             # the message repeats the value; exit 1
def test_the_second_key_fails(ssm, capsys)                       # says which one is stored
def test_input_that_cannot_be_hidden_is_refused(monkeypatch)     # nothing is read or stored
def test_cancelling_stores_nothing(ssm)                          # KeyboardInterrupt and EOFError at the 2nd question
```

- [ ] **Step 2: Run them, expect failures.**
- [ ] **Step 3: Implement.** Ask for both first, then check both, then store. `put_parameter(Type="SecureString", Overwrite=True)`.
- [ ] **Step 4: Add a README section** "Keys for the Food Lookups" beside the other AWS sections: the command, that the Gemini key has to belong to a project with billing (or Google may train on the food names), and first of all the inline policy for the `claude` IAM user, with a sentence on why listing is denied at every level:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Deny",
      "Action": ["ssm:GetParameter", "ssm:GetParameters", "ssm:GetParameterHistory", "ssm:PutParameter",
                 "ssm:DeleteParameter", "ssm:DeleteParameters"],
      "Resource": ["arn:aws:ssm:eu-central-1:<account-id>:parameter/omni-pilot/secrets",
                   "arn:aws:ssm:eu-central-1:<account-id>:parameter/omni-pilot/secrets/*"]
    },
    {
      "Effect": "Deny",
      "Action": "ssm:GetParametersByPath",
      "Resource": ["arn:aws:ssm:eu-central-1:<account-id>:parameter/",
                   "arn:aws:ssm:eu-central-1:<account-id>:parameter/omni-pilot",
                   "arn:aws:ssm:eu-central-1:<account-id>:parameter/omni-pilot/secrets",
                   "arn:aws:ssm:eu-central-1:<account-id>:parameter/omni-pilot/secrets/*"]
    }
  ]
}
```

- [ ] **Step 5: Run** the cloud tests, expect PASS.
- [ ] **Step 6: Commit** `feat: store the API keys with one command (BAR-191)`

---

### Task 9: Documentation and the whole suite

**Files:**
- Modify: `README.md`, `CLAUDE.md`, module docstrings of `food_catalog.py`, `food_db_merge.py`, `indexer.py` and `handler.py`

- [ ] **Step 1: README:** the lookups under "What Am I Low In? (switched off for now)"; without a Gemini key, a new food needs `make update-mapping`; what `OmniPilotIngest` may read and write.
- [ ] **Step 2: CLAUDE.md,** in its style and with the names of the tests:
  - The command `make set-api-keys`, the new modules, the changed parts of `translator.py`, `enricher.py`, `handler.py`, `jobs.py`, the ingest stack and the data flow.
  - Changed statements: "The cloud looks up nothing at USDA …" and "no food file is written" now hold for the switch turned off; the 429 wait; a food without a Gemini key; "merge comes later (BAR-191)"; the packages.
  - New invariants: approved matches are pinned; how the function knows its own write; the step runs once per event and not in the check, and why; what counts towards the 3 failures; the kept defer marks and `make push`; days that lack a column.
- [ ] **Step 3: Read** every sentence about "nothing is looked up" or "never writes" in both files and in `src/omni_pilot_cloud/` again: `grep -rn "looked up\|looks up\|Nothing in this package\|writes no food" README.md CLAUDE.md src/omni_pilot_cloud`.
- [ ] **Step 4: Run** `make test`, `make test-cloud` and `make lint`, expect all to pass.
- [ ] **Step 5: Commit** `docs: describe the food lookups in the cloud (BAR-191)`

## After the plan

These steps need the user and are not part of the implementation: the `Deny`, storing the keys, the comparison of 20 translations and of one group request with single ones, `make infra-diff` and the deploy with the switch off.
