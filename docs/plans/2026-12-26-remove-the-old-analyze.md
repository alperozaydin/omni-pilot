# Removing the old `analyze` Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (recommended for this plan) or superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One finished branch that makes `make analyze` the cloud command and removes everything only the old way needed, and one in `my-skills` with the new texts of the food skills.

**Architecture:** Almost only deletions. The command of BAR-193 (`omni_pilot_cloud.commands analyze`) takes over the name `make analyze`. The app package `omni_pilot` keeps `pull`, `push` and `update-mapping`, plus the lookup and analysis code that the two AWS functions run.

**Tech Stack:** Python 3.14, uv, pytest, make, `npx skills`.

**Spec:** `docs/specs/2026-12-26-remove-the-old-analyze-design.md` (BAR-194). Read it first. Background: `CLAUDE.md`.

## Global Constraints

- **Nothing is merged or deployed,** and no Linear ticket is changed. Pushed is only the branch in `my-skills`, because `npx skills` installs from GitHub. The branch in `omni-pilot` stays local, and no pull request is opened in either repo.
- No real request to USDA, Gemini or AWS, except in Task 7, where it is named.
- `MICRONUTRIENTS_SWITCHED_ON` stays `False`, and the tests of its value don't change. The texts say that the switch is on.
- No figure changes: `get_micronutrients` and the table of `make analyze` give the same as before. Their tests pass without a change to what they expect.
- No change to `SCHEMA_VERSION`, to a right, a trigger or a setting in `infra/`.
- What `.agents/skills/omni-pilot-custom-foods/scripts/recipe_tool.py` imports stays available under its current names.
- `usda_api_key: "YOUR_USDA_API_KEY_HERE"` in `config/settings.example.yaml` stays exactly as it is. `reports/` stays in `.gitignore`.
- Files in `.agents/skills/` are never edited by hand, only through `npx skills add`.
- This repo and `my-skills` are public: made-up foods and figures only, no address, domain, account ID or key.
- Code goes when only the old `analyze`, its report or the backfill script used it. Anything unused for another reason stays (`enricher._USDA_NUMBER_TO_KEY` was unused before).
- Comments, docstrings and docs in the style around them: plain English, only what the code can't say.
- Commit messages: one summary line, no body, ending in `(BAR-194)`.
- Tests: `uv run pytest`, `uv run --group cloud pytest tests_cloud`, `uv run --group infra pytest infra/tests`, `make lint`. On `a542124`: 1163, 2191 and 93 passed.

## Review Focus

1. **`make analyze FILE=…` out of habit:** stops with the way to add an export, and starts nothing (Task 1).
2. **A food whose match is approved, damaged or outdated:** the tests that used `count_outdated_matches` to see this still prove it after the function is gone (Task 3).
3. **`make update-mapping` for a food in a recipe, or without S3:** no promise that the cloud looks anything up (Task 4).
4. **A fresh clone in the cloud (the 9:00 food review):** `uv sync`, `make pull`, `recipe_tool.py` and `make push` work without the `cloud` group and without `rich` (Task 2).
5. **Installing the skills:** the two fixes that exist only in this repo survive (Task 5).

## File Structure

| File | Change |
| -- | -- |
| `Makefile` | `analyze` is the cloud command; `analyze-cloud` and `sync-iphone` go |
| `src/omni_pilot/cli.py` | Only `pull`, `push`, `update-mapping` |
| `src/omni_pilot/reporter.py`, `net.py`, `scripts/backfill_retinol.py`, `shortcuts/`, `requirements.txt`, `config/reference_ranges.yaml` | Deleted, with `tests/test_reporter.py`, `test_net.py`, `test_backfill_retinol.py` |
| `src/omni_pilot/{config,parser,macrofactor,enricher,analyzer,analysis_inputs}.py` | Lose what nothing uses |
| `pyproject.toml`, `uv.lock` | `jinja2` goes, `rich` moves to the group `cloud` |
| `config/*.example.yaml` | Settings and comments |
| `my-skills`: both food skills | New texts |
| `README.md`, `CLAUDE.md` (`GEMINI.md` is a link to it) | The new way |

