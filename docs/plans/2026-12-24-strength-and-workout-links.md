# Ask Claude About Strength, with Workout Links: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Claude answers questions about strength workouts with sets, load, reps and RIR next to heart rate and effort, and compares each exercise with the last time it was done.

**Architecture:** The `ingest` function also merges Strength Sessions, muscle groups and the program from each export, and works out the Workout Links of every date a file touches. The server reads sessions only through these links: the Watch Workout is the source of truth. `get_workout` and `list_workouts` get the sets, and three tools are new.

**Tech Stack:** Python 3.14, openpyxl, PyYAML, sqlite3, boto3 (from Lambda), `mcp` 2.4+, moto, pytest, uv, AWS CDK (Python), ruff.

**Spec:** `docs/specs/2026-12-24-strength-and-workout-links-design.md`. "§" below means its sections. Read it with this plan: it has the sample answers.

## Global Constraints

- The repo is public: only made-up exercises, programs and figures in code, tests, docs and commits.
- No test talks to AWS or any other service. `moto` fakes S3 and SSM.
- `omni_pilot` doesn't change. `omni_pilot` never imports `omni_pilot_cloud`. `requirements.txt` doesn't change.
- A Strength Session without a linked Watch Workout is no Workout Entry and counts in no figure. The strength tools name the dates they left out.
- Heart rate, zones, duration and effort of a workout are always shown, whatever is missing from MacroFactor.
- Sessions are never compared by name. Warm-ups (`Warm-Up Set`) are in no figure.
- An empty cell is `None`, never zero. In answers it is `–`.
- Logs never hold names of exercises, sessions or programs, figures, or anything from the alias file. Answers never hold MacroFactor's volume, calories burned, coordinates or verdicts.
- At most 40,000 characters per answer and 50 rows per list. What is left out is counted.
- "Matches" is at most 300 seconds. e1RM is `weight × (1 + (reps + RIR) / 30)`, up to 12 reps including RIR.
- Every order of files gives the same rows as a rebuild.
- No AWS change without the user's go-ahead after they have seen the diff (Task 11).
- Commit messages are one line. Never use bare `git stash` (the stack is shared with other worktrees).

## Review Focus

1. **The same exercise twice in one session** (at the start and again at the end): one row with all its sets, not two that hide each other (Task 5).
2. **A set without reps** (a timed exercise): it is shown with a gap and doesn't stop the answer (Task 5).
3. **An exercise or session name with a line break or `|`:** one exercise stays one row (Task 6).
4. **A re-exported workout that is no longer strength training, or on another day:** its old link goes (Task 3).
5. **A start date long before the first session** (`2000-01-01`): a quick answer about the days there are (Task 8).

## Decisions the Spec Left Open

- What an export is (its rank, its row, its findings) moves from `nutrition_index.py` to a new `export_index.py`, which has the one transaction and calls nutrition and strength. Neither knows the other.
- `health_index.add_workout` and `remove_file` link the workout's dates themselves, so no caller can forget it.
- The index stores links and, per workout that stays unlinked although the day has unlinked sessions, the reason. The candidates are the unlinked sessions of that day, so they aren't stored twice.
- A duplicate current name in the alias file also makes it broken. YAML would silently keep only the last one.
- Wording of changes: `+2.5 kg`, `−2 reps` (U+2212), `same load`, `same reps`, `first time`.

## Files

| File | Responsibility |
| -- | -- |
| `src/omni_pilot_cloud/export_file.py` | Also: sessions, muscle groups, program, the days an export covers |
| `src/omni_pilot_cloud/export_index.py` (new) | Adds one export: rank, findings, transaction |
| `src/omni_pilot_cloud/nutrition_index.py` | Only merges nutrition |
| `src/omni_pilot_cloud/strength_index.py` (new) | Merges sessions, muscle groups and program |
| `src/omni_pilot_cloud/workout_links.py` (new) | The link rules, and the links of a date in the index |
| `src/omni_pilot_cloud/aliases.py` (new) | `exercise_aliases.yaml` → rows |
| `src/omni_pilot_cloud/health_index.py` | The new tables. `SCHEMA_VERSION = 3` |
| `src/omni_pilot_cloud/{__init__,indexer,handler}.py` | The alias file next to workouts and exports |
| `src/omni_pilot_cloud/server/strength.py` (new) | Queries on linked sessions, and the calculations of §10 |
| `src/omni_pilot_cloud/server/entries.py` (new) | Workout Entries: workouts with their sessions, or why there are none |
| `src/omni_pilot_cloud/server/{data_age,formats,get_workout,list_workouts,tools}.py` | Sets in the existing answers |
| `src/omni_pilot_cloud/server/{get_strength_progress,get_exercise_history,get_training_summary}.py` (new) | One tool each |
| `infra/build.sh`, `Makefile`, `config/exercise_aliases.example.yaml` (new) | Modules per package, no personal alias file on the iPhone, the template |

Cloud tests go to `tests_cloud/test_<module>.py` and `tests_cloud/test_server_<module>.py`, helpers to `tests_cloud/helpers.py`. Run them with `uv run --group cloud pytest tests_cloud`.

---

### Task 1: Read sessions, muscle groups and program from an export

**Files:**
- Modify: `src/omni_pilot_cloud/export_file.py`, `tests_cloud/helpers.py`
- Test: `tests_cloud/test_export_file.py`

**Interfaces — produces:**

