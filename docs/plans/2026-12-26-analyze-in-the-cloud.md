# `make analyze-cloud` Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (recommended for this plan) or superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `make analyze-cloud` prints all 35 nutrients over the archived history, with every doubt, in the same figures as `get_micronutrients`.

**Architecture:** The ingest function gets a command `analyze`: it runs the lookup step, then `micronutrients.analyze_periods`, and returns the figures as JSON. The rules that make figures ready to show move from the MCP tool to `shown_figures.py`, which both functions have. On the Mac, `commands.py` checks the dates, waits for a busy function, and `analysis_table.py` draws the answer with Rich.

**Tech Stack:** Python 3.14, sqlite3, boto3, Rich, pytest with moto.

**Spec:** `docs/specs/2026-12-26-analyze-in-the-cloud-design.md` (BAR-193). Read it first. Background: `CLAUDE.md`, and the specs of BAR-190, 191 and 192 that it names.

## Global Constraints

- The old `analyze`, `reporter.py`, `cli.py` and what `get_micronutrients` answers don't change. Their tests pass without a change to what they expect.
- No module in the package of `ingest` imports from `omni_pilot_cloud.server`. `omni_pilot` never imports `omni_pilot_cloud`. Modules only the Mac uses may import both.
- No food, recipe, date, figure, lookup text or key in a log line or in the text of a raised error. The answer to the Mac may hold them.
- A refusal is returned, never raised. A crash is raised as `IngestError`, outside of an `except` block, with `logs.describe`'s text.
- The command writes nothing but what the lookup step writes: no `index/status.json`, no email.
- `MICRONUTRIENTS_SWITCHED_ON` stays `False`. No new right, setting or dependency. No `SCHEMA_VERSION` change.
- No deploy, no AWS call, no real request to USDA or Gemini, no push, no pull request.
- This repo is public: made-up foods, figures and IDs only.
- Comments and docstrings in the style around them: plain English, only what the code can't say.
- Commit messages: one summary line, `feat: … (BAR-193)`.
- Tests: `uv run --group cloud pytest tests_cloud`, `uv run pytest`, `uv run --group infra pytest infra/tests`, `make lint`. Write down the numbers of passed tests before Task 1.

## Review Focus

1. **A terminal narrower than the table (80 columns):** texts wrap and no figure is cut or replaced by "…" (Task 4).
2. **No counted day in the last 14, but some in the last 56:** the 7-day nutrients read "no data" and "0 of 7 days", and the table still prints (Tasks 2 and 4).
3. **An uncertain food without any weight:** the app's lists leave it out, so it is named with its reason alone, without a crash (Task 2).
4. **Ctrl-C while the function runs or is busy:** one sentence instead of a traceback, exit code 1 (Task 5).
5. **The Mac's clock is in another time zone, or it is past midnight in Berlin only:** "today" is the day in Berlin (Task 5).

## File Structure

| File | Change |
| -- | -- |
| `src/omni_pilot_cloud/shown_figures.py` | **New,** both functions. From a `Nutrient` to the figures and words that are shown. No I/O |
| `src/omni_pilot_cloud/server/get_micronutrients.py`, `server/formats.py` | Use it. `amount` moves to `formats.py` |
| `src/omni_pilot_cloud/full_analysis.py` | **New,** `ingest`. The whole result as JSON, from a connection. No S3 |
| `src/omni_pilot_cloud/analyze_job.py` | **New,** `ingest`. Lookup step, then the analysis, then the answer |
| `src/omni_pilot_cloud/handler.py` | The command `analyze` and its log line |
| `src/omni_pilot_cloud/analysis_table.py` | **New,** Mac only. Prints the answer |
| `src/omni_pilot_cloud/commands.py`, `Makefile` | The command, its dates, the waiting |
| `infra/build.sh`, `infra/tests/test_build.py` | The new modules in the packages |

---

### Task 1: One place for shown figures

