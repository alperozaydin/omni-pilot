# Single Nutrients and Certain Days Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `get_micronutrients` gets the optional parameters `nutrients`, `start_date` and `end_date`, names the foods behind a nutrient, and mentions uncertain matches and weights when they matter (BAR-190).

**Architecture:** `micronutrients.py` picks the days (default periods or exactly the named ones), runs the app's analysis and works out the doubts, because `make analyze` (BAR-193) will use the same. `server/get_micronutrients.py` checks the parameters and writes the text. `server/tools.py` offers the parameters and describes them.

**Tech Stack:** Python 3, sqlite3, the MCP Python SDK, pytest. No new package.

**Spec:** `docs/specs/2026-12-26-single-nutrients-and-days-design.md`

## Global Constraints

- Nothing under `src/omni_pilot/` changes, and neither do the index tables or `SCHEMA_VERSION`.
- `micronutrients.py` imports nothing of `server/` and no installed package (`test_it_needs_neither_an_installed_package_nor_the_server`).
- `MICRONUTRIENTS_SWITCHED_ON` stays `False`. The nine other tools and the server's instructions don't change.
- A wrong parameter gives a `ReadableError` without `age`. A "nothing found" error has the age. Its `reason` is a fixed word, because it is logged.
- Every name from a file goes through `one_line` before it is shown.
- This repo is public: only made-up foods, amounts and dates in tests and docs.
- No deploy, no AWS call, no push, no pull request.
- Commits: one summary line, conventional prefix, ending in `(BAR-190)`, plus the attribution lines your session asks for.
- Tests: `uv run --group cloud pytest tests_cloud/<file> -v`; the whole cloud suite takes about 2 minutes.

## Review Focus

- A single nutrient sent as a text instead of a list: a readable error that names `nutrients`, no crash (Task 3).
- The same nutrient asked for twice, by its full and its short name: one row (Task 3).
- A name without a letter, such as `""` or `"()"`: the error with all names, never every nutrient (Task 3).
- `start_date` centuries before the first data: `No data before …`, no list of days, no crash (Tasks 1 and 4).
- Yesterday and today asked for, both partly logged: an error that says to ask for one alone (Task 1).

---

### Task 1: The days a question names

**Files:**
- Modify: `src/omni_pilot_cloud/micronutrients.py`
- Test: `tests_cloud/test_micronutrients.py`, `tests_cloud/test_server_get_micronutrients.py` (only texts that change)

**Interfaces:**
- Produces, all in `micronutrients.py`:
  - `analyze_periods(connection: sqlite3.Connection, last: date, *, first: date | None = None, keys: Collection[str] | None = None) -> Micronutrients`. Without `first`: the Averaging Periods up to `last`, as today. With it: one period of exactly `first` to `last`. `keys`: only these nutrients, in the order of the ranges, and only the period lengths they need. The analyzer still gets the full ranges, because it treats fiber differently when it isn't in them.
  - `nutrient_names(connection: sqlite3.Connection) -> dict[str, str]`: nutrient key to its name in the Reference Ranges. Raises the same `NoFigures` as `analyze_periods` when they are missing or invalid.
  - `Days.wanted: int | None` (`None` for named days), and new last fields `partly_logged: bool = False` (the only day asked for, not finished) and `no_data_before: date | None = None` (the first day with data, when `first` is earlier). `searched` is the number of calendar days looked at; for named days from the first one with data.
  - `Nutrient.needed: int` (its Averaging Period, the last field) and the property `Nutrient.judged -> bool`: `True` for the default periods, for named days only when at least `needed` days count.

- [ ] **Step 1: Write the failing tests** in `test_micronutrients.py`

