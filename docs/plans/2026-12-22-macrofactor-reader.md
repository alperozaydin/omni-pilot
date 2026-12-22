# One MacroFactor Reader and One Export Naming Rule: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One module reads all six sheets of a MacroFactor export by column name, reports changed columns and names files in `exports/`; the app uses it without any change in its results.

**Architecture:** The new `src/omni_pilot/macrofactor.py` depends on `openpyxl` and the standard library only. `parser.py` keeps the app's functions and builds them on the reader; `sync.py` and `cli.py` use the new naming rule. The backend (BAR-148 and later) will import only `macrofactor.py`.

**Tech Stack:** Python 3.14, openpyxl, pytest, uv, ruff.

**Spec:** `docs/specs/2026-12-22-macrofactor-reader-design.md`

## Global Constraints

- `macrofactor.py` imports nothing from `omni_pilot` and never loads `requests`.
- No new packages: `pyproject.toml` dependencies and `requirements.txt` stay as they are.
- An empty cell is `None` in the reader's records, never zero.
- `FoodEntry` keeps its exact fields, field order and values.
- The repo is public: only made-up foods, exercises, dates and figures in code, tests, docs and commits. No domain, no email address, nothing copied from real exports or from the Linear tickets.
- Error messages name the sheet, row and column, never the cell's value: in the cloud they end up in logs and emails.
- No test sends a request to S3, USDA or Gemini.
- Commit messages are one line. Never use bare `git stash` (the stack is shared with other worktrees).

## Review Focus

1. **Text in a number cell:** the error must not repeat the text, which may be a health value (Task 2).
2. **A header with empty trailing cells, or a row shorter than the header:** no unknown column with an empty name, and missing cells are `None` (Task 2).
3. **A date as text with a time (`2026-01-05 00:00:00`) or as a real date cell in any sheet:** the same ISO date (Task 2).
4. **`Active Program` rows in an unexpected order, such as a day before any cycle:** the other sheets are still read (Task 4).
5. **`push --export` with several files, one without dates:** the others are still uploaded (Task 5).

## Files

| File | Responsibility |
| -- | -- |
| `src/omni_pilot/macrofactor.py` (new) | Reading the six sheets, column reports, export names |
| `src/omni_pilot/parser.py` | The app's functions, on top of the reader |
| `src/omni_pilot/sync.py`, `cli.py` | Upload with the new naming rule; `analyze` with a strength-only export |
| `tests/helpers.py` | MacroFactor's header rows and builders for made-up workbooks |
| `tests/test_macrofactor.py` (new) | Reader and naming tests |

---

### Task 1: Made-up workbooks with MacroFactor's real layout

The app finds columns by name after Task 6, so test workbooks need full header rows. This task also frees the tests from the private `data/MacroFactor-example.xlsx`, so there is a complete safety net before any code changes.

**Files:**
- Modify: `tests/helpers.py`, `tests/test_parser.py`, `tests/test_cli.py`, `tests/test_integration.py`

**Interfaces:**
- Produces, in `tests/helpers.py`:
  - `NUTRIENT_HEADERS` (51 names), `FOOD_LOG_HEADERS` (61), `QUICK_EXPORT_HEADERS` (64), `WORKOUT_LOG_HEADERS` (12), `MUSCLE_GROUPS` (22 names): `list[str]`
  - `sheet(headers: list[str], *rows: dict[str, object]) -> list[list]`: the header row, then one row per dict in header order, `None` where the dict has no value; a key that is not in `headers` raises `KeyError`
  - `write_workbook(path, sheets: dict[str, list[list]]) -> str`: sheets in the given order; returns the path as text
  - `write_food_log(path, rows: list[list], headers: list[str] = FOOD_LOG_HEADERS) -> str`
  - `write_example_export(path) -> str`

- [ ] **Step 1: Add the headers and builders to `tests/helpers.py`**

```python
NUTRIENT_HEADERS = [
    "Alcohol (g)", "B12, Cobalamin (mcg)", "B1, Thiamine (mg)", "B2, Riboflavin (mg)", "B3, Niacin (mg)",
    "B5, Pantothenic Acid (mg)", "B6, Pyridoxine (mg)", "Caffeine (mg)", "Calcium (mg)", "Cholesterol (mg)",
    "Choline (mg)", "Copper (mg)", "Cysteine (g)", "Monounsaturated Fat (g)", "Polyunsaturated Fat (g)",
    "Saturated Fat (g)", "Trans Fat (g)", "Fiber (g)", "Folate (mcg)", "Histidine (g)", "Iron (mg)",
    "Isoleucine (g)", "Leucine (g)", "Lysine (g)", "Magnesium (mg)", "Manganese (mg)", "Methionine (g)",
    "Omega-3 ALA (g)", "Omega-3 DHA (g)", "Omega-3 EPA (g)", "Omega-3 (g)", "Omega-6 (g)", "Phenylalanine (g)",
    "Phosphorus (mg)", "Potassium (mg)", "Selenium (mcg)", "Sodium (mg)", "Starch (g)", "Sugars (g)",
    "Sugars Added (g)", "Threonine (g)", "Tryptophan (g)", "Tyrosine (g)", "Valine (g)", "Vitamin A (mcg)",
    "Vitamin C (mg)", "Vitamin D (mcg)", "Vitamin E (mg)", "Vitamin K (mcg)", "Water (g)", "Zinc (mg)",
]
FOOD_LOG_HEADERS = [
    "Date", "Time", "Food Name", "Serving Size", "Serving Qty", "Serving Weight (g)",
    "Calories (kcal)", "Fat (g)", "Carbs (g)", "Protein (g)", *NUTRIENT_HEADERS,
]
QUICK_EXPORT_HEADERS = [
    "Date", "Expenditure", "Trend Weight (kg)", "Weight (kg)", "Calories (kcal)", "Protein (g)", "Fat (g)",
    "Carbs (g)", "Target Calories (kcal)", "Target Protein (g)", "Target Fat (g)", "Target Carbs (g)", "Steps",
    *NUTRIENT_HEADERS,
]
WORKOUT_LOG_HEADERS = [
    "Date", "Workout Duration", "Workout", "Exercise", "Exercise Base Weight (kg)", "Set Type", "Weight (kg)",
    "Reps", "RIR", "Duration", "Distance short (m)", "Distance long (km)",
]
MUSCLE_GROUPS = [
    "Chest", "Quads", "Upper Back", "Glutes", "Lats", "Hamstrings", "Biceps", "Triceps", "Front Delts",
    "Side Delts", "Lower Back", "Abs", "Calves", "Upper Traps", "Rear Delts", "Forearms", "Obliques",
    "Abductors", "Adductors", "Neck", "Tibialis", "Serratus",
]
```