---

### Task 1: `make analyze` is the cloud command

**Files:**
- Modify: `Makefile`, `src/omni_pilot/cli.py`, `src/omni_pilot/analysis_inputs.py` (comment), `pyproject.toml`, `uv.lock`
- Modify (only the name `make analyze-cloud` → `make analyze` in comments): `src/omni_pilot_cloud/{__init__,analysis_table,analyze_job,commands,full_analysis,shown_figures}.py`, `server/get_micronutrients.py`, `infra/app.py`, `tests_cloud/{test_analysis_table,test_commands,test_micronutrients}.py`
- Delete: `src/omni_pilot/reporter.py`, `tests/test_reporter.py`, `tests/test_custom_foods_integration.py`, `tests/test_integration.py`
- Test: `tests/test_cli.py`, `tests/test_analysis_inputs.py`

**Interfaces — produces:** `make analyze [START=…] [END=…]`; `omni_pilot.cli` with the commands `pull`, `push`, `update-mapping`, and still `DEFAULT_CUSTOM_FOODS`, `DEFAULT_DB`, `DEFAULT_MAPPINGS`, `DEFAULT_SETTINGS`.

- [ ] **Step 1: Failing tests** in `tests/test_cli.py`, beside the two `make` tests at its end and with their `skipif`:

```python
def test_make_analyze_with_a_file_starts_nothing():
    done = subprocess.run(["make", "analyze", "FILE=data/x.xlsx"], cwd=REPO_ROOT, capture_output=True, text=True)
    assert done.returncode != 0
    assert "FILE is no longer used: make analyze covers everything in S3." in done.stderr
    assert "PYTHONPATH=src uv run python -m omni_pilot.cli push --export <file>" in done.stderr
    assert "omni_pilot_cloud" not in done.stdout


@pytest.mark.parametrize(("dates", "options"), [
    ([], ""),
    (["START=2026-01-01", "END=2026-01-05"], " --start='2026-01-01' --end='2026-01-05'"),
    (["END=2026-01-05"], " --end='2026-01-05'"),
    (["START="], ""),
])
def test_make_analyze_hands_over_the_dates(dates, options):
    done = subprocess.run(["make", "-n", "analyze", *dates], cwd=REPO_ROOT, capture_output=True, text=True)
    assert done.returncode == 0
    assert " ".join(done.stdout.split()).endswith(f"python -m omni_pilot_cloud.commands analyze{options}")
```

  And `test_analyze_is_no_command_of_the_app`: `main()` with `["omni_pilot", "analyze", "x.xlsx"]` exits with 2.

- [ ] **Step 2: Run** `uv run pytest tests/test_cli.py -k "make_analyze or no_command"`, expect FAIL.
- [ ] **Step 3: Makefile.** The recipe of `analyze-cloud` moves to `analyze`, behind `ifdef FILE` with `$(error …)` and the spec's text of three lines. `analyze-cloud` leaves `.PHONY` and the help. The help line: `make analyze             - Print all nutrients over the archived history (START= and END= for certain days)`.
- [ ] **Step 4: `cli.py`.** Remove `cmd_analyze`, `_save_strength_only`, `_export_note`, `_exit_not_saved`, `_save_to_s3`, `DEFAULT_REF_RANGES`, `DEFAULT_SUPPLEMENTS`, the parser of the command and every import nothing uses then. `prefer_ipv4_connections` stays until Task 2. The description of the program: `Omni Pilot: the food files shared through S3`.
- [ ] **Step 5: Delete the report.** The files above. `jinja2` leaves `dependencies`. `rich` moves to the group `cloud`, with a comment that only the table of `make analyze` uses it. Then `uv lock`.
- [ ] **Step 6: Tests of the old command.** `TestCLIAnalyze` and `TestCLIAnalyzeS3` go, with helpers and imports only they used. The row for `reporter` leaves `test_moved_names_stay_available_in_their_old_module`.
- [ ] **Step 7: Prove that the shared behaviour stays covered.** For each row, make the change in the code, run the named test, see it FAIL, and undo the change. If it doesn't fail, add a test next to it that does.