```python
def test_exactly_the_named_days(tmp_path):
    connection = connect(tmp_path, export_file(foods=bread(*range(10))), food=FILES)
    [period] = analyze_periods(connection, back(1), first=back(3)).periods
    assert period.days == Days(None, (back(3), back(2), back(1)), {}, 3)
    assert period.result["period"]["days"] == 3


@pytest.mark.parametrize(("begin", "judged"), [(5, False), (6, True), (8, True)])
def test_a_status_needs_as_many_days_as_the_averaging_period(tmp_path, begin, judged):
    connection = connect(tmp_path, export_file(foods=bread(*range(40))), food=FILES)
    found = by_key(analyze_periods(connection, TODAY, first=back(begin)))
    assert (found["vitamin_c_mg"].judged, found["vitamin_c_mg"].needed) == (judged, 7)
    assert (found["iron_mg"].judged, found["iron_mg"].needed) == (False, 28)
    assert all(one.judged for one in analyze_periods(connection, TODAY).nutrients)


def test_only_days_that_count_make_a_status(tmp_path):
    connection = connect(tmp_path, export_file(foods=bread(0, 1, 2, 4, 5, 6)), food=FILES)
    found = analyze_periods(connection, TODAY, first=back(6))  # 7 calendar days, 6 with food
    assert found.periods[0].days.left_out == {"no data": (back(3),)}
    assert not by_key(found)["vitamin_c_mg"].judged


def test_named_days_have_the_figures_of_the_same_default_period(tmp_path):
    foods = [row for one in range(10) for row in bread(one, kcal=300 + one)]
    connection = connect(tmp_path, export_file(foods=foods), food=FILES)
    default, named = analyze_periods(connection, TODAY), analyze_periods(connection, TODAY, first=back(6))
    assert named.periods[0].result == default.periods[0].result


def test_the_default_periods_up_to_an_earlier_day(tmp_path):
    connection = connect(tmp_path, export_file(foods=bread(*range(40))), food=FILES)
    short, long = analyze_periods(connection, back(5)).periods
    assert (short.days.counted[0], short.days.counted[-1]) == (back(11), back(5))
    assert (long.days.counted[0], long.days.counted[-1]) == (back(32), back(5))


def test_only_the_periods_of_the_nutrients_asked_for(tmp_path):
    connection = connect(tmp_path, export_file(foods=bread(*range(40))), food=FILES)
    found = analyze_periods(connection, TODAY, keys={"vitamin_c_mg", "calcium_mg"})
    assert [one.key for one in found.nutrients] == ["vitamin_c_mg", "calcium_mg"]
    assert [one.days.wanted for one in found.periods] == [7]


def partly_logged_today(tmp_path, *days: int, **cells: object) -> sqlite3.Connection:
    """300 of 2400 kcal on each of these days. Only the last one counts as partly logged."""
    export = export_file([quick_day(back(one).isoformat(), expenditure=2400) for one in days],
                         bread(*days, kcal=300, **cells))
    return connect(tmp_path, export, food=FILES)


def test_a_partly_logged_day_alone_and_among_others(tmp_path):
    connection = partly_logged_today(tmp_path, 0, 1)
    alone = analyze_periods(connection, TODAY, first=TODAY).periods[0]
    assert alone.days == Days(None, (TODAY,), {}, 1, partly_logged=True)
    assert alone.result["period"]["days"] == 1
    both = analyze_periods(connection, TODAY, first=back(1)).periods[0]
    assert both.days == Days(None, (back(1),), {"partly logged": (TODAY,)}, 2)


def test_named_days_before_the_first_data_are_not_listed(tmp_path):
    connection = connect(tmp_path, export_file(foods=bread(0, 2)), food=FILES)
    [period] = analyze_periods(connection, TODAY, first=date.min).periods
    assert period.days == Days(None, (back(2), TODAY), {"no data": (back(1),)}, 3, no_data_before=back(2))


@pytest.mark.parametrize(("first", "last", "reason", "text"), [
    (back(1), back(1), "no_days", "There are no figures for Sun 4 Jan 2026: no data. "
     "Nearest days that can be counted: Sat 3 Jan 2026 and Mon 5 Jan 2026."),
    (back(4), back(3), "no_days", "No day from Thu 1 Jan 2026 to Fri 2 Jan 2026 has foods that can be counted, so "
     "there are no figures. Left out: Thu 1 Jan 2026 (no data), Fri 2 Jan 2026 (none of its foods could be counted). "
     "Nearest days that can be counted: Tue 30 Dec 2025 and Sat 3 Jan 2026."),
    (back(9), back(8), "no_data", "There is no nutrition data up to Sun 28 Dec 2025. "
     "Nearest day that can be counted: Tue 30 Dec 2025."),
    (None, back(8), "no_data", "There is no nutrition data up to Sun 28 Dec 2025. "
     "Nearest day that can be counted: Tue 30 Dec 2025."),
])
def test_no_figures_for_named_days(tmp_path, first, last, reason, text):
    foods = [*bread(0, 2, 6), food(back(3).isoformat(), "Water")]
    with pytest.raises(NoFigures) as raised:
        analyze_periods(connect(tmp_path, export_file(foods=foods), food=FILES), last, first=first)
    assert (str(raised.value), raised.value.reason) == (text, reason)


def test_several_partly_logged_days_can_be_asked_for_alone(tmp_path):
    connection = partly_logged_today(tmp_path, 0)
    with pytest.raises(NoFigures) as raised:
        analyze_periods(connection, TODAY, first=back(1))
    assert str(raised.value).endswith("Mon 5 Jan 2026 (partly logged). A partly logged day is shown when it is the "
                                      "only day asked for.")


def test_a_partly_logged_day_without_a_usable_food(tmp_path):
    export = export_file([quick_day("2026-01-05", expenditure=2400)], [food("2026-01-05", "Water", 300)])
    with pytest.raises(NoFigures, match="no figures for Mon 5 Jan 2026: none of its foods could be counted"):
        analyze_periods(connect(tmp_path, export, food=FILES), TODAY, first=TODAY)


def test_nutrient_names(tmp_path):
    connection = connect(tmp_path, food=FILES)
    names = nutrient_names(connection)
    assert (len(names), names["b12_cobalamin_mcg"]) == (35, "Vitamin B12 (Cobalamin)")
    set_missing(connection, RANGES_KEY)
    with pytest.raises(NoFigures, match="reference_ranges.yaml is missing"):
        nutrient_names(connection)
```