```python
@dataclass(frozen=True)
class Session:
    date: str
    duration_s: float | None
    ordinal: int                           # 1, 2 … among sessions of this export with the same date and duration
    position: int                          # 1, 2 … among all sessions of the date, in the file's order
    program: str | None                    # "Test Program (Lower A)" → "Test Program"
    name: str | None                       # → "Lower A"; without brackets at the end the whole text, and no program
    sets: list[StrengthSet]                # only rows with an exercise

    @property
    def key(self) -> str                   # f"{date} {duration_s:g} {ordinal}", "-" without a duration

# Export gets:
first_date: str                            # the earliest date in any sheet
sessions: list[Session]
last_session_day: str | None
workout_log_complete: bool                 # Workout, Weight (kg), Reps and RIR are there
muscle_groups: dict[str, list[MuscleGroupDay]]    # by date
program: Program | None
```

- Without `Date`, `Workout Duration`, `Exercise` or `Set Type` in the Workout Log, `sessions` is empty and `last_session_day` is `None` (§5.1).
- Sessions without a date, or without any set that has an exercise, are left out before counting `ordinal` and `position`.

- [ ] **Step 1: Extend the builders in `helpers.py`.** `strength_set(day)` becomes:

```python
def strength_set(day: str, exercise: str = "Test Squat", weight: float | None = 50, reps: float | None = 8,
                 rir: float | None = 2, *, workout: str | None = "Test Program (Lower A)", duration: float | None = 3000,
                 kind: str = "Standard Set") -> dict
def muscle_sheets(*days: tuple[str, dict[str, float]]) -> dict[str, list[list]]     # ("2026-01-05", {"Quads": 3}) → both "Muscle Groups" sheets, for export_file(sheets=…)
def lift(workout_id: str, start: str = "2026-01-05T09:00:00+01:00", seconds: float = 3000, **workout) -> dict
    # a Watch Workout: traditionalStrengthTraining, average heart rate 128, zones 600/1500/700/200/0, rated 7, with an end
```

- [ ] **Step 2: Write the failing tests**

```python
def test_reads_sessions_in_the_files_order(): ...
    # two of one day and one of the next: position 1, 2, 1; ordinal 1, 1, 1; sets in order
def test_two_sessions_with_the_same_duration_are_told_apart(): ...      # other names, same day and seconds: ordinal 1 and 2
@pytest.mark.parametrize(("text", "program", "name"), [
    ("Test Program (Lower A)", "Test Program", "Lower A"), ("Test (Old) Program (Upper B)", "Test (Old) Program", "Upper B"),
    ("Test Workout", None, "Test Workout"), ("(Lower A)", None, "(Lower A)"), (None, None, None)])
def test_session_names(text, program, name): ...
@pytest.mark.parametrize("column", ["Date", "Workout Duration", "Exercise", "Set Type"])
def test_a_workout_log_without_a_key_column_gives_no_sessions(column): ...   # renamed; the finding is still there
@pytest.mark.parametrize("column", ["Workout", "Weight (kg)", "Reps", "RIR"])
def test_a_workout_log_without_a_figure_is_incomplete(column): ...
def test_the_days_an_export_covers(): ...    # Quick Export 2–5 Jan, session 3 Jan: first_date 2 Jan, latest_date 5 Jan, last_session_day 3 Jan
def test_muscle_groups_by_date(): ...
def test_a_session_without_a_duration_is_kept(): ...
```

- [ ] **Step 3: Run them** (FAIL): `uv run --group cloud pytest tests_cloud/test_export_file.py -v`. **Implement. Run** all cloud tests. Expected: PASS.
- [ ] **Step 4: Commit** `feat: read strength data of a MacroFactor export for the Health Index`

---

### Task 2: Merge strength data in the index

**Files:**
- Create: `src/omni_pilot_cloud/export_index.py`, `src/omni_pilot_cloud/strength_index.py`
- Modify: `src/omni_pilot_cloud/{health_index,nutrition_index,indexer}.py`, `infra/build.sh` (`ingest` gets both new modules), `tests_cloud/{helpers,conftest}.py`
- Test: `tests_cloud/test_strength_index.py`; imports in `test_nutrition_index.py`, `test_indexer.py`

**Interfaces — produces:**

```sql
-- macrofactor_exports gets:
first_date TEXT NOT NULL, latest_date TEXT NOT NULL, last_session_day TEXT, workout_log_complete INTEGER NOT NULL
CREATE TABLE strength_sessions (
    session_key TEXT PRIMARY KEY, date TEXT NOT NULL, duration_s REAL, position INTEGER NOT NULL, program TEXT, name TEXT,
    source_key TEXT NOT NULL, position_source_key TEXT NOT NULL
);
CREATE TABLE strength_sets (
    session_key TEXT, position INTEGER, exercise TEXT NOT NULL, superset TEXT, set_type TEXT, weight_kg REAL, reps REAL,
    rir REAL, base_weight_kg REAL, duration TEXT, distance_short_m REAL, distance_long_km REAL,
    PRIMARY KEY (session_key, position)
);
CREATE TABLE muscle_group_days (date TEXT PRIMARY KEY, total_sets REAL NOT NULL, source_key TEXT NOT NULL);
CREATE TABLE muscle_group_daily (date TEXT, muscle_group TEXT, sets REAL, volume_kg REAL, PRIMARY KEY (date, muscle_group));
CREATE TABLE active_program (source_key TEXT PRIMARY KEY, program_json TEXT NOT NULL);     -- at most one row
```

```python
# export_index.py, moved from nutrition_index.py
def add_export(connection, export: Export, source_key: str, etag: str, uploaded_at: datetime) -> None     # one transaction
def knows(connection, source_key: str) -> bool
# nutrition_index.py and strength_index.py: called inside that transaction, after the export's row is written
def merge(connection, export: Export, source_key: str, rank: str) -> None
```

