# Asking Claude What I'm Low In: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended for this plan) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The MCP tool `get_micronutrients` judges all 35 nutrients over their Averaging Periods, from a Food Catalog in the Health Index, behind a switch that is off.

**Architecture:** `ingest` reads the three food files together and stores one row per logged food. `micronutrients.py`, which has no S3 and no `yaml`, picks the days, rebuilds the app's `EnrichmentResult` from the index and runs the app's analyzer once per period length. A server tool turns the result into text.

**Tech Stack:** Python 3.14, sqlite3, PyYAML, boto3, moto, pytest, uv, AWS CDK (Python), ruff.

**Spec:** `docs/specs/2026-12-25-micronutrients-tool-design.md`. Read it with this plan. Its tables (states, days, answer) aren't repeated here.

## Global Constraints

- The repo is public: only made-up data in code, tests, docs and commits. Nothing from the user's `data/`, `db/` or `config/` is printed, copied or committed.
- No test talks to AWS, USDA or Gemini. `moto` fakes S3.
- No AWS change, no deploy, no upload, no `git push` and no pull request by the implementer. Going live is done with the user.
- `omni_pilot` never imports `omni_pilot_cloud`. `analysis_inputs.py`, `analyzer.py` and `matcher.py` import only the standard library and each other. `requirements.txt` and `uv.lock` don't change.
- `micronutrients.py` imports neither `yaml` nor anything from `omni_pilot_cloud.server`: BAR-193 will use it in `ingest`. Modules of `ingest` never import from `omni_pilot_cloud.server`.
- Error texts of the ingest function, logs, emails and `status.json` never hold a food, a recipe or a value from a file. Raise errors outside of `except` blocks or with `from None`.
- `ingest` never writes a food file, and nothing calls USDA or Gemini.
- The old `analyze` gives the same reports. What `recipe_tool.py` imports stays available under its names.
- The nine other tools give the same answers, and with the switch off `INSTRUCTIONS` is the text of today.
- Commit messages are one line, ending in `(BAR-189)`. Never use bare `git stash`. Lines are at most 120 characters; `uv run ruff check src tests tests_cloud infra` stays as clean as before.

## Review Focus

1. **An Averaging Period of a billion days**, which `make edit-config` accepts: no `OverflowError`, the answer uses the days there are (Task 3).
2. **Hundreds of foods that weren't counted**, before the first lookup: the answer keeps to 40,000 characters and still has all 35 rows (Task 4).
3. **A value at a border,** such as 109.96 of 110 or a target of 0: amount, share and status never contradict each other (Task 4).
4. **`custom_foods.yaml` breaks while another food file changes, or while an export arrives:** the export is indexed, the catalog stays, and every retry writes nothing (Task 2).
5. **A client sends a parameter to a tool that has none:** the error says that it has none, not "It has: ." (Task 4).

## Files

| File | Responsibility |
| -- | -- |
| `src/omni_pilot/analysis_inputs.py`, `enricher.py` | `UsdaFood` and `custom_food_match` move, for the server |
| `src/omni_pilot/custom_foods.py`, `food_db_merge.py` | Reading recipes and the database from bytes |
| `src/omni_pilot_cloud/__init__.py` | Names of the food files, triggers, the setting's name |
| `src/omni_pilot_cloud/food_catalog.py` (new) | The food files' content, a food's state, the rows. No S3. Only in `ingest` |
| `src/omni_pilot_cloud/{health_index,indexer,jobs,repair,problems}.py` | Tables, indexing, rebuild, names in logs, the Ingest Check |
| `src/omni_pilot_cloud/micronutrients.py` (new) | Days, analysis, periods. No S3 |
| `src/omni_pilot_cloud/server/get_micronutrients.py` (new) | The answer |
| `src/omni_pilot_cloud/server/{tools,app,handler}.py` | The tool and its switch |
| `infra/app.py`, `infra/build.sh`, `infra/omni_pilot_infra/{ingest,server}_stack.py` | Rights, triggers, switch, packages |
| `README.md`, `CLAUDE.md` | Docs |