| Behaviour that a removed test also checked | Change that has to be noticed | Test |
| -- | -- | -- |
| A food with a recipe is never translated | `food_lookup.py`: `without_recipe` is all of `logged.names` | `test_ingredients_of_a_recipe` (`tests_cloud/test_food_lookup.py`) |
| Ingredients are fetched once and together | `enricher.USDA_GROUP = 1` | `test_ingredients_are_fetched_20_at_a_time` |
| A changed recipe needs no new request | `fetch_missing_ingredients` ignores what is stored | `test_nothing_missing_sends_no_request` |
| An ingredient without a value costs only its share of coverage | `_food_parts` gives a custom food one part | the tests of custom foods in `tests/test_analyzer.py` |
| Logged macros and foods without a weight reach the matching | `food_lookup.py` passes no `weight_unknown` | the tests of `tests_cloud/test_food_lookup.py` or `test_integration.py` |
| No figures when nothing could be resolved | `analyze_periods` doesn't raise `NoFigures` for it | the tests of `tests_cloud/test_micronutrients.py` |
| A partly logged day is left out | `choose_days` counts it | the tests of `tests_cloud/test_micronutrients.py` |

  Go through the other removed tests once more for behaviour that isn't in this table and isn't only about the old command or its report. Put the result into the final report as a table (behaviour, removed test, remaining test). It goes into the pull request.

- [ ] **Step 8: Run** all four suites, expect PASS.
- [ ] **Step 9: Commit** `feat: make analyze the cloud command and remove the old one with its reports (BAR-194)`

---

### Task 2: The a-Shell path

**Files:**
- Delete: `src/omni_pilot/net.py`, `tests/test_net.py`, `scripts/backfill_retinol.py`, `tests/test_backfill_retinol.py`, `shortcuts/`, `requirements.txt`
- Modify: `Makefile`, `src/omni_pilot/{cli,enricher,s3,translator}.py`, `tests/{test_cli,test_enricher,test_cloud_boundary}.py`

- [ ] **Step 1: Remove** `make sync-iphone` with `ICLOUD_DEST` and its help line, the files above, `prefer_ipv4_connections` from `main` with its test, and from `enricher.py` `backfill_retinol`, `BackfillReport`, `BACKFILL_MAX_CONSECUTIVE_FAILURES` and `BACKFILL_PROGRESS_EVERY`. `fill_retinol` and `_write_retinol` stay.
- [ ] **Step 2: Tests of retinol.** `TestBackfillRetinol` goes. For each of its tests about `_write_retinol` (an ID that USDA no longer has is stored as `None`, a failed fetch writes nothing), check that `TestRetinolBackfill` or `TestFillRetinol` has one, and add it there if not. `TestRetinolBackfill` is about the lookups and gets a name that doesn't sound like the script: `TestMissingRetinol`.
- [ ] **Step 3: `test_cloud_boundary.py`.** `test_the_iphone_copy_leaves_the_cloud_code_out` and `test_requirements_have_no_cloud_packages` go, `scripts` leaves `APP_CODE`. The docstring gives the reason that holds: the food skills run with the app's few packages, without the packages and the AWS login of the cloud part. A new test keeps the second half true:

```python
def test_the_app_needs_no_package_of_the_cloud():
    """The daily food review runs after a plain `uv sync`."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    names = {re.match(r"[a-z0-9_-]+", line)[0] for line in project["dependencies"]}
    assert names == {"openpyxl", "pyyaml", "requests", "tenacity", "tinydb"}
```

- [ ] **Step 4: Comments.** `s3.py`: signed by hand, so the app needs no AWS SDK and the food skills run with its few packages, also in a cloud session. `translator.py`: the two comments keep their reasons and values without "on the iPhone".
- [ ] **Step 5: Try a fresh installation.** In a new temporary folder: `git archive` of the work so far, `uv sync --no-dev`, then `uv run --no-dev python -c "import rich"` fails, `PYTHONPATH=src uv run --no-dev python -m omni_pilot.cli --help` works, and so does `… python .agents/skills/omni-pilot-custom-foods/scripts/recipe_tool.py --help`. Delete the folder.
- [ ] **Step 6: Run** all four suites, expect PASS.
- [ ] **Step 7: Commit** `refactor: remove the a-Shell path, the IPv4 workaround and the retinol script (BAR-194)`