`write_strength_export` keeps its session (`2026-10-04`, `Test Workout`, `Test Squat`, 50 kg, 8 reps) but uses `WORKOUT_LOG_HEADERS`, a duration of `3000.0`, set type `Standard Set` and RIR `2.0`.

`write_example_export` writes a `Food Log` with these four rows and a `Quick Export` with `Expenditure` 500.0 on `datetime(2026, 8, 1)` and `datetime(2026, 8, 2)`:

```python
["2026-08-01", "08:00", "Boiled Eggs", "egg", 3, 56, 260.0, 17.8, 1.8, 21.2]
["2026-08-01", "13:00", "Rice, Cooked", "g", 200, 1, 260.0, 0.6, 56.0, 5.4]
["2026-08-02", "08:00", "Boiled Eggs", "egg", 2, 56, 174.0, 11.9, 1.2, 14.1]
["2026-08-02", "20:00", "Quick Add", "serving", 1, 0, 300.0, 10.0, 40.0, 12.0]
```

- [ ] **Step 2: Move the tests off the private file**
  - `test_parser.py`: the three `test_parses_real_xlsx`, `test_computes_total_weight` and `test_skips_entries_with_no_food_name` tests become the two below; `test_reads_real_export` is dropped (the neighbouring tests cover it). `test_export_without_fiber_column_has_no_logged_fiber` writes its rows with `headers=FOOD_LOG_HEADERS[:10]`. `_write_export` stays.
  - `test_cli.py`: `TestCLIAnalyze` gets an autouse fixture that sets `self.export = write_example_export(tmp_path / "example.xlsx")`; it replaces the path in all nine places.
  - `test_integration.py`: no `skipif`; the workbook comes from `write_example_export`; the counts become 4 entries and 3 foods.

```python
def test_food_entry_has_exactly_these_fields_and_values(tmp_path):
    """The custom-foods skill compares whole entries, so nothing here may change."""
    row = ["2026-01-05", "08:00", " Test Porridge ", "bowl", 2, 150, 320.0, 6.0, None, 12.0]
    [entry] = parse_food_log(write_food_log(tmp_path / "export.xlsx", [row]))
    assert list(entry.items()) == [
        ("date", "2026-01-05"), ("time", "08:00"), ("food_name", "Test Porridge"), ("serving_size", "bowl"),
        ("serving_qty", 2.0), ("serving_weight_g", 150.0), ("total_weight_g", 300.0), ("calories_kcal", 320.0),
        ("protein_g", 12.0), ("fat_g", 6.0), ("carbs_g", 0.0), ("fiber_g", None), ("weight_is_placeholder", False),
    ]

def test_skips_entries_with_no_food_name(tmp_path):
    rows = [food_row("Test Porridge"), food_row(None), food_row("  ")]
    entries = parse_food_log(write_food_log(tmp_path / "export.xlsx", rows))
    assert [e["food_name"] for e in entries] == ["Test Porridge"]
```

- [ ] **Step 3: Run the whole suite against the unchanged app code**

Run: `uv run pytest -q; grep -rn "MacroFactor-example" tests`
Expected: 0 failed, 0 skipped; `grep` finds nothing.

- [ ] **Step 4: Commit**

```bash
git add tests && git commit -m "test: use made-up MacroFactor workbooks with the full column layout"
```

---

### Task 2: The reader for `Food Log` and `Quick Export`, with column reports

**Files:**
- Create: `src/omni_pilot/macrofactor.py`, `tests/test_macrofactor.py`
- Modify: `src/omni_pilot/parser.py` (only `is_placeholder_weight` and its constants move out)

**Interfaces:**
- Consumes: the headers, `sheet` and `write_workbook` from Task 1.
- Produces, in `omni_pilot.macrofactor`:
  - `MacroFactorError(ValueError)`: a cell the reader can't use, or (Task 6) a missing column
  - Sheet names: `FOOD_LOG_SHEET`, `QUICK_EXPORT_SHEET`, `WORKOUT_LOG_SHEET`, `MUSCLE_SETS_SHEET`, `MUSCLE_VOLUME_SHEET`, `PROGRAM_SHEET`
  - `is_placeholder_weight(...)` with its two constants, moved from `parser.py` unchanged; `parser.py` re-exports it (`from omni_pilot.macrofactor import is_placeholder_weight as is_placeholder_weight`)
  - Records, all `TypedDict`, in this field order:
    - `NutritionDay`: `date: str | None`; `expenditure_kcal, trend_weight_kg, weight_kg, calories_kcal, protein_g, fat_g, carbs_g, target_calories_kcal, target_protein_g, target_fat_g, target_carbs_g, steps: float | None`
    - `FoodRow`: `date, time, food_name, serving_size: str | None`; `serving_qty, serving_weight_g, total_weight_g, calories_kcal, protein_g, fat_g, carbs_g, fiber_g: float | None`; `weight_is_placeholder: bool`
  - `@dataclass MacroFactorExport`: `days: list[NutritionDay]`, `foods: list[FoodRow]`, `sessions: list`, `muscle_groups: list`, `program: None` (the last three are typed and filled in Tasks 3 and 4), `missing_columns: dict[str, list[str]]`, `unknown_columns: dict[str, list[str]]`, `unknown_sheets: list[str]`
  - `read_export(file_bytes: bytes) -> MacroFactorExport`
  - `read_food_log(file: str | BinaryIO) -> tuple[list[FoodRow], list[str]]`: the rows and the missing known columns; reads only that sheet
  - `read_quick_export(file: str | BinaryIO) -> list[NutritionDay]`: reads only that sheet