**Rules the tests don't fully determine:**

- A session and its sets are replaced as a whole when (`workout_log_complete`, number of sets, rank) is higher. `program` and `name` come with it.
- `position` is replaced on its own when the rank is higher.
- A day of muscle groups is replaced when (sum of its sets with `fsum`, rounded to 6 decimals; rank) is higher.

- [ ] **Step 1: Move** `add_export`, `knows` and `_rank` to `export_index.py` without changing behaviour. Update imports. **Run** all cloud tests: PASS.
- [ ] **Step 2: Write the failing tests** (`tables` as in `test_nutrition_index.py`; move that fixture to `conftest.py`)

```python
def test_the_version_with_the_most_sets_wins(tables): ...        # older has 3 sets, newer 2: the 3 stay, in both orders
def test_with_equal_sets_the_newer_version_wins(tables): ...     # a renamed exercise and a renamed program: one session, the new names
def test_an_incomplete_workout_log_never_replaces_a_complete_one(tables): ...
    # newer, more sets, "RIR" renamed: the complete one stays; a session nobody else has is taken
def test_two_sessions_of_a_day_stay_two(tables): ...             # also with the same duration
def test_the_order_of_a_day_comes_from_the_newest_export(tables): ...
    # older lists A then B with more sets each, newer B then A: sets of the older, order of the newer
def test_muscle_groups_with_the_highest_total_win(tables): ...   # then the rank
def test_the_newest_program_with_content_wins(tables): ...       # the newest export has none
def test_every_order_gives_the_same_strength_rows(tables): ...
    # all 120 orders of five exports: overlapping, a dropped exercise, a renamed column, no made_at, strength-only
```

- [ ] **Step 3: Run them** (FAIL), **implement** with `SCHEMA_VERSION = 3`, **run** `make test-cloud`. Expected: PASS. `test_a_strength_only_export_leaves_nutrition_alone` now also expects changed strength tables.
- [ ] **Step 4: Check with the real exports on the Mac.** A script in the scratchpad adds every file in the main checkout's `data/` in three random orders and compares sessions, sets and muscle groups with an independent merge written with plain dicts. It prints only counts and whether all are equal. Nothing from it is committed.
- [ ] **Step 5: Commit** `feat: merge Strength Sessions, muscle groups and the program in the Health Index`

---

### Task 3: Workout Links

**Files:**
- Create: `src/omni_pilot_cloud/workout_links.py`
- Modify: `src/omni_pilot_cloud/{health_index,strength_index}.py`, `infra/build.sh` (both packages, because `health_index` imports it)
- Test: `tests_cloud/test_workout_links.py`, `tests_cloud/test_indexer.py`

**Interfaces — produces:**

```sql
CREATE TABLE workout_links (workout_id TEXT, session_key TEXT, PRIMARY KEY (workout_id, session_key));
CREATE TABLE unlinked_workouts (workout_id TEXT PRIMARY KEY, reason TEXT NOT NULL);   -- only when the day has an unlinked session
```

```python
STRENGTH_TYPES = ("traditionalStrengthTraining", "functionalStrengthTraining")   # server/workouts.py uses it too
LARGEST_GAP_S = 300

@dataclass(frozen=True)
class WorkoutTimes: workout_id: str; active_s: float | None; start: float; end: float | None      # seconds since 1970
@dataclass(frozen=True)
class SessionTime: key: str; duration_s: float | None
Reason = Literal["too_far", "ambiguous", "no_duration"]
class Matched(NamedTuple): links: set[tuple[str, str]]; reasons: dict[str, Reason]

def match(workouts: list[WorkoutTimes], sessions: list[SessionTime]) -> Matched    # by start; by position. No I/O
def link_day(connection: sqlite3.Connection, date: str) -> None                    # replaces the date's rows; no transaction of its own
```

**The algorithm of `match`:**

1. Connect every workout and session whose durations are at most 300 s apart, and take the connected groups. A group of 1 and 1 is linked. A group of 2 and 2: try first–first and second–second, then the other pairing, and link the first in which both pairs match. Every other group with more than one record is `ambiguous`, and its records are out of step 2.
2. Among records without any match: every (workout, pair of sessions) by the sum of the two durations, and every (pair of workouts, session) by the sum of the active times or by last end minus first start. Link those that share no record with another fitting total. The workouts of the rest are `ambiguous`.
3. Reasons only when a session is left over: `ambiguous` as above, `no_duration` when the workout or every session left has none, else `too_far`.

- `link_day` removes the rows of all workouts and sessions of the date first. `add_workout` calls it for the new date and, when the workout was there before, for the old one. `remove_file` calls it for the removed workout's date and deletes its rows. `strength_index.merge` calls it for every date in `export.sessions`.
- Sessions of a day are ordered by (`position`, `session_key`), workouts by (`start_utc`, `workout_id`).

- [ ] **Step 1: Write the failing tests.** In `match` tests, workouts are `a`, `b` and sessions `x`, `y`.