---

### Task 3: What nothing uses any more

**Files:**
- Modify: `src/omni_pilot/{config,parser,macrofactor,enricher,analyzer,analysis_inputs}.py`, `config/{settings,custom_foods,supplements}.example.yaml`
- Delete: `config/reference_ranges.yaml`
- Test: `tests/{test_config,test_parser,test_macrofactor,test_enricher,test_analyzer,test_analysis_inputs}.py`, `tests/helpers.py`, `tests_cloud/{test_micronutrients,test_config_files}.py`

- [ ] **Step 1: First the tests that look at matches.** `count_outdated_matches` goes, but about 20 asserts in `tests/test_enricher.py` use it to see if a match is picked again. Add this helper there, replace every use by it (`== 1` → `is True`, `== 0` → `is False`), and run the file with the old function still in place. Expect PASS.

```python
def looked_up_again(food: str, db: TinyDB, *, weight_unknown: bool = False) -> bool:
    """Whether the next lookup of the food picks a new match, although its lookup text is the same."""
    return not enricher._is_reused(enricher._cached_entry(food, db), enricher._matched_by(weight_unknown))
```

  `TestCountOutdatedMatches` goes. Its rule for an entry with a newer stamp stays as a test with the helper. The two asserts about foods without a lookup text go, because the asserts above them already show that nothing was asked and changed.

- [ ] **Step 2: Prove it.** Let `_is_reused` always return `True`: tests about outdated, damaged and unfit matches FAIL. Undo.
- [ ] **Step 3: Remove from the app:**

| File | What |
| -- | -- |
| `enricher.py` | `count_outdated_matches` |
| `config.py` | `ReferenceRangesError`, `load_reference_ranges`, `load_supplements`, the names from `analysis_inputs` |
| `parser.py` | `has_food_log`, `parse_daily_expenditure`, `check_last_day`, `extract_unique_foods`; the "Quick Add" warning with the `logging.disable` around it and what only they needed; the names `PARTIAL_DAY_SHARE` and `is_placeholder_weight` from `macrofactor` |
| `macrofactor.py` | `read_daily_expenditure` |
| `analysis_inputs.py` | `LastDayCheck` |
| `analyzer.py` | the parameter and field `left_out_day`; the fields `total_food_entries`, `mapped_entries`, `skipped_entries`, `not_in_usda_entries`, `lookup_failed_entries`, `untranslated_entries`, `low_confidence_weight_pct`, `low_confidence_kcal_pct`, and the variables only they needed |

  The docstring of `parse_food_logs` says why a file is skipped without naming `analyze`: a file from the phone must not stop everything that reads all of them. `set_mapping`'s docstring in `translator.py`: the match goes now, because the daily review would keep reviewing the old one until the cloud has looked the food up.

- [ ] **Step 4: Their tests.**
  - Tests of a removed function go. `TestGetNutrientTarget` moves to `test_analysis_inputs.py` and imports from there. Tests of `is_placeholder_weight` import it from `macrofactor`.
  - In `test_analyzer.py`, an assert on a removed field goes when the same test checks the list of foods or the weights of that kind; otherwise it becomes an assert on `coverage["…_foods"]`. `test_low_confidence_kcal_pct*` and `test_left_out_day_is_kept_in_the_period` go.
  - `tests_cloud/test_micronutrients.py`: `test_food_planned_for_later_days_is_never_looked_at` asserts `result["period"] == {"start": "2026-01-05", "end": "2026-01-05", "days": 1}` instead of the count. `test_the_same_figures_as_the_app` leaves out the entries of `TODAY` itself, takes the names as `sorted({entry["food_name"] …})` and reads the example's targets with `yaml.safe_load`. What it compares doesn't change, and its comment no longer names `cli.cmd_analyze`.
  - `test_config_files.py`: `test_the_file_of_the_old_analyze_passes_too` goes. `test_shipped_reference_ranges_mark_the_partial_upper_limits` moves there and reads the example.