- [ ] **Step 1: Write the failing tests** in `tests/test_macrofactor.py`

```python
FOOD = {
    "Date": "2026-01-05", "Time": "08:00", "Food Name": "Test Porridge", "Serving Size": "bowl",
    "Serving Qty": 2.0, "Serving Weight (g)": 150.0, "Calories (kcal)": 320.0, "Fat (g)": 6.0,
    "Carbs (g)": 54.0, "Protein (g)": 12.0, "Fiber (g)": 8.0, "Iron (mg)": 3.0,
}
FOOD_RECORD = {
    "date": "2026-01-05", "time": "08:00", "food_name": "Test Porridge", "serving_size": "bowl",
    "serving_qty": 2.0, "serving_weight_g": 150.0, "total_weight_g": 300.0, "calories_kcal": 320.0,
    "protein_g": 12.0, "fat_g": 6.0, "carbs_g": 54.0, "fiber_g": 8.0, "weight_is_placeholder": False,
}

@pytest.fixture
def read(tmp_path):
    """read({"Food Log": rows, …}) → the export read from a workbook with these sheets."""
    return lambda sheets: read_export(Path(write_workbook(tmp_path / "export.xlsx", sheets)).read_bytes())

def test_reads_a_food_row(read):
    export = read({"Food Log": sheet(FOOD_LOG_HEADERS, FOOD)})
    assert export.foods == [FOOD_RECORD]
    assert (export.missing_columns, export.unknown_columns, export.unknown_sheets) == ({}, {}, [])

def test_reads_a_day(read):
    row = {"Date": datetime(2026, 1, 5), "Expenditure": 2400.0, "Trend Weight (kg)": 70.5, "Weight (kg)": 70.0,
           "Calories (kcal)": 2200.0, "Protein (g)": 120.0, "Fat (g)": 70.0, "Carbs (g)": 260.0,
           "Target Calories (kcal)": 2300.0, "Target Protein (g)": 130.0, "Target Fat (g)": 75.0,
           "Target Carbs (g)": 270.0, "Steps": 9000.0}
    [day] = read({"Quick Export": sheet(QUICK_EXPORT_HEADERS, row)}).days
    assert day == {
        "date": "2026-01-05", "expenditure_kcal": 2400.0, "trend_weight_kg": 70.5, "weight_kg": 70.0,
        "calories_kcal": 2200.0, "protein_g": 120.0, "fat_g": 70.0, "carbs_g": 260.0,
        "target_calories_kcal": 2300.0, "target_protein_g": 130.0, "target_fat_g": 75.0,
        "target_carbs_g": 270.0, "steps": 9000.0,
    }

def test_empty_cells_stay_empty(read):
    export = read({"Food Log": sheet(FOOD_LOG_HEADERS, {"Date": "2026-01-05", "Serving Qty": 2.0}),
                   "Quick Export": sheet(QUICK_EXPORT_HEADERS, {"Date": datetime(2026, 1, 5)})})
    [food], [day] = export.foods, export.days
    assert {k: v for k, v in food.items() if v is not None} == {
        "date": "2026-01-05", "serving_qty": 2.0, "weight_is_placeholder": False}   # kept without a name
    assert {k: v for k, v in day.items() if v is not None} == {"date": "2026-01-05"}

def test_a_logged_zero_stays_zero(read):
    [food] = read({"Food Log": sheet(FOOD_LOG_HEADERS, {**FOOD, "Fiber (g)": 0.0})}).foods
    assert food["fiber_g"] == 0.0

def test_columns_can_move(read):
    assert read({"Food Log": sheet(FOOD_LOG_HEADERS[::-1], FOOD)}).foods == [FOOD_RECORD]

def test_a_renamed_column_is_reported_twice_and_the_rest_is_read(read):
    headers = ["Energy (kcal)" if h == "Calories (kcal)" else h for h in FOOD_LOG_HEADERS]
    row = {("Energy (kcal)" if k == "Calories (kcal)" else k): v for k, v in FOOD.items()}
    export = read({"Food Log": sheet(headers, row)})
    assert export.missing_columns == {"Food Log": ["Calories (kcal)"]}
    assert export.unknown_columns == {"Food Log": ["Energy (kcal)"]}
    assert export.foods == [{**FOOD_RECORD, "calories_kcal": None}]

def test_a_missing_nutrient_column_is_reported_although_it_is_not_read(read):
    headers = [h for h in QUICK_EXPORT_HEADERS if h != "Zinc (mg)"]
    assert read({"Quick Export": sheet(headers)}).missing_columns == {"Quick Export": ["Zinc (mg)"]}

def test_missing_and_blank_sheets_mean_no_data(read):
    export = read({"Food Log": []})
    assert (export.foods, export.days, export.missing_columns) == ([], [], {})

def test_an_unknown_sheet_is_reported(read):
    assert read({"Food Log": sheet(FOOD_LOG_HEADERS), "Sleep": [["Date"]]}).unknown_sheets == ["Sleep"]

def test_rows_without_any_value_are_skipped(read):
    rows = sheet(FOOD_LOG_HEADERS, {}, FOOD, {"Food Name": "  "})
    assert read({"Food Log": rows}).foods == [FOOD_RECORD]

def test_placeholder_weight_is_marked(read):
    row = {**FOOD, "Serving Qty": 1.0, "Serving Weight (g)": 100.0, "Carbs (g)": 90.0, "Fat (g)": 30.0}
    assert read({"Food Log": sheet(FOOD_LOG_HEADERS, row)}).foods[0]["weight_is_placeholder"] is True

# Review Focus 1
def test_text_in_a_number_cell_is_an_error_without_the_value(read):
    with pytest.raises(MacroFactorError) as exc:
        read({"Food Log": sheet(FOOD_LOG_HEADERS, FOOD, {**FOOD, "Calories (kcal)": "about 731"})})
    assert str(exc.value) == 'Food Log, row 3: "Calories (kcal)" is not a number'
    assert exc.value.__cause__ is None and exc.value.__suppress_context__

# Review Focus 2
def test_empty_header_cells_and_short_rows(read):
    export = read({"Food Log": [[*FOOD_LOG_HEADERS, None, "  "], ["2026-01-05", "08:00", "Test Porridge"]]})
    assert export.unknown_columns == {}
    assert export.foods[0]["food_name"] == "Test Porridge" and export.foods[0]["calories_kcal"] is None

# Review Focus 3
@pytest.mark.parametrize("cell", ["2026-01-05", "2026-01-05 00:00:00", datetime(2026, 1, 5, 8), date(2026, 1, 5)])
def test_every_kind_of_date_cell_gives_the_iso_date(read, cell):
    export = read({"Food Log": sheet(FOOD_LOG_HEADERS, {**FOOD, "Date": cell}),
                   "Quick Export": sheet(QUICK_EXPORT_HEADERS, {"Date": cell})})
    assert export.foods[0]["date"] == export.days[0]["date"] == "2026-01-05"

def test_text_that_is_no_date_is_an_error(read):
    with pytest.raises(MacroFactorError, match='Quick Export, row 2: "Date" is not a date'):
        read({"Quick Export": sheet(QUICK_EXPORT_HEADERS, {"Date": "yesterday"})})

def test_importing_the_reader_does_not_load_requests():
    code = "import sys, omni_pilot.macrofactor; sys.exit('requests' in sys.modules)"
    src = Path(__file__).parent.parent / "src"
    assert subprocess.run([sys.executable, "-c", code], env={**os.environ, "PYTHONPATH": str(src)}).returncode == 0
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_macrofactor.py -q`
Expected: collection error, `No module named 'omni_pilot.macrofactor'`.