---

### Task 1: The app's code, ready for both functions

**Files:**
- Modify: `src/omni_pilot/analysis_inputs.py`, `src/omni_pilot/enricher.py:54-59,696-719`, `src/omni_pilot/custom_foods.py`, `src/omni_pilot/food_db_merge.py`
- Test: `tests/test_analysis_inputs.py`, `tests/test_custom_foods.py`, `tests/test_food_db_merge.py`

**Interfaces — Produces:**
- `analysis_inputs.UsdaFood` (unchanged TypedDict) and `analysis_inputs.custom_food_match(recipe_name: str, ingredients: list[tuple[float, UsdaFood]], logged: LoggedMacros | None, totals: LoggedTotals | None = None) -> CustomFoodMatch`: today's `enricher._custom_food_match`, unchanged. `enricher.py` imports both back and calls the new name.
- `custom_foods.parse_custom_foods(content: bytes | str) -> CustomFoods`: everything `load_custom_foods` does after opening the file. `load_custom_foods(path)` calls it and keeps its messages.
- `CustomFoodsError.recipe_number: int | None`: 1, 2 … in the order of the file when a recipe is the problem, else `None`.
- `food_db_merge.read_entries(body: bytes) -> dict[str, dict[str | int, dict]]`: table → food name or FDC ID → entry, with all three tables always there. Raises `UnmergeableDatabase`.

- [ ] **Step 1: Write the failing tests.** Add `(enricher, "UsdaFood")` and `(enricher, "custom_food_match")` to `test_moved_names_stay_available_in_their_old_module`, and:

```python
def test_recipes_are_read_from_bytes():
    found = parse_custom_foods("salad:\n  foods: [Test Salat]\n  ingredients: [{fdc_id: 1, amount: 3}]\n".encode())
    assert found["by_food"] == {"Test Salat": "salad"}
    assert parse_custom_foods(b"") == no_custom_foods()

@pytest.mark.parametrize(("content", "number"), [
    ("a: {foods: [A], ingredients: [{fdc_id: 1, amount: 1}]}\nb: 5\n", 2),
    ("a: {foods: [A], ingredients: [{fdc_id: 1, amount: 1}]}\nb: {foods: [A], ingredients: [{fdc_id: 1, amount: 1}]}\n", 2),
    ("a: {foods: [], ingredients: []}\n", 1),
    ("- a\n", None), ("a: [\n", None),
])
def test_an_error_has_the_number_of_the_recipe(content, number):
    with pytest.raises(CustomFoodsError) as raised:
        parse_custom_foods(content)
    assert raised.value.recipe_number == number

def test_read_entries_gives_every_table():
    body = json.dumps({"translations": {"1": {"german": "A", "english": "a"}}}).encode()
    assert read_entries(body) == {"translations": {"A": {"german": "A", "english": "a"}}, "_default": {}, "usda_foods": {}}
```

- [ ] **Step 2:** Run `uv run pytest tests/test_analysis_inputs.py tests/test_custom_foods.py tests/test_food_db_merge.py`. Expected: import errors for the new names.
- [ ] **Step 3: Implement** the four interfaces above. No other behaviour changes, no existing test is edited except the parameter list.
- [ ] **Step 4:** Run `make test`. Expected: all pass, with the 856 from before.
- [ ] **Step 5:** Commit `refactor: let the cloud read recipes and the food database (BAR-189)`.

---

### Task 2: The Food Catalog in the Health Index

**Files:**
- Create: `src/omni_pilot_cloud/food_catalog.py`, `tests_cloud/test_food_catalog.py`
- Modify: `src/omni_pilot_cloud/{__init__,health_index,indexer,jobs,repair,problems}.py`, `infra/omni_pilot_infra/ingest_stack.py`, `infra/build.sh`, `tests_cloud/helpers.py`
- Test: `tests_cloud/{test_indexer,test_repair,test_problems,test_handler,test_integration}.py`, `infra/tests/{test_ingest_stack,test_build}.py`