**Files:**
- Create: `src/omni_pilot_cloud/shown_figures.py`, `tests_cloud/test_shown_figures.py`
- Modify: `src/omni_pilot_cloud/server/get_micronutrients.py`, `src/omni_pilot_cloud/server/formats.py`, `infra/build.sh`

**Interfaces — produces,** in `shown_figures.py`, moved from the private functions of the tool with their docstrings:

```python
NO_DATA, TOO_FEW_DAYS = "no data", "too few days"
MOST_SOURCES = 3  # of a nutrient, or of a figure above its limit

def eaten(figures: NutrientResult) -> float            # _eaten
def share(one: Nutrient) -> int | None                 # _share
def is_lower_bound(one: Nutrient) -> bool              # _is_lower_bound
def status(one: Nutrient) -> str                       # _status
def figure_above_limit(figures: NutrientResult) -> float  # the _as_judged(...) call in _limit
def not_counted(coverage: CoverageResult) -> tuple[list[tuple[str, str]], float]
    # (food, reason) in the order of _UNCOUNTED, and their share of the food by weight in percent
```

and in `server/formats.py`: `amount(value: float) -> str` (`_amount`).

- [x] **Step 1: Failing tests.** `test_it_needs_neither_an_installed_package_nor_the_server`, like the one at the end of `test_micronutrients.py`. `test_foods_that_were_not_counted` for `not_counted`: one food per reason → names, `"lookup failed"`, `"not translated"`, `"not in USDA"` in this order, and the sum of the three shares. The other functions are covered by the tests of the tool.
- [x] **Step 2: Run** `uv run --group cloud pytest tests_cloud/test_shown_figures.py`, expect FAIL (no module).
- [x] **Step 3: Move the code.** The tool imports the functions, and nothing stays there twice. Add `shown_figures` to the list of `server` in `infra/build.sh`, after `micronutrients`.
- [x] **Step 4: Run** `uv run --group cloud pytest tests_cloud` and `uv run --group infra pytest infra/tests`, expect PASS with no existing test changed.
- [x] **Step 5: Commit** `refactor: move the rules for shown figures out of the MCP tool (BAR-193)`

---

### Task 2: The full analysis as data

**Files:**
- Create: `src/omni_pilot_cloud/full_analysis.py`, `tests_cloud/test_full_analysis.py`

**Interfaces**
- Consumes: Task 1, `analyze_periods`, `NUTRIENT_CATEGORIES`, `GOOD_DISTANCE`, `GOOD_FIT_DISTANCE`, `LOGGED_NUTRIENT`.
- Produces: `full_analysis(connection: sqlite3.Connection, first: date | None, last: date) -> FullAnalysis`, which raises `NoFigures`. The connection has rows of `sqlite3.Row`. Days are ISO texts, all values are JSON.

```python
class Source(TypedDict):
    name: str
    percent: float  # of the figure above the limit, not rounded

class Above(TypedDict):
    figure: float
    sources: list[Source]  # at most MOST_SOURCES

class NutrientRow(TypedDict):
    category: str
    name: str
    unit: str
    amount: float | None  # None without a counted day
    at_least: bool
    target: float | None
    share: int | None
    status: str  # as shown
    counted: int  # days of its period
    wanted: int | None  # None for named days
    limit: float | None
    limit_covers: str | None  # "supplements", "retinol", None for all of the intake
    supplement: float | None
    usda_data: float | None  # percent
    above: Above | None  # only with the status "above limit"
    needed: int  # days of its Averaging Period

class Estimate(TypedDict):
    logged_g: float
    estimated_g: float | None

class Uncertain(TypedDict):
    name: str
    reasons: list[str]  # as in DoubtfulFood
    usda_name: str | None  # of a weak match
    match_off: float | None  # macro distance, 0.31 for 31%
    estimates: list[Estimate]
    recipe_off: float | None

class LeftOut(TypedDict):
    reason: str
    days: list[str]

class PeriodData(TypedDict):
    wanted: int | None
    counted: list[str]
    searched: int
    left_out: list[LeftOut]
    no_data_before: str | None
    partly_logged: bool
    not_counted: list[tuple[str, str]]
    not_counted_pct: float
    uncertain_pct: float
    uncertain: list[Uncertain]

class RecipeFood(TypedDict):
    name: str
    off: float | None
    fits_poorly: bool  # GOOD_FIT_DISTANCE for a fitted weight, else GOOD_DISTANCE

class Recipe(TypedDict):
    name: str
    ingredients: list[tuple[str, float]]  # USDA name, share in percent
    foods: list[RecipeFood]

class FullAnalysis(TypedDict):
    first: str | None
    last: str
    supplements: str  # the state of supplements.yaml
    nutrients: list[NutrientRow]  # by category, in the order of NUTRIENT_CATEGORIES
    periods: list[PeriodData]  # shortest first
    recipes: list[Recipe]  # of the longest period, like the next one
    skipped: list[str]
    logged_fiber_pct: float | None  # of the period fiber is judged over
```