- [ ] **Step 3: Implement `macrofactor.py`**
  - The known columns are the header lists of Task 1, written out again in the module (tests must not import them from there, or a typo would go unnoticed). The 51 nutrient names are one shared tuple.
  - One private table helper serves every tabular sheet: it takes the workbook and the sheet name, reads the first row as headers (stripped, blank ones ignored, the first of two equal ones wins), and gives the rows that hold a value as dicts by header together with their row number in the sheet. It returns `None` for a missing sheet or a blank header row. Missing columns come in known order, unknown ones in file order.
  - Cell conversion: blank text counts as empty. Numbers go through `float`, so `"12.5"` is 12.5. Dates: `datetime`/`date` cells, or text whose first 10 characters `date.fromisoformat` accepts. Errors are raised `from None`, so the traceback doesn't show the value. Text stays as it is, except that names (`food_name`) are stripped.
  - `weight_is_placeholder` uses 0 for empty figures, as `parse_food_log` does today.
  - Workbooks open with `read_only=True` and are closed in a `finally`.

- [ ] **Step 4: Run the tests and lint**

Run: `uv run pytest -q && make lint`
Expected: PASS, no lint errors.

- [ ] **Step 5: Commit**

```bash
git add src tests && git commit -m "feat: read MacroFactor's food and daily sheets by column name and report changed columns"
```

---

### Task 3: Strength Sessions and muscle groups

**Files:**
- Modify: `src/omni_pilot/macrofactor.py`, `tests/test_macrofactor.py`

**Interfaces:**
- Consumes: the table helper, cell conversion and `MacroFactorExport` from Task 2.
- Produces:
  - `StrengthSet`: `exercise, exercise_raw, superset, set_type: str | None`; `weight_kg, reps, rir, base_weight_kg: float | None`; `duration: str | float | None`; `distance_short_m, distance_long_km: float | None`
  - `StrengthSession`: `date, workout: str | None`; `duration_s: float | None`; `sets: list[StrengthSet]`
  - `MuscleGroupDay`: `date: str | None`; `muscle_group: str`; `sets, volume_kg: float | None`
  - `MacroFactorExport.sessions: list[StrengthSession]`, `.muscle_groups: list[MuscleGroupDay]`
  - `split_superset(raw: str) -> tuple[str, str | None]` (used again in Task 4)

- [ ] **Step 1: Write the failing tests**