```python
@pytest.mark.parametrize(("gap", "linked"), [(300, True), (301, False), (-300, True), (-301, False)])
def test_one_to_one(gap, linked): ...                              # 301: reason too_far
def test_two_and_two_of_similar_length_are_paired_in_order(): ...  # 2700, 2750 / 2779, 2808 → a-x, b-y
def test_the_only_pairing_that_fits_is_used(): ...                 # 2700, 3100 / 3150, 2650 → a-y, b-x; and 2700, 2900 / 3050, 2800 → a-y, b-x
def test_one_workout_with_two_similar_sessions_stays_unlinked(): ...       # 2700 / 2779, 2808 → ambiguous
@pytest.mark.parametrize(("gap", "linked"), [(300, True), (301, False)])
def test_one_workout_for_two_sessions(gap, linked): ...            # 4000 / 2500, 1500 + gap
def test_two_workouts_for_one_session_by_sum_and_by_span(): ...
    # 1200 and 1200 with a break of 900: session 2400 → both; session 3300 → both; session 2850 → too_far
def test_a_total_that_fits_twice_stays_unlinked(): ...             # 4000 / 2500, 1500, 1450 → ambiguous
def test_one_to_one_comes_before_totals(): ...                     # 4000, 3000 / 2500, 1500, 3010 → a-x, a-y, b-3rd
def test_without_a_duration_nothing_matches(): ...                 # either side: no_duration
def test_a_workout_without_a_leftover_session_has_no_reason(): ... # 2700, 5000 / 2700 → only a is linked, no reasons
# with an index (connect() in helpers)
def test_both_strength_types_are_linked_and_others_are_not(tmp_path): ...  # a climb of the same length on the day
def test_only_the_same_date_is_linked(tmp_path): ...
# test_indexer.py
def test_links_do_not_depend_on_the_order(store): ...              # export first, workout first, rebuild: equal rows of all tables
def test_a_newer_copy_on_another_day_or_of_another_type_loses_the_link(store): ...   # and links on the new day (Review Focus 4)
def test_a_workout_that_cannot_be_indexed_any_more_loses_its_link(store): ...
```

- [ ] **Step 2: Run them** (FAIL), **implement**, **run** all cloud tests and `uv run --group infra pytest infra/tests/test_build.py`. Expected: PASS.
- [ ] **Step 3: Check with the real files.** Extend the script of Task 2: link the merged sessions with the strength Watch Workouts the user has on the Mac, if they are still where BAR-137 says. It prints how many were linked by which rule and the largest gap. BAR-138 counted 24 one to one and one workout for two sessions among 26.
- [ ] **Step 4: Commit** `feat: link Watch Workouts to Strength Sessions`

---

### Task 4: Renamed exercises

**Files:**
- Create: `src/omni_pilot_cloud/aliases.py`, `config/exercise_aliases.example.yaml`
- Modify: `src/omni_pilot_cloud/{__init__,health_index,indexer,handler}.py`, `infra/build.sh` (`ingest`), `Makefile`
- Test: `tests_cloud/{test_aliases,test_indexer,test_handler}.py`, `infra/tests/test_ingest_stack.py`

**Interfaces — produces:**

```sql
CREATE TABLE exercise_aliases (old_name TEXT PRIMARY KEY, name TEXT NOT NULL);    -- old_name as plain() gives it
```

```python
# __init__.py
ALIASES_KEY = "exercise_aliases.yaml"
TRIGGER_PREFIXES = (*INBOX_PREFIXES, ARCHIVE_PREFIX, EXPORTS_PREFIX, ALIASES_KEY)
# aliases.py
def plain(name: str) -> str                                  # casefold, single spaces, no superset ending
def read_aliases(body: bytes) -> dict[str, str]              # plain(old name) → current name. Raises FieldError
def replace_aliases(connection, aliases: dict[str, str], etag: str | None) -> None      # etag None: also no row in indexed_sources
```

- `FieldError` texts, never with a name: `the alias file is not valid YAML`, `the alias file has to be a list of names, each with its old names`, `the alias file has an old name twice`, `the alias file uses a current name as an old one`, `the alias file has a current name twice`. An empty file has no aliases. Find duplicate current names on the node tree (`yaml.compose` with `SafeLoader`), before `yaml.safe_load`.
- `index_file(store, ALIASES_KEY)`: the same ETag → `unchanged`. A broken file removes all aliases, writes the index and raises, like a workout that can't be indexed. `_build` reads the file after the exports; a broken one goes to `failed`.
- `handler.py`: a key that only starts with `ALIASES_KEY` is `ignored`. The log line has `"key": "exercise_aliases.yaml"`.
- `sync-iphone` excludes `config/exercise_aliases.yaml`. The example file has the entry of §5.4 and says how to upload it.

- [ ] **Step 1: Write the failing tests**

```python
def test_reads_old_names(): ...                              # "Old  Test Row ∈ SS1" is found as "old test row"
@pytest.mark.parametrize("body", [b"", b"# nothing\n"])
def test_an_empty_file_joins_nothing(body): ...
@pytest.mark.parametrize(("body", "error"), [...])           # one per text above; also a list, a number as a name, a name without old names, b"\xff"
def test_a_broken_file(body, error): ...                     # "SECRET" is in each body and never in the error
def test_the_example_file_is_valid(): ...
# test_indexer.py
def test_aliases_are_replaced(store): ...                    # a second file without the first name
def test_a_broken_alias_file_joins_nothing_and_stops_nothing(store): ...
    # raises; aliases empty; the next export is indexed; a rebuild gives equal rows and names the file in `failed`
def test_a_rebuild_reads_the_aliases(store): ...
# test_handler.py
def test_the_alias_file_is_indexed(store, log): ...
def test_a_similar_key_is_ignored(store, log): ...           # exercise_aliases.yaml.bak
# test_ingest_stack.py: six triggers, the last prefix "exercise_aliases.yaml"; the role test stays unchanged
```

- [ ] **Step 2: Run them** (FAIL), **implement**, **run** `make test-cloud`. Expected: PASS.
- [ ] **Step 3: Commit** `feat: join the history of renamed exercises`

---

### Task 5: Sessions, comparisons and data age in the server