- [ ] **Step 5: Config files.** `git rm config/reference_ranges.yaml`; `git check-ignore config/reference_ranges.yaml` then names it. `settings.example.yaml` loses `output`, `gemini_api_key`, `gemini_model` and their comments. `custom_foods.example.yaml`: `recipe_tool.py check` (in the custom-foods skill) shows every ingredient's USDA name, so a wrong ID shows up there, and compares each recipe's macros with what was logged. `supplements.example.yaml` loses the paragraph about the local copy.
- [ ] **Step 6: Look for more.** Search `src/omni_pilot` for functions, constants, parameters and result fields that only tests use now, and check in the code of `a542124` (`git grep <name> a542124`) whether they were used before. Remove what this branch made unused. Report anything that isn't in the spec's list.
- [ ] **Step 7: Run** all four suites, expect PASS. `git diff a542124 --stat -- tests_cloud` shows changes only in the files named in this plan.
- [ ] **Step 8: Commit** `refactor: remove the code and settings only the old analyze used (BAR-194)`

---

### Task 4: What `make update-mapping` says

**Files:** Modify `src/omni_pilot/cli.py`, `tests/test_cli.py` (`TestCLIUpdateMapping`)

- [ ] **Step 1: Failing tests.** The last line of the output, by `out.splitlines()[-1]`:

| Test | Last line |
| -- | -- |
| `test_with_s3_pulls_first_and_pushes_the_change` | ``The cloud looks it up now, which can take a few minutes. `make pull` then brings the new match.`` |
| `test_with_s3_a_skipped_food` (new, `QUERY=skip`) | `The cloud leaves it out now, which can take a few minutes.` |
| `test_changes_the_lookup_text_on_local_files` | `Only the local files have changed.` |
| `test_with_s3_a_food_in_a_recipe` (new), `test_food_in_a_recipe_is_written_with_a_note` | none of the three sentences anywhere in the output |

  A refused push still ends with its error and none of the sentences: add the assert to `test_push_conflict_keeps_the_local_change_and_hints_pull`.

- [ ] **Step 2: Run** them, expect FAIL. **Step 3: Implement** at the end of `cmd_update_mapping`. **Step 4: Run** again, expect PASS.
- [ ] **Step 5: Commit** `feat: say what the cloud does after update-mapping (BAR-194)`

---

### Task 5: The food skills