```python
def set_row(exercise, workout="Test Plan (Day A)", duration=3000.0, date="2026-01-05", **cells):
    return {"Date": date, "Workout Duration": duration, "Workout": workout, "Exercise": exercise,
            "Set Type": "Standard Set", "Weight (kg)": 40.0, "Reps": 8.0, "RIR": 2.0, **cells}

def test_reads_a_session_with_interleaved_supersets(read):
    rows = [set_row("Test Row ∈ SS1", **{"Set Type": "Warm-Up Set", "RIR": None}),
            set_row("Test Press ∈ SS1"), set_row("Test Row ∈ SS1", **{"Weight (kg)": 0.0}),
            set_row("Test Plank", **{"Weight (kg)": None, "Duration": "00:45"})]
    [session] = read({"Workout Log": sheet(WORKOUT_LOG_HEADERS, *rows)}).sessions
    assert (session["date"], session["workout"], session["duration_s"]) == ("2026-01-05", "Test Plan (Day A)", 3000.0)
    assert session["sets"][0] == {
        "exercise": "Test Row", "exercise_raw": "Test Row ∈ SS1", "superset": "SS1", "set_type": "Warm-Up Set",
        "weight_kg": 40.0, "reps": 8.0, "rir": None, "base_weight_kg": None, "duration": None,
        "distance_short_m": None, "distance_long_km": None,
    }
    assert [(s["exercise"], s["superset"], s["weight_kg"], s["duration"]) for s in session["sets"][1:]] == [
        ("Test Press", "SS1", 40.0, None), ("Test Row", "SS1", 0.0, None), ("Test Plank", None, None, "00:45")]

@pytest.mark.parametrize("second", [{"workout": "Test Plan (Day B)"}, {"duration": 1200.0}, {"date": "2026-01-06"}])
def test_sessions_differ_by_date_name_or_duration_and_keep_the_file_order(read, second):
    rows = [set_row("Z Squat"), set_row("A Curl", **second), set_row("Z Lunge")]
    sessions = read({"Workout Log": sheet(WORKOUT_LOG_HEADERS, *rows)}).sessions
    assert [[s["exercise"] for s in session["sets"]] for session in sessions] == [["Z Squat", "Z Lunge"], ["A Curl"]]

def test_a_missing_strength_column_is_reported_and_the_rest_is_read(read):
    headers = ["Tempo" if h == "Exercise" else h for h in WORKOUT_LOG_HEADERS]
    row = {k: v for k, v in set_row("x").items() if k != "Exercise"}
    export = read({"Workout Log": sheet(headers, row)})
    assert export.missing_columns == {"Workout Log": ["Exercise"]}
    assert export.unknown_columns == {"Workout Log": ["Tempo"]}
    [strength_set] = export.sessions[0]["sets"]
    assert strength_set["exercise"] is None and strength_set["exercise_raw"] is None and strength_set["reps"] == 8.0

def test_joins_both_muscle_group_sheets(read):
    day = datetime(2026, 1, 5)
    export = read({
        "Muscle Groups - Sets": sheet(["Date", *(f"{g} (sets)" for g in MUSCLE_GROUPS)],
                                      {"Date": day, "Chest (sets)": 4.0, "Lats (sets)": 1.5}),
        "Muscle Groups - Volume": sheet(["Date", *(f"{g} (kg)" for g in MUSCLE_GROUPS)],
                                        {"Date": day, "Chest (kg)": 900.0}),
    })
    assert len(export.muscle_groups) == 22 and export.missing_columns == {}
    assert [m for m in export.muscle_groups if m["sets"] is not None] == [
        {"date": "2026-01-05", "muscle_group": "Chest", "sets": 4.0, "volume_kg": 900.0},
        {"date": "2026-01-05", "muscle_group": "Lats", "sets": 1.5, "volume_kg": None},
    ]

def test_one_muscle_group_sheet_alone_is_enough(read):
    rows = sheet(["Date", *(f"{g} (kg)" for g in MUSCLE_GROUPS)], {"Date": datetime(2026, 1, 5), "Neck (kg)": 5.0})
    export = read({"Muscle Groups - Volume": rows})
    assert {"date": "2026-01-05", "muscle_group": "Neck", "sets": None, "volume_kg": 5.0} in export.muscle_groups
    assert export.missing_columns == {}
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_macrofactor.py -q`
Expected: the new tests FAIL (`sessions` and `muscle_groups` are empty).

- [ ] **Step 3: Implement**
  - Sessions: a dict keyed by (date, workout, duration), in the order the keys first appear.
  - `split_superset`: split at the last `∈`; without one, or with nothing on either side, the whole text is the name and the superset is `None`. Names are stripped, `exercise_raw` is the cell's text.
  - `Duration` has no unit in its header and is empty in every export seen so far, so its value is kept as it comes: a number, or the cell as text.
  - Muscle groups: one dict keyed by (date, group), filled from both sheets; dates in file order, groups in the known order. A group whose column is missing in both sheets gets no record.

- [ ] **Step 4: Run the tests and lint**

Run: `uv run pytest -q && make lint`
Expected: PASS, no lint errors.

- [ ] **Step 5: Commit**

```bash
git add src tests && git commit -m "feat: read strength sessions and muscle groups from MacroFactor exports"
```

---

### Task 4: The nested `Active Program` sheet

**Files:**
- Modify: `src/omni_pilot/macrofactor.py`, `tests/test_macrofactor.py`