**Files:**
- Create: `src/omni_pilot_cloud/server/strength.py`
- Modify: `src/omni_pilot_cloud/server/{data_age,formats,workouts}.py`
- Test: `tests_cloud/{test_server_strength,test_server_formats}.py`; the last line in every server test

**Interfaces — produces:**

```python
# formats.py
def load(kg: float) -> str                                   # 20 → "20", 22.5 → "22.5", 1.255 → "1.26"
def signed(value: float, show: Callable[[float], str]) -> str        # "+2.5", "−2"
# data_age.py
class DataAge: workouts: str | None; nutrition: str | None; strength: str | None    # strength: the latest session in any export
# strength.py
@dataclass(frozen=True)
class Set: load: float | None; reps: float | None; rir: float | None        # load None: without load, also for 0 kg
@dataclass(frozen=True)
class Done: exercise: str; superset: str | None; sets: tuple[Set, ...]       # Working Sets only; the current name
@dataclass(frozen=True)
class Session:
    key: str; date: str; duration_s: float | None; program: str | None; name: str | None
    exercises: tuple[Done, ...]; warm_ups: int
def linked_sessions(connection) -> dict[str, list[Session]]   # by workout ID, in the day's order. The only way to sessions that count
def unlinked_sessions(connection, first: str, last: str) -> list[Session]
def left_out_note(connection, first: str, last: str) -> str | None
def e1rm(exercise: str, one: Set) -> float | None
def best_set(exercise: str, sets: Iterable[Set]) -> Set       # §10; ties: higher RIR, then the earlier one
def set_text(one: Set) -> str                                 # "20 × 10 @2", "15 @2", "20 × 10" without RIR, "20 × –" without reps
def sets_text(sets: Iterable[Set]) -> str                     # joined with ", "
def change_since(now: Done, before: Done) -> str              # "+2.5 kg, −2 reps", "same load, +3 reps, +1 set", "+14 reps, +1 set"
def change_between(exercise: str, first: Set, last: Set) -> str       # "+2.5 kg, −1 rep, e1RM +2.8 kg (+10%)"
def similarity(one: Collection[str], other: Collection[str]) -> float # shared ÷ all different ones; 0 when both are empty
SAME_WORKOUT = 0.5
```

- The last line: what there is, then what there isn't: `Data has arrived up to: workouts …, nutrition …, strength sessions ….`, `… workouts …, no nutrition data yet, no strength sessions yet.` With nothing at all: `No data has arrived yet.`
- One exercise is one `Done` per session, at its first place, with the sets of all its rows and the superset of the first one (Review Focus 1). Two names that an alias joins are one exercise.
- `left_out_note`: `2 sessions in MacroFactor have no linked Watch Workout and don't count here: Thu 1 Jan 2026, Sat 3 Jan 2026.` One: `1 session … has … and doesn't count here: …`. Days as in `day_ranges`.
- A load that one side doesn't have at all (`None` against 10 kg) reads `with 10 kg instead of no load` or `without load instead of 10 kg`. Reps count as 0 only in sums where at least one set has them; otherwise the reps part is left out.

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize(("exercise", "one", "expected"), [
    ("Test Row", Set(20, 10, 2), 28.0), ("Test Row", Set(20, 10, 3), None), ("Test Row", Set(20, 12, 0), 28.0),
    ("Test Row", Set(20, 10, None), None), ("Test Row", Set(None, 10, 2), None), ("Test Row", Set(20, None, 2), None),
    ("Weighted Test Dip", Set(10, 8, 2), None), ("weighted test dip", Set(10, 8, 2), None)])
def test_e1rm(exercise, one, expected): ...
@pytest.mark.parametrize(...)
def test_best_set(...): ...
    # highest e1RM although another is heavier; without e1RM the heaviest, then most reps; same but higher RIR; an e1RM beats a heavier set of 15 reps
@pytest.mark.parametrize(...)
def test_change_since(...): ...
    # 22.5×9, 22.5×8 after 20×10, 20×9 → "+2.5 kg, −2 reps"; same load more reps; 15, 14, 12 after 15, 12 → "+14 reps, +1 set";
    # no change at all → "same load, same reps"; −1 set; from no load to 10 kg; "+1 rep"
def test_change_between(): ...                               # 20×10@2 to 22.5×9@2 → "+2.5 kg, −1 rep, e1RM +2.8 kg (+10%)"; without e1RM no such part
def test_similarity(): ...                                   # 2 of 4 → 0.5; none; equal
def test_only_linked_sessions_count(tmp_path): ...           # one linked, one not: linked_sessions has one, unlinked_sessions the other
def test_warm_ups_are_only_counted(tmp_path): ...
def test_an_exercise_twice_in_a_session_is_one(tmp_path): ...
def test_a_set_without_reps_does_not_stop_anything(tmp_path): ...    # best_set, sets_text and change_since work (Review Focus 2)
def test_aliases_are_applied(tmp_path): ...                  # upper and lower case ignored; "Weighted" counts after the alias
def test_the_last_line(...): ...                             # all eight combinations of the three kinds
```

- [ ] **Step 2: Run them** (FAIL), **implement**, update the last line in the existing tests, **run** all cloud tests. Expected: PASS.
- [ ] **Step 3: Commit** `feat: compare the sets of linked Strength Sessions`

---

### Task 6: `get_workout` with sets

**Files:**
- Create: `src/omni_pilot_cloud/server/entries.py`
- Modify: `src/omni_pilot_cloud/server/get_workout.py`
- Test: `tests_cloud/test_server_entries.py`, `tests_cloud/test_server_get_workout.py`

**Interfaces**
- Consumes: `linked_sessions`, `unlinked_sessions`, `change_since`, `similarity` (Task 5); `Summary` and the queries of `workouts.py`.
- Produces:

```python
Missing = Literal["not_logged", "not_reached", "no_export", "too_far", "ambiguous", "no_duration"]
@dataclass(frozen=True)
class Entry:
    workouts: tuple[Summary, ...]          # one, or two for one session; by start
    sessions: tuple[Session, ...]          # linked ones; empty for every other type
    missing: Missing | None                # why a strength workout has no sessions
    # properties: first (workouts[0]), exercises (a frozenset of names), sets (int), reps (float | None)
