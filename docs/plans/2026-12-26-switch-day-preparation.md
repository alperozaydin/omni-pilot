# Switch Day Preparation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (recommended for this plan) or superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The change that turns the switch on is ready as a branch, and a throwaway script proves on real data that the old and the new figures agree, or names what differs.

**Architecture:** Part (a) is one commit on its own branch from `origin/main`. Part (b) lives only in `~/omni-pilot-switch/compare/`. It runs the real old `cmd_analyze` of `bdab75d` in a process of its own (runs A, B, C) and the current analysis on a copy of the Health Index (run D), saves each run as JSON, and compares the four step by step.

**Tech Stack:** Python 3.14, sqlite3, pytest. The old code gets a venv of its own from its own `requirements.txt`. The new code runs with `uv run --group cloud` in the Mac's checkout of `main`.

**Spec:** `docs/specs/2026-12-26-switch-day-design.md` (BAR-195). Read it first, above all "The comparison".

**Why executing-plans:** the tasks of the script depend closely on each other, the script is thrown away, and whoever started the work reviews all of it afterwards.

## Global Constraints

- **Never:** merge, push, open a pull request, deploy, turn the switch on in AWS, write to S3, or change `~/Projects/omni-pilot` (the Mac's checkout, its `db/`, `config/` and `data/` are read only here).
- Nothing of the script or its data is ever committed. It stays in `~/omni-pilot-switch/`, which only the user can read (mode 700).
- **This repo is public.** No food, figure, name of an export or key in a commit. Tests of the script use made-up data.
- The USDA key is only in `~/omni-pilot-switch/config/usda.yaml`. Never print it, never pass it as an argument.
- The old code has no S3 settings and no Gemini key: its settings file has `usda_api_key` and the four paths, and the four `OMNI_PILOT_S3_*` variables are removed from its environment.
- Only run A may connect to anything, and only to `api.nal.usda.gov`. Every other connection of A, B, C and D raises an error.
- Every run works on fresh copies of the food files. No run changes its input folder.
- Commit message: one summary line, `feat: … (BAR-195)`.

## Review Focus

1. **The export's last day is partly logged, but a later export has it in full:** C and D have one day more than B, and the report names it as that reason, not as an error (Task 4).
2. **A food whose lookup failed in A because USDA didn't answer:** the report says that A has to be repeated, instead of taking it for a real difference (Task 4).
3. **A figure that differs although no food and no day does:** it is an error, never "explained" (Task 4).
4. **`None` against `0.0`:** an empty fiber cell and a logged zero count the same and are no changed day, but a USDA share of `None` against `0.0` is a difference (Tasks 3 and 4).
5. **Input folders that lack a file or hold a database that can't be read:** the script stops with the name of the file before it asks USDA anything (Task 2).

## File Structure

| File | What it does |
| -- | -- |
| `infra/app.py`, `infra/tests/test_ingest_stack.py`, `infra/tests/test_server_stack.py` | The switch and its tests (Task 1) |
| `~/omni-pilot-switch/compare/old/` | `git archive bdab75d`, with its venv in `old/.venv` |
| `~/omni-pilot-switch/compare/run_old.py` | One run of the old command: input folder in, JSON out. Runs in the old venv |
| `~/omni-pilot-switch/compare/run_new.py` | Run D, the choice of the exports, the entries for run C, and the check of the function's answer. Runs in the repo's environment |
| `~/omni-pilot-switch/compare/steps.py` | Pure comparison: A to B, B to C, C to D, the food files. No I/O, no import of the app |
| `~/omni-pilot-switch/compare/compare.py` | The command: runs everything and prints the report. Standard library only |
| `~/omni-pilot-switch/compare/test_*.py` | Tests with made-up data |

Inputs that are already there: `rehearsal/before/` and `rehearsal/after/` (the three food files each, `before` without 42 ingredients), `config/` (supplements, targets, USDA key). The exports are in `~/Projects/omni-pilot/data/`: only names of the form `<date>_<date>_<hash8>.xlsx` count, the others are older copies.

---

### Task 1: The switch's branch

**Files:**
- Modify: `infra/app.py:22`
- Test: `infra/tests/test_ingest_stack.py` and `infra/tests/test_server_stack.py`, `test_the_switch_is_off` in both

- [ ] **Step 1:** Make a worktree with a new branch: `git worktree add /Users/seric/Projects/omni-pilot/.claude/worktrees/bar-195-switch-on -b alozay/bar-195-switch-on origin/main`. All further steps of this task run there.
- [ ] **Step 2:** In both test files, rename `test_the_switch_is_off` to `test_the_switch_is_on` and expect `["MICRONUTRIENTS_SWITCHED_ON = True"]`. Everything else in the two tests stays.
- [ ] **Step 3:** Run `uv run --group infra pytest infra/tests -k switch_is_on`. Expected: 2 failed.
- [ ] **Step 4:** Set `MICRONUTRIENTS_SWITCHED_ON = True` in `infra/app.py`. Its comment stays, and so do `CLAUDE.md` and `README.md`: #56 brings those texts.
- [ ] **Step 5:** Run `make test`, `make test-cloud` and `make lint`. Expected: all pass. Write down the numbers of passed tests.
- [ ] **Step 6:** Commit: `feat: switch on the cloud micronutrients (BAR-195)`. `git diff --stat origin/main` shows exactly 3 files. Don't push.

### Task 2: Runs A, B and C with the old command

**Files:**
- Create: `compare/old/`, `compare/run_old.py`
- Test: `compare/test_run_old.py`

**Interfaces:**
- Produces: the command `old/.venv/bin/python run_old.py --export X.xlsx --foods DIR --config DIR --out OUT.json [--entries ENTRIES.json] [--online]`. Exit code 0 with a result, 2 with one line on stderr when an input can't be used or the gate below refuses.
- `OUT.json`, called a **Run** from here on:

```python
{
  "days": ["2026-01-05", ...],            # the days that count, sorted
  "left_out": "2026-01-09" | None,        # the last day, when it is partly logged
  "nutrients": {key: {"amount": float, "limit_figure": float, "status": str, "usda_data": float | None}},
  "entries": {day: [[food, grams, placeholder, kcal, protein, fat, carbs, fiber], ...]},  # as parsed, before fitting
  "foods": {food: {"kind": "usda" | "recipe" | "skipped" | "not_in_usda" | "lookup_failed" | "untranslated",
                   "values": str}},       # SHA-256 of what was counted: profile or parts, and matched_macros
  "ingredients": {str(fdc_id): {"usda_name": ..., "per_100g": ..., "usda_macros": ...}},   # usda_foods after the run
  "matches": {food: entry},               # the main table after the run, only this export's foods
}
```

- `amount`, `limit_figure`, `status`, `usda_data` are the analysis's `daily_avg`, `ul_figure`, `status`, `coverage_pct`, unchanged.

- [ ] **Step 1: Set up.** `git archive bdab75d` into `compare/old/`, `uv venv old/.venv --python 3.14`, `uv pip install --python old/.venv/bin/python -r old/requirements.txt pytest`.
- [ ] **Step 2: Write the failing tests** with a small made-up export (the repo's tests have helpers that build one) and made-up food files:
  - `test_it_gives_the_figures_of_the_old_command`: the captured amounts, rounded to one decimal, are the ones in the text that the old `print_terminal_report` prints for the same input.
  - `test_the_input_folder_stays_as_it_is`: SHA-256 of all files in `--foods` before and after.
  - `test_without_online_nothing_connects`: with a missing ingredient, the food is `lookup_failed` and no socket was opened.
  - `test_online_reaches_only_usda`: resolving `s3.eu-central-1.amazonaws.com` and `generativelanguage.googleapis.com` raises, `api.nal.usda.gov` is let through (fake the resolver, no real request).
  - `test_a_food_without_a_text_or_recipe_is_refused`: exit code 2, before any connection. The message gives the number of such foods and their names.
  - `test_missing_or_broken_input_is_refused`: a missing `food_mappings.yaml`, and a `food_db.json` that is no JSON: exit code 2, and the message names the file.
  - `test_given_entries_replace_the_export`: with `--entries`, `days` and `entries` are the ones given, and `left_out` is `None`.
- [ ] **Step 3:** Run `old/.venv/bin/python -m pytest test_run_old.py`. Expected: all fail.
- [ ] **Step 4: Implement `run_old.py`.** It calls the real `omni_pilot.cli.cmd_analyze` of the old code, not a copy of its steps:
  - Copy the food files and write a settings file into a temporary folder: the key from `config/usda.yaml`, `database_path`, `mappings_path`, `custom_foods_path`. Pass the supplements and targets of `--config`.
  - Wrap the names in `omni_pilot.cli`: `enrich_all_foods` and `analyze` record what they return, `parse_food_log` what it returns, `print_terminal_report` does nothing. With `--entries`, `parse_food_log` returns those entries as they are and `check_last_day` returns `None`.
  - The network guard replaces `socket.getaddrinfo` and `socket.socket.connect` before anything of the app is imported.
  - The old command's own output goes to `OUT.json.log`.
- [ ] **Step 5:** Run the tests again. Expected: all pass.

### Task 3: Run D and what comes from the index

**Files:**
- Create: `compare/run_new.py`
- Test: `compare/test_run_new.py`

**Interfaces:**
- Consumes: the Run format of Task 2.
- Produces, all run from the Mac's checkout with `PYTHONPATH=src uv run --group cloud python ~/omni-pilot-switch/compare/run_new.py …`:
  - `fetch-index --out FILE`: copies `index/health.sqlite` from S3 with `commands.s3_client()` and `Store.get`. Reads only.
  - `choose --index FILE --data DIR --foods DIR --out exports.json`: a list of `{"role": "newest" | "most food" | "oldest", "path": …, "first": day, "last": day}`. Newest is the highest `rank` in `macrofactor_exports`, most food the most Food Log entries, oldest the earliest first day with food. A tie goes to the higher rank. `first` and `last` are the first and the last day with food, a partly logged last day included. It also prints how many foods of each export lack an ingredient in `--foods`.
  - `run --index FILE --first DAY --last DAY --out OUT.json`: run D as a Run, from `analyze_periods(connection, last, first=first)`. `left_out` is `None`, `ingredients` and `matches` are empty, `entries` holds the counted days, and it adds `"sources": {day: export key}` from `food_log_days` and `"left_out_days": {reason: [day, …]}`.
  - `entries --index FILE --days OUT_D.json --out ENTRIES.json`: the entries of D's counted days in the form that the old `parse_food_log` returns, for run C. Empty numbers become `0.0`, an empty fiber stays `None`.
  - `check-answer --index FILE --answer ANSWER.json --first DAY --last DAY`: exit code 0 when the function's `analysis` equals `full_analysis` on the index, both as JSON, else 1 with the fields that differ.
  - `ask --first DAY --last DAY --out ANSWER.json`: sends the command `analyze` to the function through `commands._run` and saves the answer. **It is not run in this plan,** because the switch is off.
  - `waiting --index FILE`: the logged foods that still have no nutrients, from `health_index.waiting_foods`.

- [ ] **Step 1: Write the failing tests** with a made-up index, built like the ones in `tests_cloud`:
  - `test_the_figures_are_those_of_the_full_analysis`: for every nutrient, `run` has the `daily_avg` and the status behind `full_analysis`' row for the same days.
  - `test_choose`: three made-up exports give the three roles; files named `MacroFactor-….xlsx` are ignored; a tie goes to the higher rank.
  - `test_an_empty_fiber_stays_none`: in `entries`.
  - `test_an_answer_that_differs_is_named`: one changed amount gives exit code 1 and the nutrient's name; the unchanged answer gives 0.
- [ ] **Step 2:** Run them and see them fail.
- [ ] **Step 3: Implement.** The index is always opened read-only (`mode=ro`), and only `fetch-index` and `ask` may connect.
- [ ] **Step 4:** Run the tests again. Expected: all pass.

### Task 4: The comparison and its report

**Files:**
- Create: `compare/steps.py`, `compare/compare.py`
- Test: `compare/test_steps.py`

**Interfaces:**
- Consumes: Runs from Tasks 2 and 3.
- Produces in `steps.py`:

```python
class Step(NamedTuple):
    differing: list[str]   # nutrient keys with any of the four values different
    reasons: list[str]     # one line per food or day, with its known reason
    errors: list[str]      # what has no known reason. Empty means: explained

def a_to_b(a: Run, b: Run, before: FoodFiles, after: FoodFiles) -> Step: ...
def b_to_c(b: Run, c: Run, d: Run, export_key: str) -> Step: ...
def c_to_d(c: Run, d: Run) -> Step: ...
def food_files(before: FoodFiles, after: FoodFiles) -> list[str]: ...  # errors
```

`FoodFiles` is a dict with the parsed `food_db.json` (`db`) and the bytes of `custom_foods.yaml` (`recipes`).

**The rules.** Values are compared exactly, without a tolerance.

| Step | Known reason | Error |
| -- | -- | -- |
| A to B, a food whose `values` or `kind` differ | `usda` in both, and its entry in `after` is approved (`reviewed_fdc_id` equals `usda_fdc_id`) and the same as in `before`: "the cloud kept the approved match". `usda` in both, and not approved in `after`: "not approved, judged by the full history" | Everything else. `lookup_failed` in A gets the text "USDA didn't answer in run A: repeat it" |
| A to B, ingredients | – | An ID in both runs whose `usda_name`, `per_100g` or `usda_macros` differ |
| A to B, no food differs | – | Any differing nutrient |
| B to C, a day in both with other entries (in any order, `None` fiber equals `0.0`) | Its source in D is another export: "newer data from a later export" | Its source is this export |
| B to C, a day only in C | It is B's `left_out`, and its source is another export: "the last day, in full in a later export" | Any other |
| B to C, a day only in B | – | Always, with D's reason for leaving it out |
| B to C, no day differs | – | Any differing nutrient |
| C to D | – | Any differing nutrient, or other days |
| Food files | New entries, and changed matches that aren't approved | An approved match or its lookup text that changed or is gone, an ingredient that changed or is gone, other bytes in `custom_foods.yaml` |

`compare.py` has two commands:
- `compare.py run-a --exports exports.json --before DIR --work DIR`
- `compare.py report --exports exports.json --before DIR --after DIR --index FILE --work DIR [--answers DIR]`: runs B, C and D, checks the food files, and prints per export the four steps with counts, reasons and errors. The last line is `Everything is explained.` (exit code 0) or `NOT explained: <n> errors.` (exit code 1).

- [ ] **Step 1: Write the failing tests** in `test_steps.py`, one per row and column of the table, each with a made-up Run of 2 foods, 2 days and 2 nutrients. Also: a food that differs and is explained doesn't hide an ingredient that differs, and `usda_data` of `None` against `0.0` in C to D is an error.
- [ ] **Step 2:** Run them and see them fail.
- [ ] **Step 3: Implement `steps.py`,** then `compare.py`.
- [ ] **Step 4:** Run all tests of the folder, those of `run_old.py` in the old venv. Expected: all pass.

### Task 5: The rehearsal

**Files:**
- Create: `~/omni-pilot-switch/rehearsal/` results, `~/omni-pilot-switch/README.md`

- [ ] **Step 1:** `fetch-index` into `rehearsal/health.sqlite`, then `choose` with `rehearsal/before`. Expected: three different exports, and the oldest has 10 foods that lack an ingredient.
- [ ] **Step 2:** `compare.py run-a` for the three exports. It really asks USDA, for up to 42 ingredients and some searches. At a 429, wait an hour instead of trying again at once.
- [ ] **Step 3:** `compare.py report`. Expected: `Everything is explained.` C to D has 0 differing nutrients for all three exports, no ingredient differs, and `waiting` names no food. **If anything has no known reason, don't change a rule to make it pass.** Find the cause, and report it.
- [ ] **Step 4: Plant four mistakes,** one at a time, each on fresh copies of `after` and the index. For the first two, bring the copy of the index in line with the changed files by `food_catalog.read_food_files` and `update_catalog`:

| Mistake | Has to show up in |
| -- | -- |
| One value of one of the 42 ingredients × 1.1 in `after` | A to B, as an ingredient that differs. C to D stays at 0 |
| An approved match of a food in the newest export replaced by another USDA food in `after` | The food files, and A to B |
| The weight of one entry × 2 in the index, on a day that comes from the compared export itself | B to C |
| One value of a food's `per_100g_json` × 1.1 only in the index's Food Catalog | C to D |

  Each has to end with `NOT explained` and exit code 1.
- [ ] **Step 5:** Write `~/omni-pilot-switch/README.md`: the exact commands for the switch day in their order (new `saved/` and `after/` folders, `run-a`, then after the deploy and `make ingest-check`: `ask` for the three exports, `fetch-index`, `report --answers`, `check-answer`), and what each has to print.
- [ ] **Step 6:** Delete the planted copies. Report the counts per export and step, the four planted results, and the numbers of passed tests.
