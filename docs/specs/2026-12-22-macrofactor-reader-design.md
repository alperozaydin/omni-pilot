# Technical Specification: One Reader for All MacroFactor Sheets and One Rule for Export Names

**Document Version:** 1.0
**Date:** 2026-12-22
**Status:** Draft
**Implements:** BAR-145 (part of BAR-144, the remote health MCP server)
**Related:** BAR-143 (exports without a `Food Log` sheet), BAR-130 (facts about the real files)

All examples here are made up.

---

## 1. Intent

The cloud backend (BAR-144) will build its Health Index from MacroFactor exports. It needs all six sheets, needs to know when MacroFactor changes its columns, and must name files in `exports/` the same way the app does. Today `parser.py` reads parts of two sheets, `Food Log` by column position, and the naming rule sits in `sync.py`, which loads `requests`.

This ticket adds one reader that the backend can use later and that the app uses now. The app will be retired at some point, so the reader is designed for the backend and the app only gets what it needs to keep working.

**Goals**

- One call turns an export into records for all six sheets.
- An empty cell is `None`, never zero.
- Moved columns change nothing. Missing and unknown columns are reported by name, and everything else is still read.
- The same file always gets the same name in `exports/`, and files that have a name today keep it.
- `analyze`, the daily food review and the custom-foods skill give the same results as before.

**Non-goals**

- AWS or cloud code, the Health Index, merging several exports, e1RM or any other calculation.
- New app features. The app doesn't show strength data.
- Reading MacroFactor's vitamin and mineral values (section 3.2).

**What would make this a failure:** `analyze` or the unattended food review calculating with zeros because a column was renamed, or a food entry that differs from today's in any field. The custom-foods skill compares whole entries, so such a difference would count old entries twice.

## 2. Approaches

1. **A new module with one call** (picked by the user). `omni_pilot/macrofactor.py` holds the reader and the naming rule. `parser.py` keeps the app's functions, built on it. When the app goes, the reader stays as it is. The cost is one more change to the app's code, which the comparison on the real exports covers.
2. **Extend `parser.py`, one function per sheet.** Matches today's style, but the backend would open each file six times (about 90 ms instead of 31 ms on the Mac) and put the parts together itself, and the reader would stay mixed with app code.
3. **A separate reader for the backend.** Ruled out: BAR-144 wants one reader, and two could disagree while both exist.

## 3. The Reader: `omni_pilot/macrofactor.py`

It needs only `openpyxl` and the standard library. It must not import `requests`, directly or through another module of the app.

```python
export = read_export(file_bytes)
export.days, export.foods, export.sessions, export.muscle_groups, export.program
export.missing_columns   # {"Workout Log": ["RIR"]}
export.unknown_columns   # {"Workout Log": ["Tempo"]}
export.unknown_sheets    # ["Sleep"]
export_key(file_bytes, export)   # "exports/2026-01-05_2026-01-11_ab12cd34.xlsx", or None
```

It takes the file's bytes, because the backend gets bytes from S3 and the name needs their hash. The workbook is opened once.

### 3.1 Rules for every sheet

- **Columns are found by the exact header text** (surrounding spaces ignored).
- **An empty cell is `None`.** So is a column that is missing.
- **A row without any value is skipped.** Every other row is kept, even if its food or exercise name is empty.
- **Dates are ISO text** (`2026-01-05`), whether the cell holds text or a real date.
- **A missing or empty sheet means no data** and is not reported as a problem. Its list is empty (`program` is `None`). A sheet whose first row is empty but that has values below it is reported as missing every column.
- **Text where a number belongs, or a date that is none, is an error** that names the sheet, row and column. The texts `NaN` and `inf` are no numbers either. The reader never guesses and never turns such a cell into `None` silently. The message never repeats the cell's value, because in the cloud it ends up in logs.
- **A file that can't be opened** raises openpyxl's own error, as today.

### 3.2 Reporting changed columns