def entries(connection, summaries: Iterable[Summary]) -> list[Entry]    # keeps the order; the second workout of an entry joins the first one shown
def last_times(connection, entry: Entry) -> dict[str, tuple[str, Done]]  # by exercise: the date and sets of the last linked session before the entry
def same_workouts_before(connection, entry: Entry, limit: int = 5) -> list[Entry]
```

- `missing` without a row in `unlinked_workouts`: an export with `first_date` ≤ day ≤ `latest_date` and `last_session_day` > day → `not_logged`; an export with the day but none like that → `not_reached`; else `no_export` (§6).
- "Before" means an earlier (`start_utc`, `workout_id`) than the entry's first workout.
- Texts below the figures, each starting with `Sets, reps and load are missing: `:

| Missing | Rest of the text |
| -- | -- |
| `not_logged` | `this workout is not logged in MacroFactor.` |
| `not_reached` | `MacroFactor's strength data doesn't reach past this day yet. Share a new export to add them.` |
| `no_export` | `no MacroFactor export for this day yet. Share a new export to add them.` |
| `too_far` | `not linked, the durations are too far apart. This day has: Lower A, 30:10.` |
| `ambiguous` | `not linked, more than one match is possible. This day has: …` |
| `no_duration` | `not linked, a duration is missing. This day has: …` |

- For the last three, a table per unlinked session follows, without `Last time` and `Change`, titled `Lower A (Test Program), not linked`.
- Parts of a strength section, in order: heading, figures, sets or the text above, zones, the last 5. With two Watch Workouts: heading, figures and zones of each, then the sets, then the last 5. The order for all other types stays.
- Session, program and exercise names go through `one_line` (Review Focus 3). A session without a name is `Unnamed session`.
- `Last 5 before this one with at least half of the same exercises`; none: `No earlier workout with at least half of the same exercises.` Without sets, title and rule stay as today (`same type`), over all strength workouts.
- The line `Sets, reps and load aren't part of these answers yet.` goes.

- [ ] **Step 1: Write the failing tests**

```python
def test_the_whole_answer_of_a_strength_workout(tmp_path): ...
    # the sample of §8.1 as one text, built from two lifts and one export
@pytest.mark.parametrize("missing", ["not_logged", "not_reached", "no_export", "too_far", "ambiguous", "no_duration"])
def test_without_sets_everything_else_is_there(tmp_path, missing): ...
    # the text of the table above, and still "Average heart rate: 128 bpm", "Zone 3+ Time", "Duration", "Effort" and the zones
def test_a_strength_workout_without_any_export_at_all(tmp_path): ...
def test_a_later_export_changes_the_reason(tmp_path): ...            # not_reached, then an export with a session two days later: not_logged
def test_last_time_is_found_in_another_session(tmp_path): ...        # another name, another mix; a new exercise says "first time"
def test_a_renamed_session_and_exercise_are_still_compared(tmp_path): ...
def test_the_last_five_share_half_of_the_exercises(tmp_path): ...    # 2 of 4 is in, 2 of 5 is out; the names of the sessions are the same for all
def test_an_unlinked_session_is_never_the_last_time(tmp_path): ...
def test_one_workout_for_two_sessions(tmp_path): ...                 # both tables, "cover both sessions", one ID
def test_two_workouts_for_one_session(tmp_path): ...                 # either ID, and the date: one section with both figures
def test_the_latest_workout_ignores_a_later_session_without_one(tmp_path): ...
def test_names_with_a_line_break_or_a_pipe_stay_one_cell(tmp_path): ...
def test_never_shows_volume(tmp_path): ...
```

- [ ] **Step 2: Run them** (FAIL), **implement**, **run** all cloud tests. Expected: PASS. `test_both_strength_types_are_one_kind_and_say_that_sets_are_missing` changes its text only.
- [ ] **Step 3: Commit** `feat: show sets next to heart rate, compared with the last time`

---

### Task 7: `list_workouts` with Workout Entries

**Files:**
- Modify: `src/omni_pilot_cloud/server/list_workouts.py`, `src/omni_pilot_cloud/server/entries.py`
- Test: `tests_cloud/test_server_list_workouts.py`

- Rows, counts, pages and the cursor are entries. The cursor stays `<start_utc>/<workout_id>`, of the workout that places the entry: its first one.
- Type: `Strength training: Lower A + Upper A`; without sessions the type as today. New last column but one, optional: `Note` with `not logged in MacroFactor`, `no strength data yet` (`not_reached`), `no export yet`, `not linked` (the other three).
- Two workouts in one entry: durations and Zone 3+ Times added, a gap when one is missing; heart rate weighted by active time; efforts `6 / 7`; the `*` when either has it.

- [ ] **Step 1: Write the failing tests**