**Rules**
- `uncertain` is every food of `Doubts`, joined by name with `low_confidence_foods`, `estimated_weights` and `custom_recipes` of the same period's coverage. A food that isn't in these lists keeps `None` and `[]`.
- A period without a counted day has `result is None`: empty lists and 0 for the shares. Its nutrients have `amount`, `share`, `usda_data`, `limit` and `above` `None`, and the status "no data".

- [x] **Step 1: Failing tests,** with `connect`, `export_file`, `food_files` as in `test_micronutrients.py`:
  - `test_all_nutrients_by_category`: 35 rows, `[row["category"] …]` grouped in the order of `NUTRIENT_CATEGORIES`, names in its order too.
  - `test_the_answer_survives_json`: `json.loads(json.dumps(found))` equals `found` with tuples as lists, for an index with a recipe, a weak match, a placeholder and a left-out day.
  - `test_every_doubt_has_its_detail`: a weak match (`usda_name`, `match_off == 0.4`), a placeholder with a fit and one without (`estimated_g is None`), a recipe that fits poorly, at 2% of the calories. Whole `Uncertain` dicts by `==`.
  - `test_an_uncertain_food_without_weight`: a weak match with `grams=None` → named, `usda_name is None`.
  - `test_recipes_skipped_foods_and_fiber`: ingredients with shares of 60/40, two foods of one recipe with `fits_poorly` `True` and `False`, `skipped == ["Water"]`, and `logged_fiber_pct` from the 7-day period while the 28-day one has another share.
  - `test_a_short_period_without_days`: food only 20 days ago → vitamin C `status == "no data"`, `counted == 0`, `wanted == 7`; iron has figures.
  - `test_above_a_limit`: the three kinds of limit, `sources` with percents that add up, at most 3. With too few named days `above is None`.
  - `test_named_days`: one period, `wanted is None`, `no_data_before` and `partly_logged` as in `Days`.
  - `test_no_figures_is_raised`: missing ranges → `NoFigures` with `reason == "no_targets"`.
- [x] **Step 2: Run** `uv run --group cloud pytest tests_cloud/test_full_analysis.py`, expect FAIL.
- [x] **Step 3: Implement.**
- [x] **Step 4: Run** again, expect PASS.
- [x] **Step 5: Commit** `feat: give the whole micronutrient analysis as data (BAR-193)`

---

### Task 3: The function's command

**Files:**
- Create: `src/omni_pilot_cloud/analyze_job.py`, `tests_cloud/test_analyze_job.py`
- Modify: `src/omni_pilot_cloud/handler.py`, `infra/build.sh`, `infra/tests/test_build.py`
- Test: `tests_cloud/test_handler.py`

**Interfaces**
- Consumes: `run_lookups`, `reading`, `full_analysis`.
- Event: `{"command": "analyze", "first": "2026-01-01" | null, "last": "2026-01-05"}`.
- Produces, in `analyze_job.py`:

```python
class LookupTrouble(TypedDict):
    failed: int
    stopped: str | None  # as in LookedUp
    broken: list[str]  # why food files can't be used, each beginning with the file's name if it is known
    usda_key: str | None  # KeyTrouble
    gemini_key: str | None
    gone: list[str]  # names of recipes
    error: str | None  # why the step crashed

class Answer(TypedDict):
    analysis: FullAnalysis | None
    refused: str | None  # why there are no figures
    lookups: LookupTrouble | None  # None when nothing was looked up because of the switch

class Analyzed(NamedTuple):
    answer: Answer
    reason: str | None  # a fixed word for the log: of a refusal, else None

def analyze(store: Store, lookups: Lookups | None, first: date | None, last: date) -> Analyzed
```

**Rules**
- Without `lookups`: `refused` is ``The analysis in the cloud is switched off: MICRONUTRIENTS_SWITCHED_ON in infra/app.py is False.``, reason `switched_off`, and nothing is read.
- `run_lookups` brings the catalog up to date and builds a missing or outdated index, so an index is read only after it. Still none: `The Health Index has to be rebuilt: run make rebuild-index.`, reason `no_index`.
- `broken` is every reason in `food_files` with the state `invalid`, in the order of the rows, or `[found.broken]` when there is none. SQLite's refusals are only in the index.
- When the step crashed before it had a result (`found is None`), only `error` and `broken` say something: `failed` is 0, the rest `None` and `[]`.
- `NoFigures` → its text and its `reason`.
- `handler.run` logs one line after the one of the lookup step: `log("analyze", outcome, started, reason=…, not_counted=…)`. The outcome is `shown`, `refused` or `failed`, and `not_counted` is the number of foods in the longest period, left out when zero. It returns the `Answer`. A crash logs `describe(error)` and raises `IngestError(f"the analysis failed: {failure['error']}")`, like `_run_check`.

- [ ] **Step 1: Failing tests** in `test_analyze_job.py`, with the fixtures `store`, `lookups`, `services`, and exports and config files delivered with `deliver`:
  - `test_a_new_food_is_looked_up_and_counted`: `not_counted == []`, and the food's vitamin C is in the row.
  - `test_the_figures_come_although_lookups_failed`, parametrized: USDA `"timeout"`, `"wrong key"`, 429; Gemini `"wrong key"`; a key deleted from SSM; a broken recipe file; an SSM client that raises. Each gives an `analysis`, and the whole `LookupTrouble` by `==`.
  - `test_a_file_that_only_the_index_refuses`: a number SQLite can't store (see `test_what_sqlite_refuses_in_a_food_file_is_a_broken_file`) → `broken` has its reason.
  - `test_a_recipe_with_a_missing_id`: `gone == ["salad"]`.
  - `test_refused`, parametrized: targets missing, targets invalid, no nutrition data, nothing resolved with USDA down (with `lookups["failed"] > 0`) → `analysis is None`, the text of `NoFigures`, its reason.
  - `test_a_missing_index_is_built_first`: the index deleted → `analysis` is there, and `lookups["error"]` says why nothing was looked up. With `refuse_puts` for the index: reason `no_index`.
  - `test_switched_off`: refused, `services` got no request, no key read, no object written.
  - `test_no_status_and_no_email`: `index/status.json` keeps its version.
  - `test_the_same_figures_as_the_tool` belongs to Task 4.