**Interfaces:**
- Consumes: Task 1.
- Produces in `omni_pilot_cloud/__init__.py`: `FOOD_DB_KEY = "food_db.json"`, `MAPPINGS_KEY = "food_mappings.yaml"`, `RECIPES_KEY = "custom_foods.yaml"`, `FOOD_FILES = (RECIPES_KEY, MAPPINGS_KEY, FOOD_DB_KEY)` (the order they are read in), `USER_FILES` unchanged, `IN_PLACE = (*USER_FILES, *FOOD_FILES)`. `TRIGGER_PREFIXES` gains `MAPPINGS_KEY` and `RECIPES_KEY`, not the database.
- Produces the tables (`SCHEMA_VERSION = 5`; `create` inserts a `missing` row per food file):

```sql
CREATE TABLE food_files (source_key TEXT PRIMARY KEY, state TEXT NOT NULL, reason TEXT);
CREATE TABLE food_catalog (
    food_name TEXT PRIMARY KEY, state TEXT NOT NULL, recipe_name TEXT, usda_fdc_id INTEGER, usda_name TEXT,
    confidence TEXT, macro_distance REAL, per_100g_json TEXT, macros_json TEXT
);
CREATE TABLE recipe_ingredients (
    recipe_name TEXT, position INTEGER, fdc_id INTEGER NOT NULL, share REAL NOT NULL, usda_name TEXT,
    per_100g_json TEXT, macros_json TEXT, PRIMARY KEY (recipe_name, position)
);
```

  `state` is one of `recipe`, `usda`, `skipped`, `not_in_usda`, `lookup_failed`, `untranslated`. `recipe_name` is set for every food a recipe lists, the USDA columns only for `usda`. Nutrients and macros of a recipe's food are worked out from its ingredients when read.
- Produces in `food_catalog.py`:
  - `read_food_files(bodies: Mapping[str, bytes | None]) -> FoodFiles`. Raises nothing for a broken file. `FoodFiles` is a frozen dataclass with `states: dict[str, tuple[str, str | None]]` (key → state and reason, all three always), the content of the usable ones, and the property `error: str | None`, the first reason in the order of `FOOD_FILES`.
  - `update_catalog(connection, files: FoodFiles, etags: Mapping[str, str]) -> bool`: in one transaction, writes the states. Without an error it also replaces both tables for the foods in `food_log_entries` and the three rows in `indexed_sources` (none for a missing file). With an error it leaves the catalog and the valid files' `indexed_sources` rows alone, and removes a broken file's. Returns whether anything changed; the same error twice changes nothing.
- Produces in `tests_cloud/helpers.py`: `food_files(foods: dict[str, dict], recipes: dict[str, dict] | None = None, ingredients: dict[int, dict] | None = None) -> dict[str, bytes]`, the three bodies by key for made-up foods, and `connect(…, food: dict[str, bytes] | None = None)` and `index_file_of(…, food=None)`, which run `update_catalog` after the documents. Give a food its lookup text, nutrients, macros, confidence or `not_found=True` by short names, in the style of `quick_day`.

Reasons (exact): `custom_foods.yaml: recipe 3 isn't valid`, `custom_foods.yaml: not valid`, `food_mappings.yaml: not valid`, `food_db.json: ` + the text of `UnmergeableDatabase`. A name or number that SQLite refuses (`UnicodeEncodeError`, `OverflowError`) gives `FieldError("the food files have a text or number that doesn't fit the index")` from `update_catalog`, and changes nothing. `food_mappings.yaml` holds its texts below `mappings`, as `config.load_food_mappings` reads them; empty values are dropped and others stripped, as `translator.stored_mappings` does. Parsing YAML can also raise `RecursionError`, `ValueError` and `TypeError`: all of them mean "not valid".