```python
def test_strength_entries_show_their_sessions_and_notes(tmp_path): ...    # linked, two sessions, each of the four notes
def test_a_page_without_strength_has_no_note_column(tmp_path): ...
def test_two_workouts_of_one_session_are_one_row(tmp_path): ...           # 20 min at 120 and 40 min at 135 → 1:00:00, 130; counted once
def test_pages_have_every_entry_once(tmp_path): ...                       # 51 entries, the two-workout one at the edge of the page
def test_a_session_without_a_workout_is_not_listed(tmp_path): ...
```

- [ ] **Step 2: Run them** (FAIL), **implement**, **run** all cloud tests. Expected: PASS.
- [ ] **Step 3: Commit** `feat: list strength workouts with their sessions`

---

### Task 8: `get_strength_progress` and `get_exercise_history`

**Files:**
- Create: `src/omni_pilot_cloud/server/{get_strength_progress,get_exercise_history}.py`
- Modify: `src/omni_pilot_cloud/server/{strength,tools}.py`
- Test: `tests_cloud/{test_server_get_strength_progress,test_server_get_exercise_history,test_server_app}.py`

**Interfaces — produces:**

```python
def get_strength_progress(connection, today: date, start_date: str | None = None, end_date: str | None = None) -> str
def get_exercise_history(connection, today: date, exercise: str, start_date: str | None = None, end_date: str | None = None) -> str
# strength.py
def linked_period(days: list[date], start: str | None, end: str | None, today: date, length: int) -> tuple[date, date] | None
    # the first and last of `days` inside the asked period. Without an end: up to the last day; without a start: `length` days up to the end
```

- Progress: `length` is 91, history: 182. Wrong dates give the errors of `periods.period`. No session in the period: `No linked strength sessions from … to ….` plus the nearest days. None at all: `There are no strength workouts with sets in the Health Index yet.` Both also carry the `left_out_note`.
- The comparison needs 56 days, first and last included. Below that the columns are `Exercise, Sessions, Best set, Last done`, and a line says: `The period has … days. Comparing the first with the last 4 weeks needs at least 56.`
- Rows are ordered by last day (newest first), then name. More than 50: `… more exercises, last done before …. get_exercise_history shows any of them.`
- History: names are compared without case, spaces and punctuation, against current and old names. No match is an error: `No exercise is called "…". Closest: Test Row (last done Sun 4 Jan 2026), ….` At most 10: names that share a word or have a `difflib` ratio of at least 0.6, best first; if there are none, the 10 last done. The asked text is cut to 60 characters.
- History, when no set has an e1RM: `No e1RM: ` and `done without load.`, `the load is added to body weight.` or `every set has more than 12 reps including RIR.`; for mixed reasons, or sets without RIR: `no set has all it needs.`

- [ ] **Step 1: Write the failing tests**

```python
# progress
def test_the_whole_answer(tmp_path): ...                             # the sample of §9.1
def test_the_default_period_ends_at_the_last_linked_session(tmp_path): ...      # last session 3 weeks before today
def test_a_long_past_start_begins_at_the_first_session(tmp_path): ...           # 2000-01-01 (Review Focus 5)
@pytest.mark.parametrize(("days", "compares"), [(56, True), (55, False)])
def test_eight_weeks_are_needed(tmp_path, days, compares): ...
def test_not_enough_data(tmp_path): ...                              # only in the first, only in the last, only between the windows
def test_warm_ups_never_count(tmp_path): ...                         # the heaviest set is one
def test_sessions_without_a_workout_are_named_and_do_not_count(tmp_path): ...
def test_fifty_exercises_fit(tmp_path): ...                          # 50 and 51
# history
def test_the_whole_history(tmp_path): ...                            # the sample of §9.2, with a second name
@pytest.mark.parametrize("name", ["test row", "TEST-ROW", "Old Test Row"])
def test_full_names_are_found(tmp_path, name): ...
def test_an_unclear_name_gives_the_closest_ones_and_no_figure(tmp_path): ...    # "row" with one match; no " × " in the error
@pytest.mark.parametrize(...)
def test_why_there_is_no_e1rm(...): ...
def test_fifty_sessions_fit(tmp_path): ...                           # the newest stay, the line has the dates for the rest
```

- [ ] **Step 2: Run them** (FAIL), **implement**, register both tools with docstrings that name every parameter and default, **run** all cloud tests. Expected: PASS.
- [ ] **Step 3: Commit** `feat: show progress per exercise and the history of one`

---

### Task 9: `get_training_summary`

**Files:**
- Create: `src/omni_pilot_cloud/server/get_training_summary.py`
- Modify: `src/omni_pilot_cloud/server/{strength,tools}.py`
- Test: `tests_cloud/{test_server_get_training_summary,test_server_app}.py`

**Interfaces — produces:**

```python
def get_training_summary(connection, today: date, start_date: str | None = None, end_date: str | None = None,
                         group_by: Literal["week", "month"] = "week") -> str
# strength.py
def muscle_sets(connection, first: str, last: str) -> dict[str, dict[str, float]]    # by date and muscle group; only dates that have a linked session
```

- Periods come from `periods.spans` with 4 weeks or 6 months and the first workout as first data. At most 50 rows, then `call_again`.
- Entries count once, in the span of their first workout's date. `By type`: most frequent first, then by name; the label of `kind_of`; the distance in brackets when a workout of the type has one, never for multisport.
- Zone 3+ Time adds what there is. When entries have none or a `*`: `Zone 3+ Time may be higher: 2 workouts have no or only partly recorded heart rate zones.`
- Muscle table: one column per span (`15 Dec`, `Jan 2026`), rows by total, then name; figures with up to two decimals. A span with strength workouts of which none has figures: `–`. Without strength workouts: `0`. The table is left out when no group has a set.
- `No muscle-group figures for the strength workouts on Mon 5 Jan 2026, so their sets are missing above.` covers workouts without sets and days the muscle sheets don't have yet.