For named days before the first data (`test_named_days_before_…`), an export covers only the days it has rows for, so `back(1)` is "no data". When an expected text and the fixture's real days disagree, check the fixture first; the sentence forms are fixed.

- [ ] **Step 2: Run them and see them fail**

Run: `uv run --group cloud pytest tests_cloud/test_micronutrients.py -v`
Expected: the new tests FAIL (unexpected keyword `first`, no `nutrient_names`), all others pass.

- [ ] **Step 3: Implement**

  - Split `_WHY_NOT` into two columns, `partly` (today's condition for `partly logged`) and `reason` (the CASE without it), so the day asked for alone can be judged without the mark. For every other use the order of reasons stays: `no food logged`, then `partly logged`, then the rest.
  - The first data is `MIN(date)` over all days. No day at all: `There is no nutrition data in the Health Index yet.` The first data after `last`: `There is no nutrition data up to <last>.` Both have the reason `no_data`.
  - `NoFigures.first` for named days is `first`, so the open problems of the asked days are found.
  - After the sentences for `no_days` and for "up to": `Nearest day that can be counted: X.` or `Nearest days that can be counted: X and Y.`, the last one before the days looked at and the first one after `last`, by the same rules; nothing when there is none.
  - The sentence about a day asked for alone is added when several days were named and one of them is partly logged. It comes before the nearest days.
  - Never step day by day over a stretch before the first data (`date.min` is allowed).

- [ ] **Step 4: Update the texts that change on purpose.** In `test_no_figures`, "only planned food" now reads `There is no nutrition data up to Mon 5 Jan 2026.`. Any other existing test that fails is a mistake in the code, unless its only difference is the sentence about the nearest days.

- [ ] **Step 5: Run and see them pass**

Run: `uv run --group cloud pytest tests_cloud/test_micronutrients.py tests_cloud/test_server_get_micronutrients.py tests_cloud/test_server_open_problems.py tests_cloud/test_integration.py`
Expected: PASS

- [ ] **Step 6: Commit** — `feat: let the Micronutrient Analysis cover exactly the named days (BAR-190)`

---

### Task 2: Doubts and the share of USDA data

**Files:**
- Modify: `src/omni_pilot_cloud/micronutrients.py`, `src/omni_pilot_cloud/server/get_micronutrients.py`
- Test: `tests_cloud/test_micronutrients.py`, `tests_cloud/test_server_get_micronutrients.py`

**Interfaces:**
- Consumes: `analyze_periods` from Task 1.
- Produces, in `micronutrients.py`:
  - `DoubtfulFood(name: str, kcal: float, reasons: tuple[str, ...])`, frozen. `kcal` is the total of its uncertain entries. `reasons` in this order: `"weak match"`, `"estimated weight"`, `"recipe fits poorly"`.
  - `Doubts(kcal_pct: float, foods: tuple[DoubtfulFood, ...])`, frozen. The share of the calories of all entries whose food is counted, not rounded, 0 when those have no calories. `foods` by `kcal`, largest first, then by name.
  - `Period.doubts: Doubts | None = None`, `None` without a counted day.

- [ ] **Step 1: Write the failing tests**

In `test_micronutrients.py`, one test per rule, each asserting the whole `Doubts`:

```python
def test_an_entry_with_several_doubts_counts_once(tmp_path):
    """A photo meal of a weakly matched food is uncertain twice."""
    macros = {"protein": 9, "fat": 5, "carbs": 14}
    files = food_files({"Test Bread": BREAD,
                        "Test Lasagne": {"macros": macros, "confidence": "weak", "distance": 0.4}})
    foods = [*bread(0, kcal=300), food(TODAY.isoformat(), "Test Lasagne", 700, grams=100, protein=45, fat=25, carbs=70)]
    period = analyze_periods(connect(tmp_path, export_file(foods=foods), food=files), TODAY).periods[0]
    assert period.doubts == Doubts(70, (DoubtfulFood("Test Lasagne", 700, ("weak match", "estimated weight")),))
```

Also:
  - `test_only_the_entries_with_a_placeholder_are_uncertain`: one food with a good match, 250 g for 300 kcal and a photo entry of 700 kcal → `Doubts(70, (DoubtfulFood(name, 700, ("estimated weight",)),))`.
  - `test_a_recipe_that_fits_poorly`: parametrized on both sides of `GOOD_DISTANCE` for real weights and of `GOOD_FIT_DISTANCE` for a food with only placeholder weights; poorly means strictly above. A recipe without a distance (`None`) isn't poor.
  - `test_foods_that_are_not_counted_are_in_no_share`: skipped, not translated and "not in USDA" foods change neither the share nor the list, also when their weight is a placeholder.
  - `test_each_period_has_its_own_doubts`: a weak match eaten 20 days ago is in the doubts of the 28 days and not of the 7.
  - `test_entries_without_calories`: a weak match with empty calories only → `Doubts(0, (DoubtfulFood(name, 0, ("weak match",)),))`.

In `test_server_get_micronutrients.py`:

```python
@pytest.mark.parametrize(("doubtful", "line"), [
    (99, None),  # 9.9%
    (100, "Uncertain: 10% of the calories, most from Test Feta (weak match)."),
    (109, "Uncertain: 10% of the calories, most from Test Feta (weak match)."),
])
def test_doubts_are_named_from_10_percent_of_the_calories(tmp_path, doubtful, line):
    files = food_files({"Test Bread": {"nutrients": {"iron_mg": 1}},
                        "Test Feta": {"nutrients": {"iron_mg": 1}, "confidence": "weak"}})
    log = [food(back(0), "Test Bread", 1000 - doubtful), food(back(0), "Test Feta", doubtful)]
    answer = get_micronutrients(connect(tmp_path, export_file(foods=log), food=files), TODAY)
    [short, long] = [part.splitlines() for part in answer.split("\n\n")[-3:-1]]
    assert ([one for one in short if "Uncertain" in one] == [one for one in long if "Uncertain" in one]
            == ([line] if line else []))
```

  - `test_the_three_most_uncertain_foods_are_named`: four weak foods → the 3 with the most calories, in that order; one of them is also estimated and reads `(weak match, estimated weight)`.
  - `test_the_share_of_usda_data`: 100 g with a value and 300 g without → `at least 7 mg (USDA data: 25%)`; a nutrient without any value → `at least 0 mg (USDA data: 0%)`; a nutrient on target with a gap has no share; no counted weight at all (`coverage_pct` is `None`) → `at least 0 mg` without brackets.

- [ ] **Step 2: Run them and see them fail**

Run: `uv run --group cloud pytest tests_cloud/test_micronutrients.py tests_cloud/test_server_get_micronutrients.py`
Expected: only the new tests FAIL.

- [ ] **Step 3: Implement.** `Doubts` is worked out from the entries that `estimate_weights` returned (an uncertain weight has the key `weight_estimate`) and the `EnrichmentResult`, with `GOOD_DISTANCE` and `GOOD_FIT_DISTANCE` from `omni_pilot.matcher`. In the tool:
  - The line is the last one of its period's section, from 10% (allow for float error: exactly 10% counts), the percentage rounded down, at most 3 foods.
  - The share stands in the amount's cell when `is_floor` and `coverage_pct` isn't `None`, written with `_amount`.
  - `_AT_LEAST` becomes: `"At least" means that some of the foods eaten weren't counted or that USDA has no value for them, so the true amount can only be higher. "USDA data" is the share of the food, by weight, that has a value.`

- [ ] **Step 4: Update the existing expectations** for the new cell text and the new sentence only. In `test_the_sample_answer`, vitamin D reads `at least 6 mcg (USDA data: 12.3%)`.

- [ ] **Step 5: Run and see them pass**, with the command of Step 2 plus `tests_cloud/test_integration.py`. Expected: PASS

- [ ] **Step 6: Commit** — `feat: say how much of the figures is uncertain (BAR-190)`

---

### Task 3: Single nutrients

**Files:**
- Modify: `src/omni_pilot_cloud/server/get_micronutrients.py`, `src/omni_pilot_cloud/server/tools.py`
- Test: `tests_cloud/test_server_get_micronutrients.py`, `tests_cloud/test_server_app.py`

**Interfaces:**
- Consumes: `nutrient_names` and `analyze_periods(…, keys=…)` from Task 1.
- Produces: `get_micronutrients(connection: sqlite3.Connection, today: date, nutrients: list[str] | None = None) -> str`, and the tool's parameter `nutrients: list[str] | None = None`. An empty list counts as not given, as `metrics` of `get_fitness_trend` does.

- [ ] **Step 1: Write the failing tests** in `test_server_get_micronutrients.py`

```python
@pytest.mark.parametrize(("asked", "names"), [
    (["Vitamin B12 (Cobalamin)"], ["Vitamin B12 (Cobalamin)"]),
    (["vitaminb12"], ["Vitamin B12 (Cobalamin)"]),
    ([" COBALAMIN "], ["Vitamin B12 (Cobalamin)"]),
    (["EPA+DHA"], ["Omega-3 (EPA + DHA)"]),
    (["omega 3"], ["Omega-3 (ALA)", "Omega-3 (EPA + DHA)"]),
    (["Omega-3 (ALA)"], ["Omega-3 (ALA)"]),
    (["iron", "Iron", "Vitamin C"], ["Vitamin C", "Iron"]),  # each once, in the order of the ranges
])
def test_the_names_of_nutrients(tmp_path, asked, names):
    connection = of_bread(tmp_path, {})
    assert list(rows(get_micronutrients(connection, TODAY, asked))) == names


@pytest.mark.parametrize("asked", ["Vitamin Q", "", "()", "Vitamin", "x" * 10_000])
def test_an_unknown_nutrient_names_those_there_are(tmp_path, asked):
    connection = of_bread(tmp_path, {})
    with pytest.raises(ReadableError) as raised:
        get_micronutrients(connection, TODAY, ["Iron", asked])
    text = str(raised.value)
    assert text.startswith(f'There is no nutrient "{one_line(asked, 50)}". There are: Vitamin A, Vitamin C, ')
    assert text.endswith("Tryptophan, Valine.") and "Data has arrived" not in text
    assert raised.value.reason == "unknown_nutrient"
```

  (`of_bread` without nutrients gives every row the same share, so rows keep the order of the ranges.)

  - `test_a_nutrient_with_its_foods`: 4 foods with 40, 30, 20 and 10 mg of vitamin C and a supplement of 100 mg → the line `Vitamin C: most from Test Bread 20%, Test Feta 15%, Test Olives 10%.`; the title is `1 nutrient from food and supplements, per day, up to Mon 5 Jan 2026.` and `It is averaged over its own number of fully logged days.`; only the section `7 days` follows.
  - `test_a_custom_food_is_one_food`: a recipe of two ingredients that both have the nutrient → one name with its whole share.
  - `test_a_nutrient_that_no_food_has`: `Vitamin D: none from food.`, also with a supplement.
  - `test_the_sources_of_a_limit_are_named_once`: sodium above its limit and asked for → `Sodium: 2900 mg a day is above the limit of 2300 mg.` and `Sodium: most from …`, with no `Most from` in the first line; for vitamin A above its retinol limit both lists stand there.
  - `test_the_overview_has_no_foods`: without `nutrients`, no line has `most from` for a nutrient within its limit.
  - `test_ranges_missing` for a call with `nutrients`: the same error as without, with the age of the data.
  - No counted day in the period asked for: the error of `analyze_periods`, not a row with `no data`.

In `test_server_app.py`, through the server in both protocol versions:
  - `{"nutrients": ["iron"]}` answers one row.
  - `{"nutrients": "iron"}` is an error that starts with `nutrients`.
  - `{"nutrients": ["PRIVATE"]}` is an error, and its log line has the reason `unknown_nutrient` and no `PRIVATE`.
  - `{"x": 1}` answers `get_micronutrients has no parameter 'x'. It has: nutrients.` This replaces `test_a_tool_without_parameters_says_so`.

- [ ] **Step 2: Run them and see them fail**

Run: `uv run --group cloud pytest tests_cloud/test_server_get_micronutrients.py tests_cloud/test_server_app.py`
Expected: only the new and changed tests FAIL.

- [ ] **Step 3: Implement**
  - Compare names with `formats.letters`. A full name wins; otherwise the part before the brackets at the end or the part in them. What has no letters matches nothing.
  - Shares are of the sum of all `food_amounts` plus the supplement, written with `whole`.
  - The notes stand in this order: limits, foods, "at least", supplements. Limits and foods each follow the order of the rows.
  - `_Server.call_tool` loses its `It has none.` branch, since every tool has a parameter now.
  - The description replaces `No parameters.` with: `Without parameters: all nutrients.` and `nutrients: a list of names, such as ["Vitamin B12", "Iron"]. Each comes with the 3 foods it mostly comes from. Case and spaces don't matter.`

- [ ] **Step 4: Run and see them pass**, with the command of Step 2. Expected: PASS

- [ ] **Step 5: Commit** — `feat: ask Claude about single nutrients and their foods (BAR-190)`

---

### Task 4: Certain days, and the documentation

**Files:**
- Modify: `src/omni_pilot_cloud/server/get_micronutrients.py`, `src/omni_pilot_cloud/server/tools.py`, `CLAUDE.md`, `README.md`
- Test: `tests_cloud/test_server_get_micronutrients.py`, `tests_cloud/test_server_app.py`, `tests_cloud/test_server_open_problems.py`, `tests_cloud/test_integration.py`

**Interfaces:**
- Consumes: `analyze_periods(…, first=…)`, `Days.partly_logged`, `Days.no_data_before`, `Nutrient.judged`, `Nutrient.needed` from Task 1; the notes from Tasks 2 and 3; `periods.whole_period(start, end, today, "day", 1)` for reading the dates (it cuts the end to `today` and has the errors of the other tools).
- Produces: `get_micronutrients(connection, today, nutrients=None, start_date: str | None = None, end_date: str | None = None) -> str`, and the same two parameters of the tool.

- [ ] **Step 1: Write the failing tests** in `test_server_get_micronutrients.py`

```python
def test_the_answer_for_one_day(tmp_path):
    foods = {"carrots": {"vitamin_a_mcg": 480, "retinol_mcg": 0}, "eggs": {"vitamin_a_mcg": 210, "retinol_mcg": 200},
             "feta": {"vitamin_a_mcg": 90, "retinol_mcg": 90, "vitamin_d_mcg": 1}}
    files = food_files({name: {"nutrients": nutrients} for name, nutrients in foods.items()})
    log = [row for name in foods for row in eaten(name, *range(3))]
    connection = connect(tmp_path, export_file(foods=log), food=files)
    replace_config(connection, SUPPLEMENTS_KEY, {"vitamin_d_mcg": 5}, '"e"')
    day = back(1)
    assert get_micronutrients(connection, TODAY, ["vitamin a", "vitamin d"], day, day) == """\
2 nutrients from food and supplements, per day, on Sun 4 Jan 2026.
Nutrient  | Per day                           | Target  | Share | Status       | Limit                   | Supplement
Vitamin D | at least 6 mcg (USDA data: 33.3%) | 20 mcg  | 30%   | too few days | 100 mcg                 | 5 mcg
Vitamin A | 780 mcg                           | 850 mcg | 91%   | too few days | 3000 mcg (retinol only) |

Vitamin D: most from feta 17%.
Vitamin A: most from carrots 62%, eggs 27%, feta 12%.
"Too few days": a status needs 28 fully logged days. Fewer don't show whether intake is enough.
"At least" means that some of the foods eaten weren't counted or that USDA has no value for them, so the true amount \
can only be higher. "USDA data" is the share of the food, by weight, that has a value.

Data has arrived up to: nutrition Mon 5 Jan 2026, no workouts yet, no strength sessions yet."""
```

The other tests, with these exact texts:
  - `test_the_title_of_named_days`: `…, per day, average of 3 fully logged days from Sat 3 Jan 2026 to Mon 5 Jan 2026.`; `average of 1 fully logged day from … to …`; a partly logged day alone `…, per day, on Mon 5 Jan 2026 (partly logged).`
  - `test_exactly_enough_days_give_a_status`: 7 named days → vitamin C has a status and iron `too few days`; 6 → both `too few days`; 28 → no `too few days` and no sentence about it.
  - `test_the_sentence_about_too_few_days`: all nutrients on one day → `"Too few days": a status needs 7 or 28 fully logged days, depending on the nutrient. Fewer don't show whether intake is enough.`; three lengths read `7, 14 or 28`. Only the lengths of nutrients without a status are named.
  - `test_the_three_kinds_of_limit_in_the_column`: `2300 mg`, `250 mg (supplements only)`, `3000 mcg (retinol only)`, `none`.
  - `test_too_few_days_have_no_line_about_a_limit`: sodium far over its limit on one day → `too few days`, and no `is above the limit`. The amount keeps the decimal that was judged.
  - `test_the_order_with_named_days`: over 7 days, first the nutrients with a status in today's order, then `too few days`, by share, lowest first.
  - `test_the_notes_on_named_days`: one section, in this order: `No data before Thu 1 Jan 2026.`, `Left out: …`, `Not counted: …`, `Uncertain: …`. Without any of them there is no such section.
  - `test_only_an_end_date`: the same rows and sections as without dates, up to that day; `today` moved to that day gives the same text.
  - `test_only_a_start_date`: up to today, the same as with `end_date` today.
  - `test_an_end_date_in_the_future_is_today`, for a call with and without `start_date`.
  - `test_wrong_dates`: `end_date has to be a day in the form 2026-01-05.`, `start_date 2026-01-06 is in the future. Use an earlier day.`, `start_date 2026-01-04 is after end_date 2026-01-02. …`; none has the age of the data.
  - `test_a_day_without_data_names_the_nearest`: the text of `analyze_periods`, then the age of the data.
  - `test_all_parameters_together`: two nutrients over 7 named days.
  - `test_the_longest_answer_fits`: all 35 nutrients by name, `start_date="0001-01-01"`, 400 days with every second one missing, four foods with 120-character names, two of them with weak matches → at most `MAX_CHARACTERS`, 35 rows, the last line there.

In the other files:
  - `test_server_app.py`: each parameter alone and all three together through the server; `It has: nutrients, start_date, end_date.`; the schema's properties are exactly these three, none required; the description has every sentence of Step 3 in the checked parts.
  - `test_server_open_problems.py`: a problem that only affects days outside the named ones isn't named, one inside is, for an answer and for a "no figures" error.
  - `test_integration.py`: from the food files to the answer for `start_date` and `end_date` of the day with food, with `nutrients`.

- [ ] **Step 2: Run them and see them fail**

Run: `uv run --group cloud pytest tests_cloud/test_server_get_micronutrients.py tests_cloud/test_server_app.py tests_cloud/test_server_open_problems.py tests_cloud/test_integration.py`
Expected: only the new and changed tests FAIL.

- [ ] **Step 3: Implement.** The notes stand in this order: limits, foods, too few days, "at least", supplements. The description of the tool becomes:

```
What the user gets too little or too much of: all vitamins, minerals, omega-3 fats, fiber and amino acids per day,
from food and supplements, each compared with the user's own target and limit. It also says what is missing from the
figures: days that weren't fully logged and foods that couldn't be counted.

Leave the dates out for "What am I low in?" and "Do I get enough …?", also with "today": one day says little, so each
nutrient is averaged over its own number of fully logged days up to today. Pass dates only for the amount on certain
days, such as "How much … did I eat today?": then the answer covers exactly those days, and a nutrient has a status
only when there are enough of them. To compare two periods, call it once for each.

When the user asks for the overview, show every row. The status is about intake: "below target" shows no deficiency.
Past days count with the supplements the user takes today.

Without parameters: all nutrients, up to today. Only start_date: exactly the days from then to today. Only end_date:
as without dates, but up to that day. Both days belong to the period.

nutrients: a list of names, such as ["Vitamin B12", "Iron"]. Each comes with the 3 foods it mostly comes from. Case and
spaces don't matter.
start_date, end_date: days in the form 2026-01-05.
```

- [ ] **Step 4: Run and see them pass**, with the command of Step 2. Expected: PASS

- [ ] **Step 5: Update the documentation**
  - `CLAUDE.md`: the entries of `micronutrients.py` (named days, `Doubts`, why both are there and not in the tool) and of `get_micronutrients.py` (its parameters instead of "No parameters", the spec's path), and in "Key invariants" one entry each for: a status only with enough counted days; a partly logged day only alone; doubts from 10% of the calories, each entry once, given by the module whatever the share. Each names the test that holds it. Check the existing entries about `get_micronutrients` for sentences that are no longer true.
  - `README.md`, section "What am I low in?": two example questions, and what an answer for certain days leaves out.

- [ ] **Step 6: Run everything**

Run: `make test && make test-cloud`
Expected: PASS, no test skipped that ran before.

- [ ] **Step 7: Commit** — `feat: ask Claude about certain days (BAR-190)` and `docs: describe single nutrients and certain days (BAR-190)`