**Interfaces:**
- Consumes: `split_superset`, `MacroFactorExport`.
- Produces:
  - `ProgramSet`: `set_type, rep_range, rir, rest: str | float | None`
  - `ProgramExercise`: `exercise, exercise_raw, superset, skipped, notes: str | None`; `sets: list[ProgramSet]` (`skipped` is MacroFactor's text, `Yes` or `No`)
  - `ProgramDay`: `name: str | None`; `exercises: list[ProgramExercise]`
  - `ProgramCycle`: `name: str`; `days: list[ProgramDay]`
  - `ProgramBlock`: `name: str | None`; `cycles: list[ProgramCycle]`
  - `Program`: `name, cycle_count, deload: str | None`; `blocks: list[ProgramBlock]`
  - `MacroFactorExport.program: Program | None`

- [ ] **Step 1: Write the failing tests**

```python
LABELS = ["Program: Test Plan: Base", "Cycles: 2", "Deload: None", "Color: Blue", "Icon: Star"]

def cycle(n, sets=2):
    return [f"Cycle {n}", "Exercise", "Skipped", "Notes",
            *(f"Set {i} {part}" for i in range(1, sets + 1) for part in ("Type", "Rep Range", "RIR", "Rest"))]

def test_reads_the_nested_program(read):
    export = read({"Active Program": [
        LABELS, ["Block 1"], cycle(1),
        ["Day A @ Gym", "Test Squat ∈ SS1", "No", "slow", "Standard Set", "5 - 8", 2.0, None, "Failure Set", "9+", "0 - 1"],
        [None, "Test Row ∈ SS1", "Yes", None, "Standard Set", "8 - 12", 1.0],
        ["Rest"],
        cycle(2), ["Rest"],
    ]})
    program = export.program
    assert (program["name"], program["cycle_count"], program["deload"]) == ("Test Plan: Base", "2", "None")
    [block] = program["blocks"]
    assert block["name"] == "Block 1" and [c["name"] for c in block["cycles"]] == ["Cycle 1", "Cycle 2"]
    day, rest = block["cycles"][0]["days"]
    assert rest == {"name": "Rest", "exercises": []}
    assert day["name"] == "Day A @ Gym"
    assert day["exercises"] == [
        {"exercise": "Test Squat", "exercise_raw": "Test Squat ∈ SS1", "superset": "SS1", "skipped": "No", "notes": "slow",
         "sets": [{"set_type": "Standard Set", "rep_range": "5 - 8", "rir": 2.0, "rest": None},
                  {"set_type": "Failure Set", "rep_range": "9+", "rir": "0 - 1", "rest": None}]},
        {"exercise": "Test Row", "exercise_raw": "Test Row ∈ SS1", "superset": "SS1", "skipped": "Yes", "notes": None,
         "sets": [{"set_type": "Standard Set", "rep_range": "8 - 12", "rir": 1.0, "rest": None}]},
    ]
    assert (export.missing_columns, export.unknown_columns) == ({}, {})

def test_a_program_with_five_sets_has_no_unknown_columns(read):
    row = ["Day A", "Test Squat", "No", None, *(["Standard Set", "5 - 8", 2.0, None] * 5)]
    export = read({"Active Program": [LABELS, ["Block 1"], cycle(1, sets=5), row]})
    assert len(export.program["blocks"][0]["cycles"][0]["days"][0]["exercises"][0]["sets"]) == 5
    assert export.unknown_columns == {}

def test_empty_labels_mean_no_active_program(read):
    export = read({"Active Program": [["Program:", "Cycles:", "Deload:", "Color:", "Icon:"]]})
    assert export.program is None and export.missing_columns == {}

def test_changed_program_columns_are_reported_once(read):
    changed = [{"Notes": "Comment", "Set 2 RIR": "Set 2 Effort"}.get(h, h) for h in cycle(1)]
    export = read({"Active Program": [["Program: Test Plan", "Cycles: 2", "Deload: None", "Color: Blue"],
                                      ["Block 1"], changed, ["Rest"], ["Cycle 2", *changed[1:]], ["Rest"]]})
    assert export.missing_columns == {"Active Program": ["Icon", "Notes", "Set 2 RIR"]}
    assert export.unknown_columns == {"Active Program": ["Comment", "Set 2 Effort"]}

# Review Focus 4
def test_an_unexpected_program_layout_does_not_stop_the_other_sheets(read):
    export = read({"Active Program": [LABELS, ["Day A", "Test Squat"], cycle(1), [None, "Test Row", "No"]],
                   "Food Log": sheet(FOOD_LOG_HEADERS, FOOD)})
    assert export.foods == [FOOD_RECORD]
    [block] = export.program["blocks"]
    assert block["name"] is None
    assert [e["exercise"] for e in block["cycles"][0]["days"][0]["exercises"]] == ["Test Row"]
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_macrofactor.py -k program -q`
Expected: FAIL (`program` is `None`).

- [ ] **Step 3: Implement**, going through the rows once:
  1. First row: each cell is `label: value`, split at the first colon. Known labels: `Program`, `Cycles`, `Deload`, `Color`, `Icon`. An empty value is `None`.
  2. `Block N` in the first cell starts a block.
  3. `Cycle N` in the first cell starts a cycle and makes this row the header for the rows below. Without a block before it, it gets a block named `None`.
  4. Below a cycle header, any other text in the first cell starts a day. An exercise in a day row, or in a row with an empty first cell, belongs to the current day; without a day before it, it gets a day named `None`.
  5. Before the first cycle header, every other row is skipped.
  6. `program` is `None` when it has neither a name nor a block.
  - Known columns: `Exercise`, `Skipped`, `Notes` and `Set <n> Type|Rep Range|RIR|Rest`. If one column of set *n* is there, the other three are expected. Labels and columns are reported together under `Active Program`, labels first, each name once.
  - Set values: a number as `float`, anything else as text. Nothing in this sheet raises `MacroFactorError`.

- [ ] **Step 4: Run the tests and lint**

Run: `uv run pytest -q && make lint`
Expected: PASS, no lint errors.

- [ ] **Step 5: Commit**

```bash
git add src tests && git commit -m "feat: read the active program from MacroFactor exports"
```

---

### Task 5: One rule for export names

**Files:**
- Modify: `src/omni_pilot/macrofactor.py`, `src/omni_pilot/sync.py`, `src/omni_pilot/cli.py` (`cmd_push`, `_save_to_s3`, imports), `CLAUDE.md` (`sync.py` paragraph), `README.md` (bullet "`analyze` saves its results")
- Test: `tests/test_macrofactor.py`, `tests/test_sync.py`, `tests/test_cli.py`

**Interfaces:**
- Consumes: `read_export`, `MacroFactorExport`, `MacroFactorError`.
- Produces:
  - `macrofactor.EXPORTS_PREFIX = "exports/"`, moved from `sync.py`; `cli.py` and `sync.py` import it from there
  - `macrofactor.export_key(file_bytes: bytes, export: MacroFactorExport) -> str | None`
  - `sync.export_key` is gone. `sync.upload_export(client, path) -> tuple[str, bool] | None` keeps its signature; `None` now means "no date in any sheet". A `MacroFactorError` is raised again with the path in front: `<path>: <message>`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_macrofactor.py` (these replace the two pure `export_key` tests in `test_sync.py`):

```python
def key_of(tmp_path, sheets):
    body = Path(write_workbook(tmp_path / "export.xlsx", sheets)).read_bytes()
    return export_key(body, read_export(body)), hashlib.sha256(body).hexdigest()[:8]

def foods_on(*dates):
    return sheet(FOOD_LOG_HEADERS, *({**FOOD, "Date": d} for d in dates))

DAYS = sheet(QUICK_EXPORT_HEADERS, {"Date": datetime(2026, 1, 1)}, {"Date": datetime(2026, 1, 9)})
SETS = sheet(WORKOUT_LOG_HEADERS, set_row("Test Row", date="2026-01-12"))

def test_named_by_the_food_dates_when_there_are_any(tmp_path):
    foods = foods_on("2026-01-06", "2026-01-04", "2026-01-05")
    key, digest = key_of(tmp_path, {"Food Log": foods, "Quick Export": DAYS, "Workout Log": SETS})
    assert key == f"exports/2026-01-04_2026-01-06_{digest}.xlsx"

@pytest.mark.parametrize("sheets, dates", [
    ({"Food Log": foods_on(), "Quick Export": DAYS, "Workout Log": SETS}, "2026-01-01_2026-01-12"),
    ({"Quick Export": DAYS}, "2026-01-01_2026-01-09"),
    ({"Workout Log": SETS}, "2026-01-12_2026-01-12"),
])
def test_named_by_the_other_sheets_without_food(tmp_path, sheets, dates):
    key, digest = key_of(tmp_path, sheets)
    assert key == f"exports/{dates}_{digest}.xlsx"

def test_no_name_without_a_date(tmp_path):
    assert key_of(tmp_path, {"Food Log": foods_on(), "Active Program": [["Program: Test Plan"]]})[0] is None
```

In `tests/test_sync.py`: `test_strength_only_export_has_no_key_and_is_not_uploaded` becomes `test_strength_only_export_is_uploaded`: `upload_export` returns `(key, True)` with a key starting `exports/2026-10-04_2026-10-04_`. `test_empty_export_…` keeps its two upload assertions. New: a workbook with text in `Reps` raises `MacroFactorError` whose message starts with the path, and `client.calls == []`.

In `tests/test_cli.py`:
- `test_analyze_export_without_entries_is_not_uploaded_but_data_files_are` expects `S3: export has no dates — not uploaded`.
- New `test_push_skips_an_export_without_dates_and_uploads_the_others` (Review Focus 5): `push --export <empty> <with food>` prints `<empty path>: no dates, not uploaded` and uploads one `exports/` key.
- New `test_push_unreadable_cell_exits_1_and_pushes_nothing`: text in a `Reps` cell; exit code 1, output contains `"Reps" is not a number`, `fake.puts == []`.
- New `test_analyze_keeps_the_report_when_the_export_cannot_be_named`: a food export that also has text in a `Reps` cell; the report mock was called, output contains `Results were not saved to S3:` and `Run analyze again.`, exit code 1, no puts.

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_macrofactor.py tests/test_sync.py tests/test_cli.py -q`
Expected: FAIL (`export_key` cannot be imported from `omni_pilot.macrofactor`).

- [ ] **Step 3: Implement**
  - `export_key`: dates of food rows with a food name; if none, dates of `days` and `sessions` together; empty dates are ignored.
  - `upload_export` reads the file once and uses the same bytes for the key and the upload. `sync.py` no longer needs `parse_food_log` or `logging` (remove what is unused).
  - `cli.main`: `MacroFactorError` around the command dispatch prints `Error: <message>` and exits 1. `_save_to_s3` also catches it, next to `S3Error` and `SyncError`.
  - Docs: the naming rule with its fallback, and that a strength-only export is stored too.

- [ ] **Step 4: Run the tests and lint**

Run: `uv run pytest -q && make lint`
Expected: PASS, no lint errors.

- [ ] **Step 5: Commit**

```bash
git add src tests CLAUDE.md README.md && git commit -m "feat: name exports without food entries by the dates of their other sheets"
```

---

### Task 6: The app's parser on the new reader

**Files:**
- Modify: `src/omni_pilot/parser.py`, `CLAUDE.md` (`parser.py` paragraph, data flow, a new `macrofactor.py` paragraph)
- Test: `tests/test_parser.py`, `tests/test_cli.py`

**Interfaces:**
- Consumes: `read_food_log`, `read_quick_export`, `MacroFactorError`, `FOOD_LOG_SHEET`.
- Produces: `parse_food_log(xlsx_path: str) -> list[FoodEntry]`, `has_food_log(xlsx_path: str) -> bool` and `parse_daily_expenditure(xlsx_path: str) -> dict[str, float]`, unchanged from outside. `parse_food_log` now raises `MacroFactorError` when a needed column is missing.

- [ ] **Step 1: Write the failing tests**

```python
NEEDED = ["Date", "Food Name", "Serving Qty", "Serving Weight (g)", "Calories (kcal)", "Fat (g)", "Carbs (g)", "Protein (g)"]

@pytest.mark.parametrize("column", NEEDED)
def test_a_missing_needed_column_stops_the_run(tmp_path, column):
    headers = [h if h != column else "Renamed" for h in FOOD_LOG_HEADERS]
    path = write_food_log(tmp_path / "export.xlsx", [food_row("Test Porridge")], headers=headers)
    with pytest.raises(MacroFactorError) as exc:
        parse_food_log(path)
    assert str(exc.value) == f'{path}: the Food Log sheet has no column "{column}" (renamed by MacroFactor?)'

def test_other_missing_columns_count_as_empty(tmp_path):
    headers = [h for h in FOOD_LOG_HEADERS if h not in ("Time", "Serving Size", "Fiber (g)")]
    row = {"Date": "2026-01-05", "Food Name": "Test Porridge", "Serving Qty": 2, "Serving Weight (g)": 150}
    [entry] = parse_food_log(write_workbook(tmp_path / "e.xlsx", {"Food Log": sheet(headers, row)}))
    assert (entry["time"], entry["serving_size"], entry["fiber_g"]) == ("", "", None)

def test_columns_can_move(tmp_path):
    row = dict(zip(FOOD_LOG_HEADERS, food_row("Test Porridge", fiber=3.0)))
    usual = write_workbook(tmp_path / "a.xlsx", {"Food Log": sheet(FOOD_LOG_HEADERS, row)})
    moved = write_workbook(tmp_path / "b.xlsx", {"Food Log": sheet(FOOD_LOG_HEADERS[::-1], row)})
    assert parse_food_log(moved) == parse_food_log(usual) != []

def test_an_odd_strength_sheet_does_not_stop_reading_food(tmp_path):
    path = write_workbook(tmp_path / "e.xlsx", {
        "Food Log": [FOOD_LOG_HEADERS, food_row("Test Porridge")],
        "Workout Log": sheet(WORKOUT_LOG_HEADERS, {"Date": "2026-01-05", "Reps": "many"}),
    })
    assert len(parse_food_log(path)) == 1
```

In `tests/test_cli.py`:
- `TestCLIAnalyzeS3.test_analyze_renamed_column_stops_before_report_and_upload`: an export without `Calories (kcal)`; exit code 1, output contains `has no column "Calories (kcal)"`, no report, no HTML, no puts.
- In the `update-mapping` class, `test_an_export_with_a_renamed_column_exits_1`: such a file in `data/` and a food only exports could know; exit code 1 and the same text.

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_parser.py tests/test_cli.py -q`
Expected: the new tests FAIL, except `test_an_odd_strength_sheet_does_not_stop_reading_food`, which guards today's behaviour; every older test still passes.

- [ ] **Step 3: Implement**
  - Remove the `_COL_*` constants and the row reading. `parse_food_log` turns each `FoodRow` with a food name into a `FoodEntry`: empty text as `""`, empty numbers as `0.0`, `fiber_g` stays `None`, field order as in the `FoodEntry` class.
  - The "Quick Add" warning keeps its text; its row number counts from 2 over the rows the reader returns.
  - Several missing columns: `has no columns "A", "B" (renamed by MacroFactor?)`.
  - Every `MacroFactorError` from here starts with the path, bad cells included.
  - `parse_daily_expenditure`: the first of expenditure and target calories that is neither empty nor zero, for days with a date.
  - Docs: `macrofactor.py` as the only reader (rules, records, reports, no `requests`), `parser.py` as the app's layer on it with the needed columns.

- [ ] **Step 4: Run the tests and lint**

Run: `uv run pytest -q && make lint`
Expected: PASS, no lint errors. The tests of Task 1 pass unchanged.

- [ ] **Step 5: Commit**

```bash
git add src tests CLAUDE.md && git commit -m "refactor: build the app's MacroFactor parsing on the shared reader"
```

---

### Task 7: `analyze` uploads a strength-only export

**Files:**
- Modify: `src/omni_pilot/cli.py` (`cmd_analyze`, `_save_to_s3`), `CLAUDE.md` (the invariant with BAR-43 and BAR-143), `README.md` ("Sharing Data Across Devices")
- Test: `tests/test_cli.py` (`TestCLIAnalyzeS3`)

**Interfaces:**
- Consumes: `upload_export`, `has_food_log`.

- [ ] **Step 1: Write the failing tests.** They replace `test_analyze_export_without_food_log_sheet_stops_without_a_report`. Each one also asserts that enrichment, terminal report and HTML report were not called and that `food_db.json` was not uploaded.

| Test | Setup | Exit | Output contains | Uploads |
| -- | -- | -- | -- | -- |
| `test_strength_only_export_is_uploaded_without_a_report` | `write_strength_export`, S3 | normal return | `has no Food Log sheet (a strength-only export?), so no report was written.` and `S3: uploaded export 2026-10-04_2026-10-04_` | one key under `exports/` |
| `test_strength_only_export_already_in_s3` | the same, run twice | normal return | `already in S3` | none in the second run |
| `test_strength_only_upload_failure_exits_1` | `put` raises `S3Error("network", "S3 not reachable")` | 1 | `Results were not saved to S3: S3 not reachable. Run analyze again.` | none |
| `test_strength_only_export_without_dates_exits_1` | a workbook with only `[["Program: Test Plan"]]` in `Active Program` | 1 | `Error:` and `has no Food Log sheet (a strength-only export?). No report written.` | none |
| `test_strength_only_export_without_s3_exits_1` | `write_strength_export`, no S3 | 1 | the same as above | none |

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_cli.py -k "strength_only" -q`
Expected: the first three FAIL with exit code 1 and the old message; the last two already pass.

- [ ] **Step 3: Implement**
  - The branch stays where the BAR-143 stop is today, after the pull and before `check_last_day`.
  - The red "not saved" message and exit move out of `_save_to_s3` into a small helper that both callers use.
  - Docs: the four cases, and that `latest.html` stays the last real report.

- [ ] **Step 4: Run the whole suite and lint**

Run: `uv run pytest -q && make lint && git diff --exit-code 8d43ef3 -- requirements.txt pyproject.toml uv.lock`
Expected: PASS, no lint errors, no dependency changes.

- [ ] **Step 5: Commit**

```bash
git add src tests CLAUDE.md README.md && git commit -m "feat: upload strength-only exports from analyze instead of stopping"
```

---

### Task 8: Compare old and new code on the real exports

Runs on the Mac only. Scripts, copies and output stay in the session's scratchpad (`$S` below); nothing is committed. Reports and messages give counts, never foods, dates or figures.

- [ ] **Step 1: Prepare**
  - Old code: `mkdir -p $S/old && git archive 8d43ef3 src .agents | tar -x -C $S/old`.
  - A run folder each for old and new, `$S/run-old` and `$S/run-new`: `data` as a link to the main checkout's `data/` (a worktree has none); copies from the main checkout of `db/food_db.json`, `config/food_mappings.yaml`, `config/custom_foods.yaml`, `config/supplements.yaml` and the repo's `config/reference_ranges.yaml`; a new `config/settings.yaml` with only `usda_api_key: dummy`. No real key is copied, S3 stays off, and both runs start from the same database.
  - Unset every `OMNI_PILOT_S3_*` variable.

- [ ] **Step 2: Compare the parser and the names** for every `*.xlsx` in `data/`: `list(entry.items())` of each food entry, `parse_daily_expenditure`, and the export key, each from a process with the old or the new `src` on `PYTHONPATH`.

Expected: 0 differences. Every file already named `<first>_<last>_<hash8>.xlsx` gets its own name again.

- [ ] **Step 3: Check the reader** on the same files with `read_export`.

Expected: `missing_columns`, `unknown_columns` and `unknown_sheets` are empty for every file, and the number of sets equals the number of filled `Workout Log` rows.

- [ ] **Step 4: Compare the skill's tool**: `recipe_tool.py pending`, `review`, `flagged` and `check` in both run folders, with the matching `src`.

Expected: `diff` finds nothing.

- [ ] **Step 5: Compare `analyze --html`** for three exports of different length, in both run folders. Restore the database copy before each run.

Expected: the terminal output and `reports/latest.html` are equal.

- [ ] **Step 6: Write down the result** as counts for the pull request (files compared, differences found), and delete the run folders.

If anything differs, stop and use superpowers:systematic-debugging before changing code.