- [ ] **Step 1: Write the failing tests**

```python
def test_the_whole_answer(tmp_path): ...                             # the sample of §9.3
def test_a_linked_pair_counts_once(tmp_path): ...                    # one workout with two sessions, and two workouts with one
def test_a_session_without_a_workout_counts_nowhere(tmp_path): ...   # nor do its muscle groups
def test_missing_muscle_groups_are_named(tmp_path): ...              # lag, no export; a week with half of them has a sum and the line
def test_a_week_without_strength_has_zero_sets(tmp_path): ...
def test_so_far_on_a_monday_and_a_sunday(tmp_path): ...
def test_by_month(tmp_path): ...
def test_zone_3_time_that_may_be_too_low(tmp_path): ...
def test_a_period_without_workouts_is_a_readable_error(tmp_path): ...
```

- [ ] **Step 2: Run them** (FAIL), **implement**, register the tool, **run** all cloud tests. Expected: PASS.
- [ ] **Step 3: Commit** `feat: summarise training by week and month`

---

### Task 10: The whole chain, instructions and documentation

**Files:**
- Modify: `src/omni_pilot_cloud/server/tools.py`, `tests_cloud/{test_integration,test_server_app}.py`, `README.md`, `CLAUDE.md`

- [ ] **Step 1: Write the failing tests**

```python
# test_integration.py, over HTTP with a token
def test_a_workout_and_an_export_of_the_day_give_one_entry(...): ...
    # the workout alone: heart rate and "no MacroFactor export for this day yet"; then the export: heart rate and sets, one row in list_workouts
def test_any_order_gives_the_same_strength_answers(...): ...         # two workouts, two exports, the alias file: get_workout, progress, summary; and after a rebuild
def test_a_strength_only_export_updates_strength_and_leaves_nutrition_alone(...): ...
# test_server_app.py
def test_lists_nine_read_only_tools(app, version): ...               # only workout_id of the series and exercise of the history are required
def test_says_how_to_read_the_answers(app): ...                      # also "Working Sets", "e1RM", "Share a new export", "by their exercises"
# test_log_lines and test_logs_hold_nothing_private also call the three new tools, with "SECRET" as the exercise asked for
```

- [ ] **Step 2: Extend `INSTRUCTIONS`.** The first sentence also names strength training (sets, load, reps, RIR). The last line names the three kinds of data. New lines:

```
Sets are written as kg × reps @ RIR, and without kg when an exercise has no load. Working Sets are all sets except warm-ups. \
e1RM is the estimated one-rep max.
The Watch Workout is the source of truth: sets come from MacroFactor and are linked to it. When an answer says that the sets of a \
strength workout are missing because an export is missing or doesn't reach the day, tell the user in one sentence, and still answer \
with everything the watch recorded.
Names of sessions and programs change. Compare workouts by their exercises, and when the user wants them grouped (such as lower \
or upper body), group them by their exercises too.
When you say how an exercise changed, give load and reps.
```

- [ ] **Step 3: Implement what is missing, run** `make test && make test-cloud && make lint`. Expected: PASS.
- [ ] **Step 4: README.** What happens to strength data, new example questions, nine tools, the new last line, why sets can be missing, and the alias file: copy the example to `config/exercise_aliases.yaml`, fill it in, upload it with `aws s3 cp config/exercise_aliases.yaml s3://omni-pilot-data/exercise_aliases.yaml`. The sentence that sets aren't part of the answers goes.
- [ ] **Step 5: CLAUDE.md.** The new modules, tables, trigger and tools, the data flow, and as invariants: the Watch Workout is the source of truth and `linked_sessions` the only way to sessions that count; which version of a session wins; links are worked out per date by both kinds of files; "not logged" needs a later session in an export, because strength data lags; sessions are compared by exercises, never by name; the alias file's errors never hold a name.
- [ ] **Step 6: Commit** `docs: describe strength and Workout Links in the cloud backend`

---

### Task 11: Deploy and live check

**Files:**
- Modify: `docs/specs/2026-12-24-strength-and-workout-links-design.md` (only results, without private values)

- [ ] **Step 1: Check the whole branch.** `make test && make test-cloud && make lint`, then search the diff against `main` for the user's name, email address, domain, IDs, and every exercise and program name of the real exports.
- [ ] **Step 2: Run `make infra-diff`** and show it to the user. Expected: one more trigger and new code for `ingest`, new code for `server`, no change to roles or to `OmniPilotData`. **Stop until the user agrees.**
- [ ] **Step 3: Deploy** with `make infra-deploy`, then `make rebuild-index` right away. Write run time and maximum memory into BAR-149. Over 70% of 512 MB or over 3 minutes: propose more memory to the user.
- [ ] **Step 4: Ask the user for the go-ahead** to copy their strength Watch Workouts of the last months into `archive/workouts/`, with the Archiver's metadata, as was done for BAR-147. They stay there forever. Check that each is linked or has a reason, and compare the links with those of Task 3's script.
- [ ] **Step 5: Show the user the possible renames** (names that differ for the same set of the same session in two exports). They decide which are real and upload the alias file. Check that it was indexed.
- [ ] **Step 6: Ask in Claude:** the last strength workout, one exercise, the progress, the last 4 weeks, and a strength workout without an export. The last one has to give heart rate and mention the missing export. The user compares the figures with MacroFactor and the Fitness app.
- [ ] **Step 7: Read both functions' logs** for anything that shouldn't be there.
- [ ] **Step 8: Record** in the design doc what the check showed and commit `docs: record the live check`.