- [ ] **Step 1: Write the failing direct tests** in `tests_cloud/test_food_catalog.py`: one row per line of the spec's state table, plus: a recipe beats `skip` and a match; the database's text beats the mappings'; a match under the food's own name without any text is `usda`; a match for another text is `lookup_failed`; an old `match_version` and a `not_found` from 2020 stay; a food in the database that was never logged has no row; every reason above, with `SECRET` in the file and not in the reason; a lone surrogate (`"\ud800"`) as a recipe's name.
- [ ] **Step 2:** Run `uv run --group cloud pytest tests_cloud/test_food_catalog.py`. Expected: import error.
- [ ] **Step 3: Implement** `food_catalog.py` and the tables. Run the same command: pass.
- [ ] **Step 4: Write the failing tests for the chain.**

```python
def test_the_catalog_in_any_order_equals_a_rebuild(store)       # export, custom_foods.yaml, food_mappings.yaml in every order, food_db.json always just before the mappings, then `check`
def test_a_broken_recipe_file_keeps_the_catalog(store)          # event fails; rows as before; a new export is indexed, its new food has no row; food_db.json changed meanwhile: rows still as before; every retry and check writes nothing
def test_a_rebuild_with_a_broken_recipe_file_has_no_catalog(store)  # rows empty, state invalid, failed names the file; workouts and nutrition are there
def test_a_fixed_file_brings_everything_up_to_date(store)
def test_food_files_cause_no_rebuild_every_morning(store, rebuilds, capsys)  # for all valid, one broken, none there; versions(INDEX) and rebuilds stay
def test_a_changed_database_is_picked_up_by_the_check(store)
def test_a_deleted_recipe_file_takes_effect(store, rebuilds)    # valid and broken; one rebuild, then none
def test_a_broken_food_file_is_no_problem_of_the_email_yet(store)   # check() sends nothing
def test_no_name_of_a_food_or_recipe_is_logged(store, capsys)   # valid, broken recipe, broken database, and a crash inside update_catalog
def test_no_food_file_is_written(store)                         # versions(...) == 1 after events, check and rebuild
```

  In `infra/tests`: 10 triggers, the three files among what `ingest` reads, none among what it writes, and `held` for `ingest` with `custom_foods.py` and `food_db_merge.py`.
- [ ] **Step 5:** Run them. Expected: failures, no errors in the tests themselves.
- [ ] **Step 6: Implement.**
  - `indexer.py`: `_refresh_foods(store, connection) -> tuple[bool, str | None]` reads the three files in the order of `FOOD_FILES` and calls `update_catalog`. `index_file` calls it for a food file's key (an error becomes `FieldError` after the states are stored, as for a config file) and after an export was added (its error is ignored). `_build` calls it once at the end and puts each broken file's reason into `failed`. A food file's key that `holds` says is known stays "unchanged".
  - `jobs.py` (`run_file`, `safe_name`) and `repair._archived_files` use `IN_PLACE`; `repair._held` adds broken food files without an ETag; `problems._files` skips `IN_PLACE`.
  - `ingest_stack.py`: `READABLE` uses `IN_PLACE`. `build.sh`: the new modules of `ingest`.
- [ ] **Step 7:** Run `make test-cloud`. Expected: all pass. Existing tests that list all tables or triggers may gain the new ones; no other expectation changes.
- [ ] **Step 8:** Commit `feat: keep the Food Catalog in the Health Index (BAR-189)`.

---

### Task 3: Days, analysis and periods

**Files:**
- Create: `src/omni_pilot_cloud/micronutrients.py`, `tests_cloud/test_micronutrients.py`

**Interfaces:**
- Consumes: Task 1, the tables and helpers of Task 2, `config_files` rows (`state`, `reason`, `content_json`).
- Produces:

```python
Reason = Literal["no data", "no food logged", "partly logged", "only its total is known",
                 "its export lacks a column", "none of its foods could be counted"]
STATUS_WORDS = {"ok": "ok", "low": "below target", "deficient": "far below target", "high": "above limit"}

class NoFigures(Exception): ...            # text for the user, may name dates; `reason: str` is a fixed word for the log

@dataclass(frozen=True)
class Days:
    wanted: int
    counted: tuple[date, ...]              # oldest first
    left_out: dict[Reason, tuple[date, ...]]
    searched: int                          # calendar days looked at

@dataclass(frozen=True)
class Period:
    days: Days
    result: AnalysisResult | None          # None without a counted day

@dataclass(frozen=True)
class Nutrient:
    key: str
    name: str
    unit: str
    target: float | None
    supplement: float | None               # None when supplements.yaml doesn't list it
    period: Period
    figures: NutrientResult | None

@dataclass(frozen=True)
class Micronutrients:
    nutrients: tuple[Nutrient, ...]        # as in the ranges
    periods: tuple[Period, ...]            # shortest first
    config_states: dict[str, str]          # of both config files

def choose_days(why_not: Mapping[date, Reason | None], first_data: date, last: date, wanted: int) -> Days
def analyze_periods(connection: sqlite3.Connection, today: date) -> Micronutrients   # raises NoFigures
```

  In `why_not`, `None` means that the day counts, and a day that isn't in it has no data. The connection has rows of `sqlite3.Row`.

`NoFigures` texts and reasons (exact):

| When | Text | `reason` |
| -- | -- | -- |
| Ranges missing | `reference_ranges.yaml is missing in S3, so there are no targets. Run make edit-config NAME=reference_ranges in the omni-pilot repo.` | `no_targets` |
| Ranges invalid | `reference_ranges.yaml can't be used (<reason>), so there are no targets. Run …` as above | `no_targets` |
| A food file is broken and the catalog is empty | `The foods can't be looked at until a file is fixed: <reason>.` | `no_catalog` |
| No row in `daily_nutrition_logs` up to today | `There is no nutrition data in the Health Index yet.` | `no_data` |
| No period has a counted day | `No day from <first> to <last> has foods that can be counted, so there are no figures. Left out: <days (reason), …>.` | `no_days` |

- [ ] **Step 1: Write the failing tests for `choose_days`**, with made-up days around 2026-01-05:

```python
def test_enough_days_stop_the_search()          # 9 good days, wanted 7: the last 7, left_out only between them and today
def test_today_without_data_is_named_and_the_search_goes_on()
def test_at_most_twice_as_many_days_are_searched()   # good days only 15 days ago: none counted, searched == 14
def test_the_14th_day_back_still_counts()
def test_nothing_before_the_first_data_is_named()
def test_a_huge_period_uses_what_there_is()     # wanted=10**9: no error, all good days counted
def test_every_reason_is_kept_apart()
```

- [ ] **Step 2: Write the failing tests for `analyze_periods`:**

```python
def test_each_nutrient_comes_from_its_own_period(tmp_path)       # 30 days, a food rich in iron (28 days) and vitamin C (7) eaten only 20 days ago
def test_the_days_that_do_not_count(tmp_path)                    # one per Reason, through real export files (rename= for the lacking column, Quick Export only, only skipped foods, food logged ahead)
def test_a_day_of_today_that_is_partly_logged_is_left_out(tmp_path)
def test_the_same_figures_as_the_app(tmp_path, monkeypatch)      # see below
def test_a_logged_food_without_a_row_is_a_failed_lookup(tmp_path)    # delete its row
def test_a_recipe_is_checked_over_the_days_asked_about(tmp_path)     # its macro_distance differs between the two periods
def test_empty_fiber_stays_empty_and_other_empty_numbers_are_zero(tmp_path)
def test_supplements_missing_and_invalid_count_as_none(tmp_path)
def test_one_period_without_days_keeps_the_other(tmp_path)       # last food 20 days ago: figures only for the 28-day nutrients, targets for all
@pytest.mark.parametrize(...) def test_no_figures(...)           # every row of the table above
```

  `test_the_same_figures_as_the_app`: foods of all six states, a photo meal, a weak match and a recipe with two ingredients, one lacking a nutrient. Write `food_files(...)` to `tmp_path`, build the app's result with `load_custom_foods`, `stored_mappings`, `logged_macros_for_matching`, `enrich_all_foods` and `TinyDB` as `cli.cmd_analyze` does, with `requests.Session.get` patched to return a failed answer and the untranslated food given in `untranslated`. Then `estimate_weights` and `analyze`, on the entries of the same days. `result["nutrients"]` and `result["coverage"]` have to be equal to the period's. All cached entries need the current `match_version`, the right `matched_by` and a `retinol_mcg`.