- Each sheet has a list of known columns: all the headers MacroFactor writes today.
- **Missing** = known, but not in the file. **Unknown** = in the file, but not known. Both are reported per sheet, in a stable order. Sheets without a change don't appear.
- A renamed column shows up in both lists.
- **Unknown columns are reported, not read.** Once a column is added to the reader, a rebuild from the Raw Archive fills it in.
- **Vitamin and mineral columns are known but not read,** except `Fiber (g)` in the `Food Log`. The same goes for the program's colour and icon. The archived files keep all of it.
- **Unknown sheets** are reported by name. Without this, a renamed sheet would look like a file without that data.

### 3.3 Records

Every field can be `None` unless marked with *.

| Record | Fields |
| -- | -- |
| Day (`Quick Export`) | date, expenditure, trend weight, scale weight, calories, protein, fat, carbs, the four targets, steps |
| Food row (`Food Log`) | date, time, food name, serving size, serving quantity, serving weight, total weight, calories, protein, fat, carbs, fiber, `weight_is_placeholder`* |
| Strength Session (`Workout Log`) | date, workout name, duration in seconds, sets* |
| Set | exercise, raw exercise name, superset, set type, weight, reps, RIR, base weight, duration, short distance, long distance |
| Muscle group | date, muscle group*, sets, volume |
| Program (`Active Program`) | name, cycles, deload, blocks* |

Field names carry their unit, as `FoodEntry` does (`calories_kcal`, `weight_kg`).

**Food row.** Total weight is quantity × serving weight, and `None` if either is empty. `weight_is_placeholder` follows the app's existing rule and has the same value as in today's food entries.

**Strength Session.**

- Rows belong to one session when date, workout name and duration are all equal. Sessions and sets keep the order of the file. This matters: Workout Links (BAR-144) pair sessions by their order.
- The superset suffix is split off: `Test Row ∈ SS1` becomes exercise `Test Row`, superset `SS1`, raw name `Test Row ∈ SS1`. Without a suffix, superset is `None`.
- Set type is MacroFactor's own text. What counts as a Working Set is for the backend to decide.
- Base weight, a set's duration and both distances are empty in every export seen so far. They are read anyway. The duration's header has no unit, so its value is kept as the cell has it.

**Muscle group.** One record per date and muscle group, joining both muscle-group sheets. The name comes from the header without its unit (`Chest (sets)` → `Chest`). A value only one sheet has leaves the other `None`.

### 3.4 `Active Program`

This sheet is nested, not a table:

```
Program: Test Plan | Cycles: 2 | Deload: None | Color: Blue | Icon: Star
Block 1
Cycle 1       | Exercise          | Skipped | Notes | Set 1 Type   | Set 1 Rep Range | Set 1 RIR | Set 1 Rest | Set 2 Type | …
Day A @ Gym   | Test Squat ∈ SS1  | No      | slow  | Standard Set | 5 - 8           | 2         |            | …
              | Test Row ∈ SS1    | No      |       | Standard Set | 8 - 12          | 1         |            | …
Rest
Cycle 2       | Exercise          | …
```

- The program contains blocks, a block its cycles, a cycle its days, a day its exercises, an exercise its sets. A rest day is a day without exercises.
- The first row is read by label (`Program:`, `Cycles:`, …), not by position. `Cycles` and `Deload` are kept as text.
- Each `Cycle N` row is the header for the rows below it, so its columns are found by name too.
- An exercise has its name, raw name, superset, skipped (yes/no), notes and sets. A set has type, rep range, RIR and rest. A set with no value at all is left out.
- **Set values are kept as the cell has them,** text or number. A program can hold ranges, and an odd value in this sheet must not make the whole file unreadable. Rest is empty in every export seen so far.
- **The number of sets depends on the program,** so `Set 5 Type` is known, not a new column. If any column of a set exists, the other three are expected.
- **No active program:** MacroFactor then writes the first row with empty labels only. `program` is `None`.

## 4. Export Names

`export_key(file_bytes, export)` returns `exports/<first date>_<last date>_<first 8 characters of the SHA-256>.xlsx`.

1. Dates come from the food rows that have a food name, as today.
2. If there are none, they come from `Quick Export` and `Workout Log` together.
3. If there are none there either, it returns `None`.

It replaces `sync.export_key`. The `exports/` prefix moves with it.

## 5. The App

### 5.1 `parser.py`