- [ ] **Step 2: Failing tests** in `test_handler.py`: `test_the_analyze_command` (the lines are the lookup's and `{"job": "analyze", "outcome": "shown"}`), `test_a_refused_analysis_is_no_error` (outcome `refused`, `reason`, nothing raised), `test_a_failed_analysis` (`full_analysis` patched to raise `KeyError("SECRET")` → `IngestError` "the analysis failed: KeyError"), `test_the_analysis_logs_nothing_private` (made-up food, recipe and the dates asked for in none of the lines, for shown, refused and failed), and `analyze` in the test of the switch turned off.
- [ ] **Step 3: Run** both files, expect the new tests to FAIL.
- [ ] **Step 4: Implement.** In `infra/build.sh`, `ingest` gets `analyzer` from the app and `micronutrients`, `shown_figures`, `full_analysis`, `analyze_job`. `test_each_function_has_only_the_code_of_the_app_it_uses` gets `analyzer.py` for `ingest`.
- [ ] **Step 5: Run** the cloud and the infra tests, expect PASS.
- [ ] **Step 6: Commit** `feat: analyze the archived history in the ingest function (BAR-193)`

---

### Task 4: The table on the Mac

**Files:**
- Create: `src/omni_pilot_cloud/analysis_table.py`, `tests_cloud/test_analysis_table.py`

**Interfaces**
- Consumes: `Answer` and its parts (Tasks 2 and 3), `server.formats.amount` and `load`, `days.day` and `day_ranges`.
- Produces: `print_answer(answer: Answer, console: Console | None = None) -> int`, the exit code: 0 with an analysis, else 1. `cells(one: NutrientRow) -> tuple[str, ...]`: Nutrient, Per day, Target, Share, Status, Period or Limit, Supplement, USDA data. A gap is `–`.

**Rules**
- One Rich table, so the columns line up across categories: a bold row with the category's name before its nutrients. Every column has `overflow="fold"`. Without `console`: `Console()` in a terminal, else `Console(width=200)`. Lines outside of the table are printed with `soft_wrap=True`.
- Everything from a file goes through `Text`, with white space and line breaks joined to one space.
- Colours of the status: `ok` green, `below target` yellow, `far below target` red, `above limit` dark_orange, others dim.
- `Per day` is `at least 6.1 mcg` or `912 mcg`. The other cells have the tool's form (`_row`, `_period_or_limit`): `load` for target and limit, `28 days`, `5 of 7 days`, `3000 mcg (retinol only)`, `none`.
- Percentages: 0 is `0%`, below 1 `under 1%`. The share of uncertain calories is rounded down to a whole number, the share of not counted food has one decimal. "Off" and shares of recipes and sources are rounded to whole numbers.

**Texts,** in this order, each left out when there is nothing to say:

| What | Text |
| -- | -- |
| Title | `35 nutrients from food and supplements, per day, up to Sat 26 Dec 2026`; with named days the end of the tool's title (`on …`, ` (partly logged)`, `average of 14 fully logged days from … to …`); `from food` without a valid `supplements.yaml` |
| Above a limit | `Sodium: 2600 mg a day is above the limit of 2300 mg. Most from: bread 29%, feta 14%, ramen 11%.` For the other two kinds the tool's sentences (`_limit`) |
| "Too few days", "At least" | The tool's two explanations. The second without its sentence about "USDA data", which is a column here |
| No supplements | `supplements.yaml is missing in S3, so supplements aren't counted.` / `can't be used` |
| Fiber | `Fiber: 38% from MacroFactor's logged values, the rest from USDA.` Not at zero |
| Each period | `28 days: Sat 28 Nov 2026 to Fri 25 Dec 2026`, the tool's forms with too few or no days, and for named days `The days asked for:`. Below it, indented by 2: `No data before …`, `Left out: … (reason), …`, `Not counted: mochi (not in USDA), 1.2% of the food by weight`, `Uncertain: 4% of the calories` |
| Uncertain food, indented by 4 | `feta: weak match with Cheese, feta (off 31%)`, `ramen: estimated weight 100 g → 420 g`, `soup: placeholder weight 100 g, not estimated`, `muesli: recipe fits poorly (off 28%)`. Several doubts are joined by `; `, equal estimates by `×2`. Without details only the reason |
| Recipes | `Recipes used:`, then `  muesli: oats 60%, raisins 25%, almonds 15%` and `    for muesli (⚠ off 28%), bircher (off 6%)`, `not checked` without a distance |
| Skipped | `Skipped: creatine, water` |

A refusal prints its text instead of all this. After either come the failed lookups:

| Field | Line |
| -- | -- |
| `error` | `The food lookups didn't work: <error>.` |
| `broken` | `custom_foods.yaml can't be used: recipe 3 isn't valid. Changes to foods don't count until it is corrected.` Without a file's name: `The food files can't be used: <reason>. …` |
| `failed` | `5 lookups failed. They are tried again at the next run.` / `1 lookup failed. It is …` |
| `usda_key`, `gemini_key` | ``USDA rejects the API key. Run `make set-api-keys`.`` / `The USDA key is missing. …`; the same for Gemini; nothing for `unknown` |
| `stopped` | `rate_limited`: `USDA's limit of requests per hour is used up.` `failures`: `USDA didn't answer.` `time`: `The time for lookups was used up.` The other two are told by the keys |
| `gone` | `The recipe "salad" uses a USDA food that no longer exists, so its foods aren't counted.` One line each |

- [ ] **Step 1: Failing tests** with made-up `Answer`s and `Console(file=io.StringIO(), width=200)`:
  - `test_the_whole_output`: one answer with something in every row of the texts table except the variants, compared line by line.
  - One parametrized test per variant: the titles, the three limits, the period lines, the four kinds of uncertainty, `under 1%`, the recipes without a distance.
  - `test_the_lines_about_failed_lookups`, parametrized over every row of the second table, after a table (exit code 0) and after a refusal (1).
  - `test_the_colours`: `Console(force_terminal=True, color_system="truecolor")`, a style for each status.
  - `test_names_are_printed_as_they_are`: `"Soup [bold]x[/bold]"` and a name with a line break, on one line each.
  - `test_a_narrow_terminal_cuts_nothing`: `width=80`, no `…` in the output, and all digits of a long amount are there.
  - `test_output_that_is_no_terminal_keeps_its_width`: `print_answer(answer)` with `capsys` → every row of the table is one line.
  - `test_a_period_without_days`: `no data`, `0 of 7 days`.
- [ ] **Step 2: Failing test** `test_the_same_figures_as_the_tool`, in the same file: `full_analysis` through `json`, then `cells`, against the rows of `get_micronutrients` for the same connection. Every nutrient has the same per day (the tool's text up to ` (USDA data`), target, share, status, period or limit, and supplement. Parametrized: no dates; only an end; named days that are enough and too few; a partly logged day alone; the amounts of `test_amount_share_and_status_agree` and `test_a_figure_at_the_limit_agrees_with_the_status`; supplements missing.
- [ ] **Step 3: Run** the file, expect FAIL.
- [ ] **Step 4: Implement.**
- [ ] **Step 5: Run** again, expect PASS.
- [ ] **Step 6: Commit** `feat: print the full micronutrient table on the Mac (BAR-193)`

---

### Task 5: `make analyze-cloud`

**Files:**
- Modify: `src/omni_pilot_cloud/commands.py`, `Makefile`
- Test: `tests_cloud/test_commands.py`

**Interfaces**
- Consumes: `print_answer`, `server.periods.whole_period`, `days.today_in_berlin`.
- Produces: `analyze(client, start: str | None, end: str | None, now: datetime) -> int`; `_run(client, command, *, wait_s: int = 0, **event) -> dict | None`; `BUSY_RETRY_S = 5`, `BUSY_WAIT_S = 120`.
- Command line: `analyze [--start=…] [--end=…]`.

**Rules**
- An empty or blank date counts as not given. `whole_period(start, end, today_in_berlin(now), "day", 1)` gives the days, and without a start `first` is `None`. A `ReadableError` is printed with `START` for `start_date` and `END` for `end_date`, and nothing is called.
- First line: `Looking up new foods and working out the figures. This can take several minutes.`
- Only `TooManyRequestsException` is tried again, every `BUSY_RETRY_S` seconds until `BUSY_WAIT_S` have passed since the first try. It says once `The function is busy. Trying again for up to 2 minutes.` Then today's message.
- In messages the command is called `analysis` (`Could not start the analysis: …`, `Analysis failed: …`). The texts of the other two commands don't change.
- `KeyboardInterrupt` anywhere in the call or the waiting: `Stopped waiting. If the function has started, it goes on, and what it finds is saved.`, exit code 1.
- `Makefile`: target `analyze-cloud` with `$(if $(value START),--start=$(call shell_quote,START))` and the same for `END`, in `.PHONY` and in the help: `make analyze-cloud       - Print all nutrients over the archived history (START= and END= for certain days; switched off for now)`.

- [ ] **Step 1: Failing tests.** `FakeLambda` also takes a list of answers, and time is faked by patching `commands.time` (`sleep` moves `monotonic`):
  - `test_analyze`: the payload is `{"command": "analyze", "first": None, "last": "2026-01-05"}`, the table is printed, 0; a refusal, 1.
  - `test_the_dates`, parametrized: both, only start, only end, an end in the future (today), empty and blank texts.
  - `test_wrong_dates_call_nothing`: `5.1.2026`, a start in the future, a start after the end; no `start_date` or `end_date` in the output; 1.
  - `test_today_is_the_day_in_berlin`: `now` is 2026-01-04 23:30 UTC → `last == "2026-01-05"`.
  - `test_a_busy_function_is_tried_again`: busy twice, then an answer → 3 calls, one line about it, 0. Always busy → 25 calls in 120 seconds, today's message, 1.
  - `test_only_a_busy_function_is_tried_again`: `ReadTimeoutError`, `ConnectionClosedError`, another `ClientError`, a `FunctionError`, each after one busy try → no further call, the text, 1.
  - `test_the_other_commands_do_not_wait`: `rebuild_index` and `ingest_check` on a busy function → one call.
  - `test_ctrl_c`: `KeyboardInterrupt` from `invoke` and from `sleep`.
  - `test_main_analyzes`: `--start=2026-01-01` reaches `analyze`.
- [ ] **Step 2: Run** `uv run --group cloud pytest tests_cloud/test_commands.py`, expect the new tests to FAIL.
- [ ] **Step 3: Implement.** Check the Makefile with `make -n analyze-cloud START=2026-01-01`, `make -n analyze-cloud START=` and `make -n analyze-cloud`.
- [ ] **Step 4: Run** the cloud tests, expect PASS.
- [ ] **Step 5: Commit** `feat: add make analyze-cloud (BAR-193)`

---

### Task 6: Documentation and the whole suite

**Files:** `README.md`, `CLAUDE.md`, docstrings of `micronutrients.py` and `handler.py`

- [ ] **Step 1: README:** in "What Am I Low In?", the command with its dates, what it shows beyond Claude's answer, that it looks up new foods first and can take several minutes, and that it is switched off with the tool. In the section about the deploy: a change to the analysis needs both functions.
- [ ] **Step 2: CLAUDE.md,** in its style and with the names of the tests: the command under "Commands"; the five new or changed modules; `ingest` has the analyzer now, `server` has `shown_figures.py`; the data flow of the command; the invariants (same figures and statuses, a refusal is an answer because Lambda logs errors, only a busy function is tried again, the command changes neither the status nor sends an email). Correct what no longer holds: "but not the analyzer", "so far only in the package of `server` (BAR-193 will use it in `ingest`)", "`make analyze` will show the same".
- [ ] **Step 3: Find what is left:** `grep -rn "BAR-193\|will too\|will use it\|make analyze. won't" README.md CLAUDE.md src tests_cloud` and correct what no longer holds.
- [ ] **Step 4: Run** `make test`, `make test-cloud` and `make lint`, expect all to pass. `git diff origin/main --stat -- src/omni_pilot tests` shows no file.
- [ ] **Step 5: Commit** `docs: describe make analyze-cloud (BAR-193)`

## After the plan

Needs the user and is no part of the implementation: trying the table on a copy of the real index (`full_analysis` and `print_answer`, without lookups), the pull request, `make infra-diff`, the deploy of both functions with the switch off, and that `make analyze-cloud` then says that it is off.