- [ ] **Step 3:** Run `uv run --group cloud pytest tests_cloud/test_micronutrients.py`. Expected: import error.
- [ ] **Step 4: Implement `micronutrients.py`.** Build the `EnrichmentResult` per period from that period's entries only. Read the entries once, for the longest stretch.
- [ ] **Step 5:** Run the same command, then `make test-cloud`. Expected: all pass.
- [ ] **Step 6:** Commit `feat: run the app's analysis over the Averaging Periods (BAR-189)`.

---

### Task 4: The tool and its switch

**Files:**
- Create: `src/omni_pilot_cloud/server/get_micronutrients.py`, `tests_cloud/test_server_get_micronutrients.py`
- Modify: `src/omni_pilot_cloud/__init__.py`, `src/omni_pilot_cloud/server/{tools,app,handler}.py`, `infra/app.py`, `infra/build.sh`, `infra/omni_pilot_infra/server_stack.py`
- Test: `tests_cloud/test_server_app.py`, `tests_cloud/test_server_open_problems.py`, `infra/tests/{test_server_stack,test_build}.py`

**Interfaces:**
- Consumes: Task 3; `answer.write`, `Section`, `Table`, `Notes`, `ReadableError`; `data_age`; `formats.one_line`, `formats.load`; `days.day_ranges`.
- Produces: `get_micronutrients(connection: sqlite3.Connection, today: date) -> str`; `MICRONUTRIENTS_SETTING = "MICRONUTRIENTS"` in `omni_pilot_cloud/__init__.py`; `build_server(store, index, now, micronutrients: bool = False)`; `start(…, micronutrients: bool = False)`; `OmniPilotServerStack(…, micronutrients_switched_on: bool)`; `MICRONUTRIENTS_SWITCHED_ON = False` in `infra/app.py`.

Fixed rules on top of the spec's section "The answer":

- Amount: `f"{round(value, 1):.1f}"` without a final `.0`, then the unit. Share: `floor(100 * shown amount / target + 1e-9)`.
- The supplement's column is optional and has `""` for a nutrient without one.
- The first section is the table with the lines about limits, "At least" and supplements; each period is a section of its own named `7 days`. The tool's own `Notes` say `The notes on the averages of 28 days don't fit in this answer.`, and rows are never cut.
- Not counted, in this order: `lookup failed`, `not translated`, `not in USDA`. Food names go through `one_line`. The share is the sum of the analyzer's three weight shares.
- `NoFigures` becomes `ReadableError(text, age=…, reason=…)`.
- `data_age` gets `("nutrition", "micronutrients")`, from the first day searched by the longest period to today. Problems with the ID `config_file:<key>` of a file that is `ok` in the index are left out.
- `_Server.call_tool`: for a tool without parameters the error is `get_micronutrients has no parameter 'x'. It has none.`
- Instructions with the switch on: the first sentence also names vitamins, minerals, omega-3 fats, fiber and amino acids, and the verdict line reads `Answers hold figures without a verdict on them. Only get_micronutrients compares them with the user's own targets and limits. Its status is about intake: "below target" shows no deficiency.`

- [ ] **Step 1: Write the failing tests for the answer.**