- `parse_food_log(path)`, `has_food_log(path)`, `parse_daily_expenditure(path)` and everything else keep their names, arguments and results. `recipe_tool.py` needs no change.
- `parse_food_log` builds today's `FoodEntry` from the reader's food rows: same fields, same order, empty numbers as `0.0` (fiber stays `None`), rows without a food name skipped.
- The two parse functions read only what they need: the `Food Log` rows with a food name, and date, expenditure and target calories from `Quick Export`. An oddity in any other cell can't stop `analyze` or the food review from reading food.
- **A missing column the food entries depend on stops the run.** These are `Date`, `Food Name`, `Serving Qty`, `Serving Weight (g)`, `Calories (kcal)`, `Fat (g)`, `Carbs (g)` and `Protein (g)`. `parse_food_log` raises an error naming the file and the columns. `analyze` and `update-mapping` print it and exit with code 1, `analyze` before any report or upload. The food review and the custom-foods skill stop with the same error.
- A missing `Time`, `Serving Size` or `Fiber (g)` column counts as empty cells, and so do missing `Quick Export` columns.

### 5.2 `analyze` with a strength-only export

This changes the stop added in BAR-143. The file has no `Food Log` sheet, and after the pull:

| S3 | What happens | Exit code |
| -- | -- | -- |
| Set up | Uploads the export, says that there is no food data and no report was written, and names the uploaded file (or says it is already in S3) | 0 |
| Set up, upload fails | The existing red "Results were not saved to S3" message | 1 |
| Set up, file has no date | Error as today; nothing is uploaded | 1 |
| Not set up | Error as today | 1 |

No report is written in any of these cases, so `reports/latest.html` stays the last real one. No data file is pushed, because nothing changed.

### 5.3 Uploads

- `upload_export(client, path)` uses the new naming rule. An export without food entries but with dates in another sheet is uploaded, by `analyze` as well as by `push --export`.
- A file without any date is skipped, and the message says that it has no dates (today it says "no food entries").
- If the reader can't read the file while naming it, `analyze` ends like any failed upload: the reports stay, the red message names the reason, exit code 1. `push --export` prints the error and exits with code 1.

## 6. Tests

- Small workbooks built in the tests, with made-up foods, exercises, dates and figures.
- **Reader:** every record type; an empty cell in every kind of field; shuffled columns give an equal result; a missing, an unknown and a renamed column; an unknown sheet; missing sheets; two sessions on one day; interleaved supersets; a program with five sets, with rest days, and an empty one; text in a number cell.
- **Names:** same bytes, same name; dates from the food rows only, when there are any; dates from the other two sheets; no date.
- **App:** food entries equal in every field to a written-out expected entry, in field order; a missing needed column; the four rows of the table in 5.2.
- **No `requests`:** a fresh Python process imports `omni_pilot.macrofactor` and checks that `requests` was not loaded.
- **The tests that read the private `data/MacroFactor-example.xlsx`** (23 fail in a fresh checkout) use made-up workbooks instead.
- The helper `write_food_log` writes only three headers today and needs the full header row.
- `requirements.txt` has no new packages.

### Comparison on the real exports

Before the merge, on the Mac, with S3 switched off and a copy of the database. Nothing from it is committed.

1. Old and new code give equal food entries, daily expenditure and names for every export in `data/`. Files already named by the rule get their own name again.
2. `recipe_tool.py` prints the same before and after.
3. `analyze` writes the same report before and after, for several exports of different length.
4. The new reader reports no missing or unknown column for any of them.

The pull request gets the result as counts only. `data/` holds no strength-only export today; unless one is added before the comparison, only made-up files cover that case.

## 7. Documentation

`CLAUDE.md` (module list, data flow, the BAR-143 and naming rules) and `README.md` (what `analyze` and `push --export` do with a strength-only export).

## 8. Left to the Builder

- Names of record types and fields, and whether they are `TypedDict`, `NamedTuple` or dataclasses.
- How the sheet rules are shared between the five table sheets.
- The exact wording of messages, and which exception classes carry them.
- Where `is_placeholder_weight` lives, as long as `parser.is_placeholder_weight` still works.
