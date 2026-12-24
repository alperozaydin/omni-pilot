# Ask Claude About Nutrition and Fitness Trends: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** MacroFactor exports are kept and merged in the cloud without losing a value, and Claude answers questions about nutrition, meals and fitness trends from them.

**Architecture:** The `ingest` function gets two new inputs: `macrofactor/` (archive the export under the app's naming rule) and `exports/` (merge it into the Health Index). Each merged value remembers the export it came from, and each export has a rank, so the order of processing makes no difference. The MCP server gets three tools that read the merged tables, and its last line names workouts and nutrition separately.

**Tech Stack:** Python 3.14, openpyxl, sqlite3, boto3 (from Lambda), `mcp` 2.4+, moto, pytest, uv, AWS CDK (Python), ruff.

**Spec:** `docs/specs/2026-12-24-nutrition-and-trends-design.md`. "§" below means its sections. Read it with this plan: it has the sample answers.

## Global Constraints

- The repo is public: only made-up foods, names and figures in code, tests, docs and commits. No counts or habits from the real files either.
- No test talks to AWS or any other service. `moto` fakes S3 and SSM.
- `omni_pilot` never imports `omni_pilot_cloud`. `requirements.txt` doesn't change. `omni_pilot/macrofactor.py` imports nothing from `omni_pilot`.
- `parse_food_log` returns the same entries as today, field by field. No existing test of the app changes, except the one named in Task 2.
- An empty cell is `None` everywhere, never zero. In answers it is `–`, and a real zero is `0`.
- Logs never hold food names, figures, or a name that comes from a file (unknown columns and sheets are only counted).
- Answers never hold calories burned in a workout, coordinates, vitamins, minerals, fiber or verdicts.
- At most 40,000 characters per answer and 50 rows per list. Meals count only towards the characters. What is left out is counted.
- Dates in answers have the weekday and the year. "Today" is Berlin's.
- Errors are raised outside of `except` blocks in `handler.py`, as today.
- No AWS change without the user's go-ahead after they have seen the diff (Task 11).
- Commit messages are one line. Never use bare `git stash` (the stack is shared with other worktrees).

## Review Focus

1. **A start date long before the first data** (`2000-01-01`): a quick answer that begins at the first data and says so, not thousands of empty rows (Tasks 7 and 9).
2. **A food deleted in MacroFactor after an earlier share:** the newer, smaller day wins; the old Food Log must not bring the food back (Task 4).
3. **Food logged ahead for tomorrow:** the period still includes that day (Task 7).
4. **A food name with a line break or `|`:** one entry stays one row (Task 8).
5. **`openpyxl` warnings:** some quote a cell's value, and Lambda would log them (Task 3).

## Decisions the Spec Left Open

- A period that starts before the first data begins at it, with the line `No data before Tue 30 Dec 2025.` Periods never go past today or the last day with data, whichever is later.
- `get_nutrition` by day has an `Average` row when it covers more than one day. By week and month every row is an average, so there is none.
- The app needs a rule twice, so it moves to `macrofactor.py`: the 70% share and the list of columns the app can't do without. The `ingest` package then needs only that one module of the app.
- A time in the file that does have a zone is taken as it reads, without converting it.
- `make rebuild-index` prints `Health Index rebuilt: 3 workouts, 2 exports`. The function's answer has `workouts`, `exports` and `failed` instead of `indexed` and `failed`.

## Files

| File | Responsibility |
| -- | -- |
| `src/omni_pilot/macrofactor.py` | Also: when the file was made, the 70% rule, the needed food columns |
| `src/omni_pilot/parser.py`, `recipe_tool.py` | Read several exports, skipping one with a renamed column |
| `src/omni_pilot_cloud/export_file.py` (new) | An export's bytes → what the index keeps. No I/O |
| `src/omni_pilot_cloud/health_index.py` | The new tables. `SCHEMA_VERSION = 2` |
| `src/omni_pilot_cloud/nutrition_index.py` (new) | Merges one export into the tables. No S3 |
| `src/omni_pilot_cloud/{indexer,archiver,handler,commands,store,__init__}.py` | Exports next to Watch Workouts |
| `infra/build.sh` | `ingest` gets `omni_pilot/macrofactor.py` |
| `src/omni_pilot_cloud/server/data_age.py` (new) | How current each kind of data is, and the last line |
| `src/omni_pilot_cloud/server/{answer,formats,periods,workouts}.py` | Shared parts for days, weeks, months and nutrition |
| `src/omni_pilot_cloud/server/nutrition.py` (new) | Queries on the nutrition tables, and averages |
| `src/omni_pilot_cloud/server/{get_nutrition,list_meals,get_fitness_trend}.py` (new) | One tool each |

`recipe_tool.py` is `.agents/skills/omni-pilot-custom-foods/scripts/recipe_tool.py`. Cloud tests go to `tests_cloud/test_<module>.py` and `tests_cloud/test_server_<module>.py`, helpers to `tests_cloud/helpers.py`.

---

### Task 1: The reader knows when a file was made, and shares the app's rules

**Files:**
- Modify: `src/omni_pilot/macrofactor.py`, `src/omni_pilot/parser.py`
- Test: `tests/test_macrofactor.py`, `tests/test_parser.py`

**Interfaces — produces, all in `macrofactor.py`:**

```python
NEEDED_FOOD_COLUMNS: tuple[str, ...]     # today's parser._NEEDED_COLUMNS, moved
PARTIAL_DAY_SHARE = 0.7                  # moved with its comment; parser still offers the name (reporter.py imports it)
def is_partly_logged(logged_kcal: float, expenditure_kcal: float | None) -> bool    # False without an expenditure
# MacroFactorExport gets:
made_at: str | None = None               # "2026-01-05T12:00:00.000000", always with microseconds
```

- `made_at` is read from `docProps/core.xml` itself (`{http://purl.org/dc/terms/}created`), never from `wb.properties`, which holds the current time when the file has none. No part, no element, or a text that is no time: `None`.
- `check_last_day` uses `is_partly_logged` and otherwise stays as it is.

- [ ] **Step 1: Write the failing tests**

```python
def test_made_at_is_the_files_own_time(): ...            # created 2026-01-05 12:00 → "2026-01-05T12:00:00.000000"
def test_made_at_is_none_when_the_file_has_no_time(): ...
    # the same workbook without docProps/core.xml, one without the element, one with the text "soon": None, twice in a row
@pytest.mark.parametrize(("logged", "expenditure", "partial"), [
    (1399.0, 2000.0, True), (1400.0, 2000.0, False), (0.0, 2000.0, True), (100.0, None, False)])
def test_is_partly_logged(logged, expenditure, partial): ...
```

- [ ] **Step 2: Run them** (FAIL): `uv run pytest tests/test_macrofactor.py -v`. **Implement. Run** `make test`. Expected: PASS, no existing test changed.
- [ ] **Step 3: Commit** `feat: read when a MacroFactor export was made`

---

### Task 2: The food skills skip an export with a renamed column

**Files:**
- Modify: `src/omni_pilot/parser.py`, `recipe_tool.py`
- Test: `tests/test_parser.py`, `tests/test_recipe_tool.py`, `tests/test_cli.py`

**Interfaces — produces, in `parser.py`:**

```python
class MissingColumnsError(MacroFactorError): ...                             # what parse_food_log raises today for missing columns
def parse_food_logs(paths: Iterable[str]) -> list[list[FoodEntry]]           # one list per readable export, in the order of paths
```

- `parse_food_logs` turns the "Quick Add" warnings off while it reads, as both callers do today. For a `MissingColumnsError` it prints `Skipped <the error's text>` to stderr and goes on. Every other error still stops it.
- `food_names_in_exports` and `recipe_tool._logged` use it. `parse_food_log` and `analyze` still stop.

- [ ] **Step 1: Write the failing tests**

```python
def test_parse_food_logs_skips_an_export_with_a_renamed_column(tmp_path, capsys): ...
    # [good, one whose "Protein (g)" is "Eiweiß (g)", good]: two lists, stderr has "Skipped", the path and "Protein (g)"
def test_parse_food_logs_stops_for_a_broken_cell(tmp_path): ...              # "Serving Qty" is "x": MacroFactorError
@pytest.mark.parametrize("command", ["pending", "review", "flagged"])
def test_an_export_with_a_renamed_column_is_skipped(ws, run, command): ...   # like test_a_strength_only_export_changes_nothing
def test_skips_an_export_with_a_renamed_column(...): ...                     # test_cli.py, update-mapping: the food is in another export: exit 0
```

In `test_cli.py`, `test_an_export_with_a_renamed_column_exits_1` keeps exit code 1 (the food is then unknown), and the text about the column is now on stderr. `test_analyze_renamed_column_stops_before_report_and_upload` stays as it is.

- [ ] **Step 2: Run them** (FAIL), **implement**, **run** `make test`. Expected: PASS.
- [ ] **Step 3: Commit** `fix: skip an export with a renamed column instead of stopping the food skills`

---

### Task 3: Read an export for the index

**Files:**
- Create: `src/omni_pilot_cloud/export_file.py`
- Modify: `tests_cloud/helpers.py`
- Test: `tests_cloud/test_export_file.py`

**Interfaces**
- Consumes: Task 1; `macrofactor.read_export`, `export_key`, `NutritionDay`, `FoodRow`.
- Produces:

```python
@dataclass(frozen=True)
class Finding:
    kind: Literal["missing_column", "unknown_column", "unknown_sheet"]
    sheet: str
    name: str                              # "" for an unknown sheet

@dataclass(frozen=True)
class Export:
    key: str                               # its name in exports/
    latest_date: str                       # the latest date in any sheet, muscle groups included
    made_at: str | None
    days: list[NutritionDay]               # only rows with a date
    foods: dict[str, list[FoodRow]]        # by date, in the file's order; only rows with a date and a food name
    food_log_complete: bool                # no needed column is missing
    last_day: str | None                   # the last date in "Quick Export"
    partial_day: str | None                # §5.4, first paragraph
    findings: list[Finding]

def read_export_file(body: bytes) -> Export                                   # raises UnreadableFile
```

- `partial_day`: the last date that has entries or calories in `Quick Export`. Its logged calories are the sum of its entries, else `Quick Export`'s. No calories at all, or no expenditure (`expenditure_kcal`, else `target_calories_kcal`, as in `read_daily_expenditure`): `None`. An export with a single day is checked too.
- `UnreadableFile` texts: the text of a `MacroFactorError` (it never has a cell's value), `no sheet has a date`, and for anything else `the file can't be opened`. A `MemoryError` is not caught: it says nothing about the file.
- Python warnings are off while reading (Review Focus 5).

- [ ] **Step 1: Add builders to `helpers.py`**, on top of `tests.helpers` (`sheet` and the header lists):

```python
def quick_day(day: str, kcal: float | None = None, **cells: object) -> dict      # cells by short name: expenditure, trend, weight, protein, fat, carbs, target_kcal, target_protein, target_fat, target_carbs, steps
def food(day: str, name: str = "Test Porridge", kcal: float | None = 300, *, time: str = "08:00", grams: float = 250, **cells: object) -> dict
def export_file(days=(), foods=(), sessions=(), *, made: str | None = "2026-01-05T12:00:00", rename: dict[str, str] | None = None) -> bytes
    # a sheet without rows is left out; `rename` changes headers in every sheet; made=None: a file without docProps/core.xml
```

- [ ] **Step 2: Write the failing tests**

```python
def test_reads_days_and_foods_by_date(): ...                    # Export.key equals macrofactor.export_key; order of entries kept
def test_the_latest_date_counts_every_sheet(): ...              # food until 4 Jan, a session on 5 Jan: latest_date is 5 Jan
@pytest.mark.parametrize(...)
def test_partial_day(...): ...
    # expenditure 2000: entries 1399 → the day; 1400 → None; only target 2000 → the day; neither → None;
    # no entries but 900 kcal in Quick Export → the day; entries without calories → None; one single day with 900 → the day;
    # last row of Quick Export has no food → the day before it is checked
def test_findings(): ...                                        # a renamed column gives a missing and an unknown one; an unknown sheet
def test_a_food_log_without_a_needed_column_is_incomplete(): ...  # "Protein (g)" renamed: False; "Fiber (g)" renamed: True
def test_a_strength_only_export_has_no_days(): ...
@pytest.mark.parametrize(...)
def test_unreadable(...): ...                                   # b"broken", a zip without a workbook, no date anywhere, "x" as calories
def test_an_error_and_a_warning_never_quote_the_file(capsys, recwarn): ...   # "SECRET-VALUE" as calories; a date cell with the serial 99999999
```

- [ ] **Step 3: Run them** (FAIL): `uv run --group cloud pytest tests_cloud/test_export_file.py -v`. **Implement. Run again** (PASS).
- [ ] **Step 4: Commit** `feat: read a MacroFactor export for the Health Index`

---

### Task 4: Merge exports in the index

**Files:**
- Create: `src/omni_pilot_cloud/nutrition_index.py`
- Modify: `src/omni_pilot_cloud/health_index.py` (tables, `SCHEMA_VERSION = 2`, `_insert` becomes `insert`)
- Test: `tests_cloud/test_nutrition_index.py`, `tests_cloud/test_indexer.py` (schema version)

**Interfaces — produces:**

```sql
CREATE TABLE macrofactor_exports (
    source_key TEXT PRIMARY KEY, rank TEXT NOT NULL, made_on TEXT, last_day TEXT, partial_day TEXT,
    food_log_complete INTEGER NOT NULL
);
CREATE TABLE export_findings (source_key TEXT, kind TEXT, sheet TEXT, name TEXT, PRIMARY KEY (source_key, kind, sheet, name));
-- merged: one row per date and field, never an empty value, with the export it came from
CREATE TABLE nutrition_values (date TEXT, field TEXT, value REAL NOT NULL, source_key TEXT NOT NULL, PRIMARY KEY (date, field));
CREATE TABLE food_log_days (date TEXT PRIMARY KEY, source_key TEXT NOT NULL);
CREATE TABLE food_log_entries (
    date TEXT, position INTEGER, time TEXT, food_name TEXT NOT NULL, serving_size TEXT, serving_qty REAL,
    serving_weight_g REAL, total_weight_g REAL, weight_is_placeholder INTEGER NOT NULL, calories_kcal REAL,
    protein_g REAL, fat_g REAL, carbs_g REAL, fiber_g REAL, PRIMARY KEY (date, position)
);
-- worked out from the tables above, for every date a new file has
CREATE TABLE daily_nutrition_logs (
    date TEXT PRIMARY KEY, expenditure_kcal REAL, trend_weight_kg REAL, weight_kg REAL, calories_kcal REAL,
    protein_g REAL, fat_g REAL, carbs_g REAL, target_calories_kcal REAL, target_protein_g REAL, target_fat_g REAL,
    target_carbs_g REAL, steps REAL, macros_source TEXT, partly_logged INTEGER NOT NULL, steps_unfinished INTEGER NOT NULL
);
```

```python
# nutrition_index.py
def add_export(connection: sqlite3.Connection, export: Export, source_key: str, etag: str, uploaded_at: datetime) -> None   # one transaction
def knows(connection: sqlite3.Connection, source_key: str) -> bool            # any version of this export is in the index
```

**Rules the tests don't fully determine:**

- `rank` is one text that sorts like the tuple of §5.1: `f"{latest_date} {made_at or '':26} {uploaded_at in UTC, to the second} {source_key}"`. A missing time is 26 spaces, so it ranks below any time.
- `made_on` is the date part of `made_at`.
- A value replaces another one when its export's rank is higher. A day's Food Log is replaced when (`food_log_complete`, rank) is higher.
- `macros_source` is `None` exactly when the day has no food (§5.2, table). `food_log_gap`: no calories in `nutrition_values`, but entries. `food_log_lag`: the entries' sum is over 1.05 times the calories, and the rank of the day's Food Log is at least that of the calories. All four figures then come from the entries.
- "The export behind the calories" is that of the Food Log for both fallbacks, else that of the calories. `partly_logged` is whether its `partial_day` is this date.
- `steps_unfinished`: of the export the steps came from, `made_on` is this date; without `made_on`, `last_day` is.
- `indexed_sources` gets a row too, with `made_at` as `exported_at`.

- [ ] **Step 1: Write the failing tests.** `merge(*exports)` builds an index and returns `daily_nutrition_logs` by date.

```python
def test_a_newer_value_wins_and_an_empty_cell_never_replaces_one(): ...
    # older: 3 Jan 2000 kcal, 8000 steps; newer: 3 Jan no kcal, 8100 steps → 2000 and 8100
def test_the_rank(): ...                    # latest date before made_at before upload time before key; no made_at ranks lowest
@pytest.mark.parametrize(("quick", "foods", "kcal", "source"), [
    (1000, 1050, 1000, "quick_export"), (1000, 1051, 1051, "food_log_lag"), (None, 900, 900, "food_log_gap"),
    (0, None, 0, "quick_export"), (None, None, None, None)])
def test_where_calories_and_macros_come_from(quick, foods, kcal, source): ...   # protein, fat and carbs from the same place
def test_targets_have_no_fallback(): ...
def test_an_old_food_log_does_not_override_newer_calories(): ...  # older: 1500 in both; newer: only Quick Export, 1000 → 1000
def test_a_deleted_food_stays_deleted(): ...                      # older: 300 + 700; newer: 300 in both sheets → 300, one entry
def test_a_food_log_is_replaced_per_whole_day(): ...              # days only the older export has keep their entries
def test_an_incomplete_food_log_only_fills_days_nobody_else_has(): ...           # in both orders
def test_a_partly_logged_day(): ...
    # stays marked when no later export covers it; loses the mark with a later complete export, also one without a Food Log;
    # an unmarked day in the middle with few calories stays unmarked
@pytest.mark.parametrize(("made", "day", "unfinished"), [
    ("2026-01-05T12:00:00", "2026-01-05", 1), ("2026-01-05T12:00:00", "2026-01-04", 0),
    ("2026-01-06T00:30:00", "2026-01-05", 0), (None, "2026-01-05", 1), (None, "2026-01-04", 0)])
def test_unfinished_steps(made, day, unfinished): ...
def test_a_strength_only_export_changes_only_the_list_of_files(): ...
def test_findings_are_stored(): ...
def test_every_order_gives_the_same_rows(): ...
    # all 120 orders of five exports: overlapping, equal latest date, no made_at, renamed column, strength-only. All tables equal
```

- [ ] **Step 2: Run them** (FAIL), **implement**, **run** `uv run --group cloud pytest tests_cloud`. Expected: PASS.
- [ ] **Step 3: Check with the real exports on the Mac.** A script in the scratchpad adds every file in the main checkout's `data/` in three random orders and compares the daily rows with an independent merge written with plain dicts. It prints only counts and whether all rows are equal. Nothing from it is committed.
- [ ] **Step 4: Commit** `feat: merge MacroFactor exports in the Health Index`

---

### Task 5: Index what lands in `exports/`

**Files:**
- Modify: `src/omni_pilot_cloud/{__init__,store,indexer,handler,commands}.py`, `infra/build.sh`
- Test: `tests_cloud/{test_store,test_indexer,test_handler,test_commands}.py`, `infra/tests/{test_build,test_ingest_stack}.py`, `tests/test_cloud_boundary.py`

**Interfaces — produces:**

```python
# __init__.py
EXPORTS_PREFIX = "exports/"                                      # a test compares it with macrofactor.EXPORTS_PREFIX
TRIGGER_PREFIXES = (*INBOX_PREFIXES, ARCHIVE_PREFIX, EXPORTS_PREFIX)
# store.py: StoredObject gets
uploaded_at: datetime                                            # S3's LastModified, for get and head
# indexer.py
class Indexed(NamedTuple):
    outcome: Literal["indexed", "unchanged", "rebuilt"]
    rebuilt: RebuildResult | None = None
    missing: tuple[str, ...] = ()                                # known columns this export lacks, as "Food Log: Protein (g)"
    unknown: int = 0                                             # unknown columns and sheets
def index_file(store: Store, archive_key: str) -> Indexed
@dataclass(frozen=True)
class RebuildResult: workouts: int; exports: int; failed: dict[str, str]
```

- `index_file` takes keys of both archives. An export the index already knows with another ETag: full rebuild (§5.6). An export that can't be read: the error is raised, nothing is removed.
- `rebuild` goes through `archive/workouts/`, then `exports/`.
- The handler's `index` line gets `missing_columns` (a list) and `unknown_columns` (a number), only when there are any. `_loggable` also shows keys of the form `exports/<date>_<date>_<8 hex digits>.xlsx`.
- `{"command": "rebuild"}` returns `{"workouts": 3, "exports": 2, "failed": {…}}`, and the log line has the same two counts.
- `build.sh` names modules with their package (`omni_pilot_cloud/store`, `omni_pilot/macrofactor`). `ingest` gets `omni_pilot/__init__`, `omni_pilot/macrofactor`, `omni_pilot_cloud/export_file` and `omni_pilot_cloud/nutrition_index`; `server` gets nothing new. The checks in `test_build.py` follow imports in both packages.

- [ ] **Step 1: Write the failing tests**

```python
# test_indexer.py
def test_indexes_an_export(store): ...
def test_workouts_and_exports_in_any_order_equal_a_rebuild(store): ...
def test_a_write_conflict_loses_no_export(store, monkeypatch): ...            # another export is indexed right before the write
def test_an_export_with_other_content_under_the_same_key_rebuilds(store): ...
def test_an_unreadable_export_fails_and_is_left_out_of_a_rebuild(store): ...  # the other rows stay
# test_handler.py
def test_an_export_is_indexed(store, log): ...                                # one line: job "index", its key, no columns
def test_a_changed_export_is_logged_by_our_names_only(store, log): ...
    # "Protein (g)" renamed to "SECRET-VALUE": missing_columns ["Food Log: Protein (g)", "Quick Export: Protein (g)"], unknown_columns 2
def test_an_export_with_another_name_is_logged_as_a_hash(store, log): ...     # exports/SECRET-VALUE.xlsx
# test_commands.py: "3 workouts, 2 exports", "1 workout, 1 export", "0 workouts, 0 exports"
# test_ingest_stack.py: the prefixes spelled out: workouts/, manual/, archive/workouts/, exports/
# test_build.py: `omni_pilot` is in ingest with exactly the needed modules, and not in server
```

`test_logs_and_errors_hold_no_health_data` gets a case with an export: food name, figure and an unknown column hold `SECRET-VALUE`, once readable and once with it as a calorie cell. The event `exports/x.xlsx` in `test_an_unknown_event_fails` becomes `other/x.xlsx`.

- [ ] **Step 2: Run them** (FAIL), **implement**, **run** `make test-cloud && make test`. Expected: PASS.
- [ ] **Step 3: Commit** `feat: index MacroFactor exports`

---

### Task 6: Archive exports from the phone

**Files:**
- Modify: `src/omni_pilot_cloud/{__init__,archiver,handler}.py`
- Test: `tests_cloud/{test_archiver,test_handler,test_integration}.py`, `infra/tests/test_ingest_stack.py`

**Interfaces — produces:**

```python
# __init__.py
EXPORT_INBOX_PREFIX = "macrofactor/"
INBOX_PREFIXES = ("workouts/", "manual/", EXPORT_INBOX_PREFIX)
# archiver.py: Archived gets
outcome: Literal["archived", "not_newer", "already_archived", "unreadable"]
export_key: str | None = None
```

- Files under `macrofactor/` follow §4. One `put` with `if_absent=True`; a `WriteConflict` means `already_archived` and is no error. An unreadable one goes to `archive/unreadable/<SHA-256>.xlsx` with `source-key`.
- The log line of the job `archive` gets `export` with the key.

- [ ] **Step 1: Write the failing tests**

```python
# test_archiver.py
def test_an_export_is_kept_under_the_apps_name(store): ...        # same bytes, key from macrofactor.export_key
def test_two_quick_shares_are_both_kept(store): ...               # same upload key, two versions, events in both orders
def test_the_same_export_again_writes_nothing(store): ...         # already_archived, one version; also when `analyze` stored it first
def test_a_strength_only_export_is_kept(store): ...
@pytest.mark.parametrize(...)
def test_an_unreadable_export_goes_unchanged_to_unreadable(store, ...): ...    # broken, no date, text as calories; twice: one copy
# test_handler.py: `macrofactor/` is ignored, `macrofactor/macrofactor.xlsx` gives one line with "export"
# test_integration.py (deliver() runs the function for every event)
def test_two_quick_shares_both_count(store): ...                  # each has a day the other lacks
def test_a_newer_export_with_empty_cells_keeps_the_older_values(store): ...
def test_a_strength_only_export_leaves_nutrition_alone(store): ...
def test_exports_in_any_order_equal_a_rebuild(store): ...
```

- [ ] **Step 2: Run them** (FAIL), **implement**, **run** `make test-cloud`. Expected: PASS.
- [ ] **Step 3: Commit** `feat: archive MacroFactor exports from the phone`

---

### Task 7: The last line names both kinds, and `get_nutrition`

**Files:**
- Create: `src/omni_pilot_cloud/server/{data_age,nutrition,get_nutrition}.py`
- Modify: `src/omni_pilot_cloud/server/{answer,formats,periods,workouts,get_workout,list_workouts,get_workout_series,tools}.py`, `tests_cloud/helpers.py`
- Test: `tests_cloud/test_server_{answer,periods,formats,get_nutrition,app}.py`, and the last line in the existing server tests

**Interfaces — produces:**

```python
# data_age.py
@dataclass(frozen=True)
class DataAge: workouts: str | None; nutrition: str | None        # last ISO dates
def data_age(connection) -> DataAge                               # the date of the workout that started last; the last date in daily_nutrition_logs
def data_age_line(age: DataAge) -> str
# answer.py
class ReadableError(Exception): def __init__(self, text, *, age: DataAge | None = None, reason: str | None = None)
@dataclass(frozen=True)
class Section: name: str; parts: list[str | Table]                # name: what the note about left-out sections calls it (today's workout_id)
@dataclass(frozen=True)
class Notes: sections: Callable[[list[str]], str]; rows: Callable[[int], str]
def write(sections: list[Section], age: DataAge, notes: Notes = WORKOUT_NOTES) -> str     # WORKOUT_NOTES: today's texts
# formats.py
def kg(value: float | None) -> str | None                         # "80.4 kg"
def with_target(value: float | None, target: float | None) -> str | None    # "2050 (2200)", "2050"; None without a value
def month(iso_date: str) -> str                                   # "Jan 2026"
# periods.py
GroupBy = Literal["day", "week", "month"]
@dataclass(frozen=True)
class Span: first: date; last: date; so_far: bool = False         # so_far only for a week or month that has today in it
def spans(start: str | None, end: str | None, today: date, group_by: GroupBy, count: int, first_data: date) -> list[Span]
def day_ranges(days: list[date]) -> str                           # "Thu 1 Jan 2026, Sat 3 Jan 2026 to Mon 5 Jan 2026"; at most 50 ranges, then "and 12 more"
# nutrition.py
@dataclass(frozen=True)
class DayLog: ...                                                 # the columns of daily_nutrition_logs; property with_food: macros_source is not None
def days_between(connection, first: date, last: date) -> dict[date, DayLog]
def first_and_last_day(connection) -> tuple[date, date] | None
def nearest_days(connection, first: date, last: date) -> tuple[str | None, str | None]    # with data, before and after the period
def average(values: Iterable[float | None]) -> float | None       # None without a value
# get_nutrition.py
def get_nutrition(connection, today: date, start_date=None, end_date=None, group_by: GroupBy = "day") -> str
```

- The last line: `Data has arrived up to: workouts Mon 5 Jan 2026, nutrition Sun 4 Jan 2026.` Without one kind: `Data has arrived up to: workouts Mon 5 Jan 2026, no nutrition data yet.` and `Data has arrived up to: nutrition Sun 4 Jan 2026, no workouts yet.` Without both: `No data has arrived yet.` `workouts.data_until` goes. The workout tools still answer `There are no workouts in the Health Index yet.`, now with the last line.
- `spans` widens to whole weeks and months, ends at `today` at the latest, and starts with the span that has `first_data` in it when the period begins earlier. A period that begins after today is the existing "is in the future" error. `get_nutrition` calls it with `count` 7, 4 or 6, and with `today` or the last day with data, whichever is later (Review Focus 3).
- Columns, average row and the lines below the table: §7.1. `Note` is optional and has `no food logged`, `partly logged`, `steps so far` and `no data`, joined with `, `. By week and month the first columns are `Week of` or `Month`, and `Days` (`5 of 7`: full days with food, of the days in the span).
- Below the table, each only when it has something to say. First one line with `Not in the averages of calories, macros and targets: … (no food logged), … (partly logged).` and `Steps leave out ….` Then `No data: ….`, then `No data before ….`, then with more than 50 rows `41 earlier days are left out, but the averages count them. For them, call again with start_date=…, end_date=…` (weeks and months: with `group_by`, and without the part about averages).
- No data in the whole period: `No nutrition data from … to …. Nearest days with data: ….`

- [ ] **Step 1: Add `sample_week() -> bytes` to `helpers.py`**, the export behind §7.1 and §7.2, made on 4 Jan 2026. The days are in `Quick Export`, with the targets 2200, 140, 75 and 241 on every day with calories. The Food Log has only the two entries of §7.2, the lasagne as a photo meal (100 g):

| Date | kcal | Protein | Fat | Carbs | Expenditure | Weight | Trend | Steps |
| -- | -- | -- | -- | -- | -- | -- | -- | -- |
| 30 Dec | 2050 | 128 | 70 | 227 | 2410 | 80.4 | 80.6 | 8120 |
| 31 Dec | 2310 | 141 | 82 | 252 | 2408 | – | 80.6 | 10450 |
| 1 Jan | – | – | – | – | 2405 | – | 80.5 | 6200 |
| 2 Jan | 2120 | 133 | 74 | 236 | 2407 | 80.5 | 80.5 | 9030 |
| 3 Jan | 2240 | 138 | 78 | 241 | 2404 | 80.2 | 80.4 | 7500 |
| 4 Jan | 900 | 55 | 30 | 102 | 2402 | 80.1 | 80.4 | 2100 |

`connect` and `index_file_of` also take exports (`bytes`) next to workout documents.

- [ ] **Step 2: Write the failing tests**

```python
# test_server_get_nutrition.py
def test_the_sample_answer(tmp_path): ...          # today 5 Jan, with sample_run(): the complete text of §7.1 with all seven days
def test_by_week(tmp_path): ...                    # "Mon 29 Dec 2025" with "4 of 7", then "Mon 5 Jan 2026 (so far)" with "0 of 1" and gaps
def test_which_days_count(tmp_path): ...           # each row of the table in §7.1, with one day that would change the figure
def test_a_real_zero_stays_a_zero(tmp_path): ...   # 0 kcal counts in the average
def test_a_long_past_start_begins_at_the_first_data(tmp_path): ...     # 2000-01-01: 7 rows, "No data before Tue 30 Dec 2025."
def test_food_logged_ahead(tmp_path): ...          # an entry dated 6 Jan: the default period ends there
def test_fifty_rows(tmp_path): ...                 # 50 days: no note; 51: "1 earlier day is left out", and its dates give that day
def test_no_data_in_the_period_names_the_nearest_days(tmp_path): ...
def test_only_nutrition_in_the_index(tmp_path): ...     # answers, last line "no workouts yet"
def test_vitamins_and_fiber_are_never_shown(tmp_path): ...    # searchable values in those columns
# test_server_periods.py
def test_spans(): ...
    # today Mon 5 Jan: 7 days from 30 Dec; weeks from 15 Dec, the last one so far; months from Aug 2025
    # today Sun 4 Jan: the week from 29 Dec is so far. 10 to 20 Dec by week: 8 to 14 and 15 to 21 Dec
    # an end in the future ends today; a start in the future is an error; end 0001-01-05 doesn't crash
def test_day_ranges(): ...
# test_server_answer.py: the four forms of the last line; Notes of another tool are used
# test_server_app.py: get_nutrition over HTTP in both versions; group_by "year" names the choices
```

- [ ] **Step 3: Run them** (FAIL), **implement**, register the tool in `build_server`, **run** `uv run --group cloud pytest tests_cloud`. Expected: PASS.
- [ ] **Step 4: Commit** `feat: answer questions about nutrition`

---

### Task 8: `list_meals`

**Files:**
- Create: `src/omni_pilot_cloud/server/list_meals.py`
- Modify: `src/omni_pilot_cloud/server/{nutrition,formats,tools}.py`
- Test: `tests_cloud/test_server_list_meals.py`, `tests_cloud/test_server_app.py`

**Interfaces — produces:**

```python
# formats.py
def one_line(text: str, longest: int = 100) -> str                # line breaks and `|` become spaces, spaces are joined
# nutrition.py
def meals_between(connection, first: date, last: date) -> dict[date, list[sqlite3.Row]]    # by time, then by position
def last_day_with_meals(connection) -> date | None
# list_meals.py
def list_meals(connection, start_date=None, end_date=None) -> str
```

- One `Section` per day, named with the day. One of the two dates means that single day. The title has `, partly logged` for a marked day.
- `Amount` is a gap when `weight_is_placeholder` or without a weight, with the line about photos under the last table when at least one placeholder is shown. The amount of `Total` is empty, not a gap.
- A day without entries in a longer period is one line: `Thu 1 Jan 2026: no food logged`, `…: no data`, or `…: 2100 kcal logged, but no export has the single foods`.
- When no day of the period has entries, the same words are a readable error, with the nearest days that have entries.
- More than 7 days: `list_meals shows at most 7 days. Choose a shorter period.`
- Its `Notes`: `2 more days don't fit in this answer. Ask for each by date: 2026-01-03, 2026-01-04.` and `… 12 more entries don't fit in this answer.`

- [ ] **Step 1: Write the failing tests**

```python
def test_the_sample_answer(tmp_path): ...             # the complete text of §7.2, today's default
def test_one_date_is_one_day(tmp_path): ...           # as start_date and as end_date
def test_a_week_has_all_entries(tmp_path): ...        # 7 days with 20 entries each: 140 rows, no note
def test_eight_days_are_refused(tmp_path): ...
def test_days_without_food(tmp_path): ...             # all three texts, in a period and alone
def test_an_entry_is_one_row_whatever_its_name(tmp_path): ...    # "Test\nSoup | hot": "Test Soup hot"
def test_entries_are_in_order_of_time(tmp_path): ...
def test_whole_days_go_when_the_answer_is_too_long(tmp_path): ...     # at most 40,000 characters, every day shown or named
```

- [ ] **Step 2: Run them** (FAIL), **implement**, register the tool, **run** `uv run --group cloud pytest tests_cloud`. Expected: PASS.
- [ ] **Step 3: Commit** `feat: list the meals of a day or a week`

---

### Task 9: `get_fitness_trend`

**Files:**
- Create: `src/omni_pilot_cloud/server/get_fitness_trend.py`
- Modify: `src/omni_pilot_cloud/server/{workouts,tools}.py`
- Test: `tests_cloud/test_server_get_fitness_trend.py`, `tests_cloud/test_server_app.py`

**Interfaces — produces:**

```python
# workouts.py
def athlete_values(connection, column: Literal["athlete_vo2max", "athlete_resting_heart_rate"], first: date, last: date) -> dict[date, float]
    # per local day, the value of the workout that started last and has one
# get_fitness_trend.py
TrendMetric = Literal["vo2max", "resting_heart_rate", "trend_weight"]
def get_fitness_trend(connection, today: date, metrics: list[TrendMetric] | None = None, start_date=None, end_date=None,
                      group_by: Literal["week", "month"] = "week") -> str
```

- `spans` with `count` 26 or 6. `first_data` is the first day that has a value of a metric asked for.
- VO₂max with one decimal, resting heart rate as a whole number, trend weight with `kg`. Columns only for the metrics asked for. The line about units and Watch Workouts names only the shown ones.
- A metric without a value in the period: `Trend weight: not recorded in this period.` Without any: a readable error with the last line. An empty list counts as not given.

- [ ] **Step 1: Write the failing tests**

```python
def test_by_week(tmp_path): ...
    # two workouts on one day (41.0, then 42.0), one two days later (43.0) and trend weights: that week shows 42.5; the complete text
def test_a_later_workout_without_a_value_does_not_hide_the_earlier_one(tmp_path): ...
def test_an_old_workout_exported_late_keeps_its_own_day(tmp_path): ...
def test_by_month(tmp_path): ...
def test_a_week_without_a_figure_has_gaps(tmp_path): ...
def test_only_trend_weight_needs_no_workout(tmp_path): ...
def test_metrics(tmp_path): ...                       # [] like None; one metric: one column; a metric without a value is named
def test_a_long_past_start_begins_at_the_first_data(tmp_path): ...
```

- [ ] **Step 2: Run them** (FAIL), **implement**, register the tool, **run** `uv run --group cloud pytest tests_cloud`. Expected: PASS.
- [ ] **Step 3: Commit** `feat: show how VO₂max, resting heart rate and trend weight develop`

---

### Task 10: The whole chain, instructions and documentation

**Files:**
- Modify: `src/omni_pilot_cloud/server/tools.py`, `tests_cloud/{test_integration,test_server_app}.py`, `README.md`, `CLAUDE.md`

- [ ] **Step 1: Write the failing tests**

```python
# test_integration.py, over HTTP with a token
def test_from_a_shared_export_to_the_answer(...): ...
    # share an export: get_nutrition and list_meals answer with it. Share a newer one with empty cells and one more day:
    # the old values and the new day are both there. Share a strength-only one: the same answer
# test_server_app.py
def test_lists_six_read_only_tools(app, version): ...            # names, readOnlyHint, only workout_id of the series required
# test_log_lines and test_logs_hold_nothing_private also call the three new tools
```

- [ ] **Step 2: Rewrite `INSTRUCTIONS`:**

```
The user's workouts recorded by Apple Watch (heart rate, heart rate zones, pace, power, splits, interval steps, VO₂max) and \
nutrition logged in MacroFactor (calories, protein, fat, carbs, targets, expenditure, body weight, steps, meals). Read-only.
Answers hold figures without a verdict on them.
Heart rate zones are numbered 1 to 5, as in the Fitness app. Zone 3+ Time is the time in zone 3 and above.
Durations are min:s or h:min:s. Dates and times of day are the workout's own local time.
"not recorded" and "–" mean that a figure is missing, not that it is zero.
"no food logged" means that MacroFactor has the day without food. "no data" means that no export has arrived for the day.
Averages of calories, macros and targets leave out days without food and a partly logged day. The answer names them.
The last line of an answer says up to which day workouts and nutrition have arrived. Mention it only when it matters: the \
data ends before the period the user asked about, or the user asks about today.
```

- [ ] **Step 3: Implement what is missing, run** `make test && make test-cloud && make lint`. Expected: PASS.
- [ ] **Step 4: README.** The two cloud sections cover exports and nutrition: what happens to a shared export, example questions, the three tools, the new last line, `make rebuild-index` with exports.
- [ ] **Step 5: CLAUDE.md.** The new modules, tables, triggers and tools, the data flow, `build.sh` with `omni_pilot/macrofactor.py`, and as invariants: rank and "an empty cell never replaces a value", merged and worked-out tables apart, `made_at` never from `openpyxl`, which export decides `partly_logged` and `steps_unfinished`, the skills skip a renamed column, `Notes` per tool. Correct the sentence that answers never hold calories: calories burned in a workout.
- [ ] **Step 6: Commit** `docs: describe nutrition and trends in the cloud backend`

---

### Task 11: Deploy and live check

**Files:**
- Modify: `docs/specs/2026-12-24-nutrition-and-trends-design.md` (only results, without private values)

- [ ] **Step 1: Check the whole branch.** `make test && make test-cloud && make lint`, then search the diff against `main` for the user's name, email address, domain, IDs and anything from the real exports.
- [ ] **Step 2: Run `make infra-diff`** and show it to the user. Expected: two more triggers and new code for `ingest`, new code for `server`, no change to roles or to `OmniPilotData`. **Stop until the user agrees.**
- [ ] **Step 3: Deploy** with `make infra-deploy`, then `make rebuild-index` right away: until it's done, the server only answers that the index has to be rebuilt.
- [ ] **Step 4: Measure.** Take duration and maximum memory of the rebuild from the function's log. If memory use is over 70% of 512 MB, or the run took over 3 minutes, propose more memory to the user. Write both figures into BAR-148.
- [ ] **Step 5: Ask the user** for one real export that isn't in `exports/` yet, and for the go-ahead to copy it to `macrofactor/macrofactor.xlsx`. It stays in the Raw Archive forever. Check the archived bytes, the index and both log lines.
- [ ] **Step 6: Ask in Claude:** the last days, the meals of one day, one trend. The user compares the days with MacroFactor.
- [ ] **Step 7: Read both functions' logs** for anything that shouldn't be there.
- [ ] **Step 8: Record** in the design doc what the check showed and commit `docs: record the live check`.