```python
def test_the_sample_answer(tmp_path)            # the whole text, equal to a literal, for a ranges file cut to 5 nutrients in the index
def test_all_35_nutrients_those_off_target_first(tmp_path)
def test_every_status(tmp_path)
@pytest.mark.parametrize(...) def test_the_three_kinds_of_limit(...)     # daily average, supplements, retinol
def test_amount_share_and_status_agree(tmp_path)   # 109.96, 109.94 and 54.9 of 110, a target of 0
def test_at_least_only_below_target(tmp_path)
def test_foods_that_were_not_counted(tmp_path)     # all three kinds with the share, each in its own period
def test_hundreds_of_foods_that_were_not_counted(tmp_path)   # 400 names of 120 characters: 35 rows, 30 names, "and 370 more", under MAX_CHARACTERS
def test_too_few_days(tmp_path)                    # "3 of 7 days", "only 3 fully logged days in the last 14 days"
def test_a_period_without_days(tmp_path)           # "no data", gaps, targets stay
def test_supplements_missing_or_broken(tmp_path)
def test_every_reason_for_no_figures_has_the_age_of_the_data(tmp_path)
def test_a_food_name_with_a_bar_or_a_line_break_keeps_its_cell(tmp_path)
def test_a_problem_that_is_solved_is_not_named(tmp_path)     # config_file:supplements.yaml open in the status, ok in the index; named when it isn't ok
```

  In `test_server_app.py`: with the switch off the list of tools and the instructions are as before, and a call answers `Unknown tool.`; with it on there are 10 tools, the new one without parameters; a call with a parameter gives the error above; the log line holds no food. In `test_server_open_problems.py`: a `Case` for the tool with `{"nutrition", "micronutrients"}`. In `infra/tests`: the variable is `off` in the app's stack and `on` when switched on, the role is unchanged, `held` for `server` has `__init__.py`, `analysis_inputs.py`, `analyzer.py`, `matcher.py`; rename that test, since both functions have code of the app now.
- [ ] **Step 2:** Run them. Expected: failures.
- [ ] **Step 3: Implement.** The description in `tools.py` says what the spec's section "The switch" lists.
- [ ] **Step 4:** Run `make test-cloud`. Expected: all pass.
- [ ] **Step 5:** Commit `feat: ask Claude what I'm low in, switched off for now (BAR-189)`.

---

### Task 5: The whole chain and the docs

**Files:**
- Modify: `tests_cloud/test_integration.py`, `README.md`, `CLAUDE.md`

**Interfaces — Consumes:** everything above. The fixture `ask` gets a sibling `ask_micronutrients` with the switch on, so the other tests keep running with it off.

- [ ] **Step 1: Write the tests** (they should pass at once; if one fails, fix the code):

```python
def test_from_the_food_files_to_the_answer(...)   # export shared, food files put, events delivered: a food counts; then a new recipe, a new lookup text and a new target each change the answer without an export
def test_a_new_food_is_named_as_not_counted(...)
def test_a_broken_recipe_file_changes_no_answer(...)     # the answer stays; after a rebuild it is a readable error; the nine others answer as before; after the fix all is back
def test_the_nine_other_tools_do_not_change(...)  # with and without food files, switch on and off
def test_nothing_is_looked_up(...)                # requests.Session.request raises when called
```

- [ ] **Step 2:** Run `make test` and `make test-cloud`. Expected: all pass.
- [ ] **Step 3: Docs.** README: the tool under the MCP server with the note that it is switched off, what a food file's change does, and `make rebuild-index` after this deploy. CLAUDE.md: the modules `food_catalog.py`, `micronutrients.py` and `get_micronutrients.py`; the moved names; the packages of both functions; the data flow; and these invariants with their tests: the food files are read together and a broken one keeps the catalog; the Health Index comes from the archive, the user's files and the food files; nothing is looked up or written; one run per period length; the same figures as the app; share, amount and status agree. Correct what is no longer true: "`server` holds nothing of the app", "No tool asks about `micronutrients`", "An answer never holds … vitamins, minerals, fiber, verdicts", the number of tools.
- [ ] **Step 4:** Run `uv run ruff check src tests tests_cloud infra` and compare with the state before this plan.
- [ ] **Step 5:** Commit `docs: describe the Food Catalog and get_micronutrients (BAR-189)`.

---

## After the last task (not the implementer's)

With the user: `make infra-diff`, the go-ahead, `make infra-deploy`, `make rebuild-index`, a try on a copy of the real index on the Mac, and a note on BAR-189 without personal data.