**Files:**
- `my-skills` (clone at `~/Projects/my-skills`, on an old merged branch: don't touch its working tree): `skills/omni-pilot-custom-foods/{SKILL.md,scripts/recipe_tool.py}`, `skills/omni-pilot-daily-review/SKILL.md`
- `omni-pilot`: `.agents/skills/` and `skills-lock.json` through `npx skills`, `tests/test_recipe_tool.py`

- [ ] **Step 1: A worktree** of `my-skills` in a temporary folder: `git -C ~/Projects/my-skills fetch origin main`, then `worktree add <folder> -b alozay/bar-194-after-the-switch origin/main`.
- [ ] **Step 2: The installed state first.** Copy both skills from `.agents/skills/` of `omni-pilot` over it. The diff has to be only the two fixes: skipping an export with a renamed column (`recipe_tool.py`), and telling the user about it (daily review). Commit `fix: skip an export with a renamed column and tell the user about it`.
- [ ] **Step 3: Failing tests** in `omni-pilot`, `tests/test_recipe_tool.py`: the two parametrized rows with `"run analyze first"` expect `"the cloud looks it up"`. Add an assert for the heading of `review` for a food that isn't looked up yet: `"Not looked up yet (1): the cloud does it with the next export or in the check at 8:00, then run \`make pull\`"`.
- [ ] **Step 4: `recipe_tool.py`.** The heading above. `_approval_problem` and `_defer_problem`: ``has no USDA ID yet; the cloud looks it up with the next export or in the check at 8:00, then run `make pull` ``. First line of the docstring: `Find USDA ingredients and check omni-pilot custom food recipes before they are pushed.` "the app still fetches and caches them itself" → the cloud does.
- [ ] **Step 5: The custom-foods text.**
  - **Description:** add the new triggers in front of the old ones: `make analyze` or Claude names a food as uncertain (weak match, recipe fits poorly) or "not in USDA", or marks a recipe with ⚠. The old words ("Low-confidence matches", "⚠ macros off N%") stay.
  - **"The app only reads the file":** the app and the cloud.
  - **Table of verdicts,** `update-mapping`: `Matched again in the cloud right after the push`.
  - **After approving:** a later pull would overwrite the marks (no `analyze`).
  - **"Changing a lookup text":** the cloud searches the new text right after the push, which can take a few minutes, and the next `make pull` brings the new match.
  - **Workflow, step 1:** from the user's `make analyze` output or Claude's answer (uncertain foods, recipes marked ⚠, foods not in USDA), from a check-up, or from `flagged`.
  - **Workflow, step 6:** after the last change, run `make push`: only then the change counts, and the cloud updates the figures right after it. `make pull` would overwrite an edit that wasn't pushed. The rest of the step stays.
  - "in the report" about coverage → "in `make analyze`".
- [ ] **Step 6: The daily review text.** `Never: Run analyze` → `Run \`make analyze\``. Step 5: S3 refuses the upload when someone changed the recipes, or edited the same food, during this run. "the user or the app settled or changed them meanwhile" → the user or the cloud. No other step or command changes.
- [ ] **Step 7: Check** `grep -n "analyze" -r skills/omni-pilot-*`: only `make analyze` as the command on the Mac is left. `git diff` shows no changed step or command.
- [ ] **Step 8: Commit** `feat: describe the food skills for lookups in the cloud (BAR-194)` and push the branch with `git push -u origin alozay/bar-194-after-the-switch`.
- [ ] **Step 9: Install** in `omni-pilot`: `npx skills add "alperozaydin/my-skills#alozay/bar-194-after-the-switch" --skill omni-pilot-custom-foods --skill omni-pilot-daily-review -y`. Then `git status` shows only the two skills and `skills-lock.json` (both entries with the `ref`), and the installed files equal those of the branch (`diff -r`). Undo anything else it wrote.
- [ ] **Step 10: Run** `uv run pytest`, expect PASS. Remove the worktree of `my-skills`, keep its branch.
- [ ] **Step 11: Commit** `chore: install the food skills for lookups in the cloud (BAR-194)`

---

### Task 6: Documentation

**Files:** `README.md`, `CLAUDE.md`

Both describe the state after the switch day: the switch is on, and the way back is to turn it off. No "for now", no "until the switch", no history of what was removed.

- [ ] **Step 1: README**

| Part | Change |
| -- | -- |
| Introduction, features, diagram | Share an export from the phone, the cloud looks up new foods, ask Claude or run `make analyze` on the Mac. No HTML, a-Shell or pure Python. Targets come from `reference_ranges.yaml` in S3. The five steps under the diagram become those of the cloud |
| Setup | One file to copy (`settings.yaml`) with the USDA key, which the food skills need. The keys of the cloud are stored with `make set-api-keys`. S3 is still "optional" only for `update-mapping` and the food skills |
| Daily use | `make analyze` with its dates (moved from "What Am I Low In?"), then pull and push, then lookup texts. How an export on the Mac gets to S3: `push --export` |
| a-Shell and Shortcut | The chapter goes |
| Sharing data | Without iCloud, without the two points about what `analyze` saves; in "When a push is refused" without `analyze`. The way to undo stays |
| Cloud | "What Am I Low In?" loses "(switched off for now)"; correct every link to its heading. The tool, the lookups, the two config files, the checks and the keys are described as in use. `MICRONUTRIENTS_SWITCHED_ON` is named once as the way to turn all of it off |
| Deploy, step 5 | The access key goes into `settings.yaml` on the Mac, not on the iPhone |
| Development | Without `requirements.txt` |

- [ ] **Step 2: CLAUDE.md**
  - **Overview:** what the app and the cloud backend do now, without a-Shell and without the rule about pure Python.
  - **Commands:** `make analyze` with `START=` and `END=`. The old `analyze`, the backfill, `requirements.txt` and `analyze-cloud` go.
  - **Config files:** only `settings.yaml` has to be created. `supplements.yaml` and `reference_ranges.yaml` are only in S3.
  - **Architecture:** no fixed pipeline of the CLI. `parser.py`, `translator.py`, `enricher.py`, `analyzer.py`, `analysis_inputs.py` and `config.py` lose the removed names; `reporter.py` goes. Say which modules the functions run and which the food skills use. What the analyzer's texts say about "the reports" is about `make analyze` and the tool now.
  - **S3 storage:** the reason for the hand-made client. `upload_export` is used by `push --export`.
  - **Cloud backend, infrastructure, data flow:** the switch is on, `make analyze-cloud` → `make analyze`, the first block of the data flow is the lookup and the analysis as the functions run them.
  - **Rules:** the ones about `cmd_analyze` (stop without a report, pull first and save afterwards, the last day in the app), IPv4 and the workaround go. Those that hold for the cloud too stay with the code and the test that follow them now: no figures when nothing could be resolved, the 70% of a partly logged day (`is_partly_logged`), fiber, a recipe before any mapping, short connect timeouts, keys in headers. "Push" loses the sentences about `analyze`. "With the switch off …" stays, because the switch still exists.
  - The Health Index's sources and what `get_micronutrients` may show are correct already and stay.
- [ ] **Step 3: Check the names.** Every module, function and test that `CLAUDE.md` names exists: extract the words in backticks that look like `test_…` or `….py` and search for each. Every link inside the README points to a heading.
- [ ] **Step 4: Search** for what must be gone. Expect no line:

```bash
git grep -n -i "a-shell\|sync-iphone\|requirements\.txt\|jinja\|latest\.html\|analyze-cloud\|prefer_ipv4\|next .\?analyze\|cmd_analyze\|for now" -- . ':!docs' ':!uv.lock'
```

  "for now" may stay where it isn't about the switch; say where.
- [ ] **Step 5: Run** all four suites, expect PASS.
- [ ] **Step 6: Commit** `docs: describe micronutrients as the cloud works them out (BAR-194)`

---

### Task 7: Try the skills

Needs the user's own data, on the Mac only. Nothing from it goes into a repo, a commit or the final report, except counts.

- [ ] **Step 1: A copy.** In a new temporary folder: `git archive HEAD`, then `db/`, `data/` and the `config/*.yaml` of `/Users/seric/Projects/omni-pilot`, copied. Take the section `s3` out of the copied `settings.yaml` with a script that prints nothing, and `rm` the sync state in `db/`. In every command `env -u` the four `OMNI_PILOT_S3_*` variables. First check: `… omni_pilot.cli pull` answers `S3 is not configured`. Only then go on.
- [ ] **Step 2: A check-up** as the custom-foods skill says, without `make pull` and `make push`: `review`, `flagged`, `check`, `search` and `food` with one ingredient each, `approve` for one food, then `review --all`. `check`, `search` and `food` ask USDA with the user's key, a few requests in all.
- [ ] **Step 3: The commands of a daily review** in the same copy: `pending --limit 20`, `defer` for one food if there is one, a new recipe appended to the copy and `check`.
- [ ] **Step 4: `update-mapping`** in the copy ends with `Only the local files have changed.`
- [ ] **Step 5: Follow the texts** while doing this: is a step unclear, or does it name something that is gone? Correct it in `my-skills`, push, install again (Task 5, steps 8 to 11).
- [ ] **Step 6: Delete the folder,** and check that the original `db/`, `data/` and `config/` are unchanged (their SHA-256 before and after).

## After the plan

Not for the implementer. The session that started it checks the branch, then: `make analyze` against the deployed function says that the switch is off, `make infra-diff` shows only new code for the two functions, and both pull requests are opened with "Don't merge before the switch day (BAR-195)" on top, the one in `omni-pilot` as a draft.
