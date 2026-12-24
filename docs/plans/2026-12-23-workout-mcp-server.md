# Ask Claude About Watch Workouts: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Claude and other MCP clients answer questions about Watch Workouts from the Health Index, through one connector with a token.

**Architecture:** A second Lambda function, `omni-pilot-server`, runs an MCP server behind API Gateway on the user's own hostname. It checks the token, keeps a copy of `index/health.sqlite` in `/tmp`, calculates when asked, and writes every answer through one shared part. The code is `omni_pilot_cloud/server/`, next to the ingest code.

**Tech Stack:** Python 3.14, `mcp` 2.4+, `mangum`, sqlite3, boto3 (from Lambda), moto, pytest, uv, AWS CDK (Python), ruff.

**Spec:** `docs/specs/2026-12-23-workout-mcp-server-design.md`. "§" below means its sections. Read it with this plan: it has the sample answers.

## Global Constraints

- The repo is public: only made-up workouts, names and figures in code, tests, docs and commits. No real hostname, email address, zone ID or account ID. Test hostname `mcp.example.com`.
- No test talks to AWS or any other service. `moto` fakes S3 and SSM.
- Logs never hold tokens, parameters, answers, figures or readable error texts.
- Answers never hold coordinates, calories, verdicts, or JSON from the index as it is.
- A missing figure is `not recorded` in text and `–` in a table, never zero. A real zero is shown as zero.
- At most 40,000 characters per answer and 50 workouts per list. What is left out is counted.
- `omni_pilot` never imports `omni_pilot_cloud`. `requirements.txt` and the tables of the Health Index don't change.
- Function `omni-pilot-server`: Python 3.14, ARM, 512 MB, 30 seconds, 10 parallel runs. Region `eu-central-1`. Logs kept 30 days.
- No AWS change without the user's go-ahead after they have seen the diff (Task 11).
- Commit messages are one line. Never use bare `git stash` (the stack is shared with other worktrees).

## Review Focus

1. **A client fills unused parameters with `null` or `""`:** they count as not given (Task 8).
2. **A workout recorded in a time zone ahead of Berlin, dated "tomorrow":** still in the default 4 weeks (Task 5).
3. **Odd values inside the stored JSON** (a text where a number belongs, a list without items): a gap in the answer, not a crash (Task 4).
4. **A newer export is archived but not indexed yet:** the curve's header, pauses and figures all come from the same file (Task 6).
5. **More than ten clients:** SSM returns ten fingerprints per page, and the eleventh token works too (Task 7).

## Decisions the Spec Left Open

- Table columns that can be empty for good reasons (max heart rate, power, cadence, elevation, distance, pace) are left out when no row has a value. The figures every workout should have always keep their column. `list_workouts` always has the same columns.
- Apple's effort estimate shows as `6 (est.)` in tables.
- A problem with the index is logged with a fixed word (`missing`, `outdated`, `unreachable`), so the log says why answers fail.
- The package `tzdata` goes into the function, because Lambda's image may have no time zone data.
- `get_workout_series` reads everything it shows from the archived file. The index only says where that file is.

## Files

| File | Responsibility |
| -- | -- |
| `src/omni_pilot_cloud/__init__.py`, `errors.py`, `store.py` | New names, `NotChanged`, reading "only if changed" |
| `src/omni_pilot_cloud/logs.py` | What may be logged about an error, and writing a line. Moved from `handler.py` |
| `src/omni_pilot_cloud/server/formats.py` | Numbers, times, dates and type names as text |
| `src/omni_pilot_cloud/server/answer.py` | Tables, size limit, data age, `ReadableError` |
| `src/omni_pilot_cloud/server/periods.py` | Dates and default periods |
| `src/omni_pilot_cloud/server/index_copy.py` | The current Health Index in `/tmp` |
| `src/omni_pilot_cloud/server/workouts.py` | Queries on the index |
| `src/omni_pilot_cloud/server/curves.py` | Pauses, rows, averages. No I/O |
| `src/omni_pilot_cloud/server/get_workout.py`, `list_workouts.py`, `get_workout_series.py` | One tool each |
| `src/omni_pilot_cloud/server/login.py` | Token check |
| `src/omni_pilot_cloud/server/tools.py` | The MCP server: tools, instructions, errors |
| `src/omni_pilot_cloud/server/app.py` | HTTP: login, log line, start-up |
| `src/omni_pilot_cloud/server/handler.py` | Lambda entry: reads the environment, starts the app |
| `src/omni_pilot_cloud/mcp_tokens.py`, `commands.py`, `Makefile` | `make mcp-token`, `make mcp-token-remove` |
| `infra/build.sh`, `infra/omni_pilot_infra/{deploy_values,server_stack}.py`, `infra/app.py` | Two packages, private values, `OmniPilotServer` |

Tests go to `tests_cloud/test_server_<module>.py`, helpers to `tests_cloud/helpers.py`.

---

### Task 1: Shared base for both functions

**Files:**
- Create: `src/omni_pilot_cloud/logs.py`, `src/omni_pilot_cloud/server/__init__.py` (docstring only)
- Modify: `src/omni_pilot_cloud/{__init__,errors,store,handler}.py`, `pyproject.toml`, `uv.lock`, `tests/test_cloud_boundary.py`
- Test: `tests_cloud/test_store.py`, `tests_cloud/test_handler.py`

**Interfaces — produces:**

```python
# omni_pilot_cloud/__init__.py
SERVER_FUNCTION_NAME = "omni-pilot-server"
TOKEN_PATH = "/omni-pilot/mcp-tokens"   # SSM: one parameter per client below it

# errors.py
class NotChanged(IngestError): ...      # a conditional read: S3 still has the version the caller knows

# store.py
def get(self, key, version_id=None, *, unless_etag: str | None = None) -> StoredObject | None

# logs.py
def describe(error: BaseException) -> dict[str, object]   # today's handler._describe, unchanged
def write_line(**known: object) -> None                   # prints one JSON line without None values
```

- `unless_etag` becomes `IfNoneMatch`. S3's answer arrives as a `ClientError` with the code `304` or `NotModified`; `get` raises `NotChanged` for it, outside of the `except` block.
- `handler.py` uses `logs.py`. Its log lines stay exactly as they are.

- [ ] **Step 1: Add the dependency groups**, then run `uv lock`:

```toml
# Packed into the server function (infra/build.sh).
server = ["mcp>=2.4.0", "mangum>=0.22.0", "tzdata>=2026.1"]
cloud = [{include-group = "ingest"}, {include-group = "server"}, "boto3>=1.45.0", "moto[s3,ssm]>=5.2.7"]
```

- [ ] **Step 2: Write the failing tests.** In `test_store.py`:

```python
def test_reads_only_if_changed(store):
    store.put("k", b"1")
    etag = store.get("k").etag
    with pytest.raises(NotChanged):
        store.get("k", unless_etag=etag)
    store.put("k", b"2")
    assert store.get("k", unless_etag=etag).body == b"2"
    assert store.get("nope", unless_etag=etag) is None
```

In `test_cloud_boundary.py`, add `mcp`, `mangum` and `tzdata` to the names that `requirements.txt` must not have.

- [ ] **Step 3: Run them.** `uv run --group cloud pytest tests_cloud/test_store.py -v`. Expected: FAIL, `NotChanged` can't be imported.
- [ ] **Step 4: Implement**, and move `_describe` and the printing part of `_log` to `logs.py`.
- [ ] **Step 5: Run** `uv run --group cloud pytest tests_cloud && uv run pytest tests/test_cloud_boundary.py && make lint`. Expected: PASS, with no change to the existing log tests.
- [ ] **Step 6: Commit** `feat: share logging and conditional reads between the cloud functions`

---

### Task 2: Writing answers

**Files:**
- Create: `src/omni_pilot_cloud/server/formats.py`, `answer.py`
- Test: `tests_cloud/test_server_formats.py`, `tests_cloud/test_server_answer.py`

**Interfaces — produces:**

```python
# formats.py: every function except type_name returns None for None
NOT_RECORDED = "not recorded"
def whole(value: float | None) -> str | None
def clock(seconds: float | None) -> str | None
def km(meters: float | None) -> str | None
def pace(seconds: float | None, meters: float | None, swim: bool = False) -> str | None
def day(iso_date: str | None) -> str | None
def type_name(raw: str | None) -> str            # at most 60 characters

# answer.py
MAX_CHARACTERS = 40_000
class ReadableError(Exception):
    def __init__(self, text: str, *, data_until: str | None = None, reason: str | None = None)
    # str() is the text, plus the data age as last line when data_until is given. `reason` is a fixed word for the log.

@dataclass(frozen=True)
class Table:
    columns: tuple[str, ...]
    rows: list[tuple[str | None, ...]]           # None is a gap
    title: str = ""
    optional: frozenset[str] = frozenset()       # left out when no row has a value

@dataclass(frozen=True)
class Section:                                   # one workout, or a whole list
    workout_id: str
    parts: list[str | Table]

def write(sections: list[Section], data_until: str) -> str   # data_until: ISO date
```

- A table is its title, the column names and the rows, columns padded and joined by ` | `, no spaces at a line's end. Parts and sections are separated by an empty line.
- Too long: sections go from the end, named as `2 more workouts don't fit in this answer. Ask for each by ID: A, B.` If one section is still too long, rows go from the end of its longest table, with `… 12 more rows. get_workout_series shows any part of this workout.` below it. All notes and the last line count towards the limit. Count characters per row instead of writing the answer again for each row.

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize(("text", "expected"), [
    (clock(240), "4:00"), (clock(59.6), "1:00"), (clock(3599.6), "1:00:00"), (clock(3723), "1:02:03"), (clock(0), "0:00"),
    (whole(149.6), "150"), (km(7000), "7.00 km"), (km(250), "0.25 km"), (day("2026-01-05"), "Mon 5 Jan 2026"),
    (pace(2400, 7000), "5:43 /km"), (pace(359.7, 1000), "6:00 /km"), (pace(600, 500, swim=True), "2:00 /100 m"),
    (pace(600, 0), None), (pace(None, 1000), None), (clock(None), None),
    (type_name("traditionalStrengthTraining"), "Traditional strength training"), (type_name(None), "Unknown type"),
])
def test_formats(text, expected):
    assert text == expected

def test_table():
    table = Table(("Zone", "bpm", "Power"), [("1", "under 120", None), ("2", None, None)], "Zones", frozenset({"Power"}))
    assert write([Section("A", ["Head", table])], "2026-01-05") == (
        "Head\n\nZones\nZone | bpm\n1    | under 120\n2    | –\n\nWorkouts have arrived up to Mon 5 Jan 2026.")

def test_a_readable_error_can_say_how_current_the_data_is():
    assert str(ReadableError("No.")) == "No."
    assert str(ReadableError("No.", data_until="2026-01-05")) == "No.\nWorkouts have arrived up to Mon 5 Jan 2026."

def test_whole_workouts_go_first():
    room = MAX_CHARACTERS - len(write([Section("A", ["a"]), Section("B", [""])], "2026-01-05"))
    fits = write([Section("A", ["a"]), Section("B", ["b" * room])], "2026-01-05")
    assert len(fits) == MAX_CHARACTERS and "more workout" not in fits
    cut = write([Section("A", ["a"]), Section("B", ["b" * (room + 1)]), Section("C", ["c"])], "2026-01-05")
    assert "bb" not in cut and "2 more workouts" in cut and "B, C" in cut

def test_then_the_ends_of_tables():
    table = Table(("Step", "Text"), [(str(n), "x" * 50) for n in range(2000)])
    text = write([Section("A", ["Head", table, "After"])], "2026-01-05")
    shown = text.count("x" * 50)
    assert len(text) <= MAX_CHARACTERS < len(text) + 60
    assert f"… {2000 - shown} more rows. get_workout_series" in text and "After" in text
```

- [ ] **Step 2: Run them.** Expected: FAIL, modules missing.
- [ ] **Step 3: Implement.** Round the total seconds before splitting them, or 5:59.7 becomes `5:60`.
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: write answers with tables, a size limit and the age of the data`

---

### Task 3: The current Health Index

**Files:**
- Create: `src/omni_pilot_cloud/server/index_copy.py`
- Test: `tests_cloud/test_server_index_copy.py`

**Interfaces**
- Consumes: `Store.get(unless_etag=)`, `NotChanged`, `health_index.open_current`, `ReadableError`.
- Produces:

```python
def read_object(store: Store, key: str, *, unless_etag: str | None = None) -> StoredObject | None
    # None when it's missing or S3 answers 403. ReadableError(reason="unreachable") for any other S3 or
    # network error. NotChanged is passed on.

class IndexCopy:
    def __init__(self, store: Store, folder: Path): ...
    def open(self) -> AbstractContextManager[sqlite3.Connection]   # rows are sqlite3.Row, read-only
```

- Every `open` asks S3 with the known ETag. A new index goes to a temporary file, is checked with `open_current` once, and then replaces the copy (`os.replace`). The ETag is remembered only after that.
- Errors, with their `reason`: `missing` "The Health Index doesn't exist yet, or this server may not read it.", `outdated` "The Health Index has to be rebuilt: run `make rebuild-index`.", `unreachable` "S3 can't be reached right now. Try again."

- [ ] **Step 1: Add the helpers** `index_file_of(tmp_path, *documents) -> bytes` (builds an index with `health_index.create`, `add_workout` and `read_workout`), `connect(tmp_path, *documents) -> sqlite3.Connection` (the same, opened with `sqlite3.Row`) and `s3_error(code) -> ClientError` to `helpers.py`. They write to a folder of their own below `tmp_path`, so they never touch the copy under test.
- [ ] **Step 2: Write the failing tests**

```python
def ids(copy):
    with copy.open() as connection:
        return [row["workout_id"] for row in connection.execute("SELECT workout_id FROM watch_workouts")]

def test_sees_a_new_index_at_the_next_call_and_downloads_it_once(store, tmp_path, monkeypatch):
    store.put(INDEX_KEY, index_file_of(tmp_path, simple_document("A")))
    copy = IndexCopy(store, tmp_path)
    assert ids(copy) == ["A"]
    checks = Mock(wraps=health_index.open_current)
    monkeypatch.setattr(health_index, "open_current", checks)
    assert ids(copy) == ["A"] and checks.call_count == 0
    store.put(INDEX_KEY, index_file_of(tmp_path, simple_document("B")))
    assert ids(copy) == ["B"] and checks.call_count == 1

def test_the_copy_is_read_only(store, tmp_path): ...          # INSERT raises sqlite3.OperationalError

@pytest.mark.parametrize(("problem", "reason"), [
    ("absent", "missing"), (s3_error("AccessDenied"), "missing"), (b"broken", "outdated"), ("schema 0", "outdated"),
    (s3_error("SlowDown"), "unreachable"), (EndpointConnectionError(endpoint_url="x"), "unreachable"),
])
def test_problems_are_readable(store, tmp_path, monkeypatch, problem, reason): ...   # error.reason == reason

def test_never_answers_from_an_old_copy(store, tmp_path, monkeypatch): ...
    # a good index is open()ed once, then each problem above still raises; with S3 back, open() works again
```

- [ ] **Step 3: Run them** (FAIL), **implement**, **run again** (PASS).
- [ ] **Step 4: Commit** `feat: keep a current copy of the Health Index in the server`

---

### Task 4: `get_workout`

**Files:**
- Create: `src/omni_pilot_cloud/server/workouts.py`, `periods.py`, `get_workout.py`
- Test: `tests_cloud/test_server_get_workout.py`

**Interfaces**
- Consumes: `formats`, `answer`, a connection from `IndexCopy.open()`.
- Produces:

```python
# periods.py
def parse_day(name: str, text: str) -> date      # ReadableError names the parameter and the form 2026-01-05

# workouts.py
@dataclass(frozen=True)
class Kind:                       # what `type` asks for, or what "same type" means
    label: str                    # "Running", "Strength training"
    raw: tuple[str | None, ...]   # activity types in the index

@dataclass(frozen=True)
class Summary:
    workout_id: str; archive_key: str; date: str; start_time: str; end_time: str | None; start_utc: str
    activity_type: str | None; duration_s: float | None; elapsed_s: float | None; distance_m: float | None
    avg_heart_rate: float | None; zone3_s: float | None; effort: float | None; effort_is_estimate: bool; steps: int
    @property
    def swim(self) -> bool                       # activity_type == "swimming"
    @property
    def title(self) -> str                       # "Running (8 steps)"; the steps only when more than one

def data_until(connection) -> str                # ReadableError when the index has no workout
def find_kind(connection, text: str) -> Kind     # ReadableError lists the types in the index
def kind_of(summary: Summary) -> Kind            # both strength types are one kind
def by_id(connection, workout_id: str) -> Summary | None
def newest(connection, kind: Kind | None) -> Summary | None
def on_day(connection, day: str, kind: Kind | None) -> list[Summary]            # in order of start
def before(connection, summary: Summary, limit: int = 5) -> list[Summary]       # same kind, newest first
def nearest_days(connection, day: str, kind: Kind | None) -> tuple[str | None, str | None]
def number(parent: object, *keys: str) -> float | None   # a number inside stored JSON; None for anything else

# get_workout.py
def get_workout(connection, workout_id: str | None = None, date: str | None = None, type: str | None = None) -> str
```

- Order is always `(start_utc, workout_id)`, so workouts with the same start keep their places.
- `type`: compare without case and without anything that isn't a letter or digit. `strength` = `traditionalStrengthTraining` and `functionalStrengthTraining`.
- `zone3_s`: `None` without heart rate zones, or when all of them add up to nothing. Zone limits: `under 120`, `120 to under 140`, `170 and up`.
- Zone title: `Heart rate zones (limits Apple used)`; for `source = "computed"`: `Heart rate zones (calculated by My Workouts with today's limits)`.
- Splits: the first column is `km` or `100 m`. A last split shorter than `splitLengthMeters` shows `0.42 km` or `40 m` there. Power is `avgRunningPower`, else `avgCyclingPower`.
- Steps: figures from `statistics_json` (the distance under the same keys as in `workout_file`; make its key list public). The number comes from `WOIntervalStepKeyPath` in `metadata_json`, each part plus 1. The explanation in the title appears only with such numbers. A `Type` column is optional and filled when the steps' types differ.
- `Last 5` has an optional column `Steps`. Without any earlier workout the table is replaced by `No earlier workout of this type.`
- Lines for strength (`Sets, reps and load aren't part of these answers yet.`) and for zone coverage under 90%, as in §7.1.
- An end on another day: `23:30 to 00:20 on Tue 6 Jan 2026`.

- [ ] **Step 1: Add `sample_run(**changes) -> dict` to `helpers.py`**: the run from §7.1 as a watch file, with 7,000 m, 2,400 s active, 2,460 s elapsed, zones of 240, 870, 600, 510 and 180 s, two splits (1,000 m and 420 m) and two steps with the key paths `0.0.0` and `2.1.0`. `changes` replace top-level parts of the file (`series=…`, `events=…`); a test changes anything deeper in the dict itself. Add `sample_past(n)`: six simple runs on 3 Jan and before.
- [ ] **Step 2: Write the failing tests**

```python
def test_the_whole_answer(tmp_path):
    connection = connect(tmp_path, sample_run(), *sample_past(6))
    assert get_workout(connection) == EXPECTED     # the full text, written out in the test, as in §7.1

@pytest.mark.parametrize(("question", "shown"), [
    ({}, ["RUN-2"]), ({"type": "Climbing"}, ["CLIMB"]), ({"type": "STRENGTH"}, ["LIFT-2"]),
    ({"type": "traditional strength training"}, ["LIFT-1"]), ({"date": "2026-01-03"}, ["RUN-1", "CLIMB"]),
    ({"date": "2026-01-03", "type": "running"}, ["RUN-1"]), ({"workout_id": "RUN-1"}, ["RUN-1"]),
])
def test_picks_the_workout(tmp_path, question, shown): ...      # the "ID: …" lines, in order

@pytest.mark.parametrize(("question", "texts"), [
    ({"workout_id": "NOPE"}, ["NOPE", "list_workouts"]),
    ({"workout_id": "RUN-1", "type": "running"}, ["workout_id", "alone"]),
    ({"type": "chess"}, ["chess", "Running", "Climbing", "Traditional strength training"]),
    ({"date": "5.1.2026"}, ["date", "2026-01-05"]),
    ({"date": "2026-01-04"}, ["Sun 4 Jan 2026", "Sat 3 Jan 2026", "Mon 5 Jan 2026", "Workouts have arrived up to"]),
])
def test_readable_errors(tmp_path, question, texts): ...

def test_the_last_five_are_the_ones_before_it(tmp_path): ...    # the third-newest run shows no newer run, and exactly 5
def test_both_strength_types_are_one_kind_and_say_that_sets_are_missing(tmp_path): ...
def test_gaps_are_named(tmp_path): ...
    # simple_document(activityType="running") has "not recorded" for heart rate, Zone 3+ Time, duration, effort,
    # zones, distance and splits; no "Weather", no "Elevation", no "0:00"
def test_a_real_zero_stays_zero(tmp_path): ...                  # zones 1 and 2 only: "Zone 3+ Time: 0:00"
def test_zones_that_cover_little(tmp_path): ...                 # 288 of 2,400 s: "cover 12% of this workout"; 2,160 s: no line
def test_calculated_zones_and_estimated_effort_are_named(tmp_path): ...
def test_steps_without_a_position_are_numbered(tmp_path): ...   # "1", "2", no explanation; mixed types show "Type"
def test_swims_have_pace_per_100_m(tmp_path): ...
def test_never_shows_coordinates_calories_or_raw_json(tmp_path): ...
    # sample_run with activeEnergyBurned 98765 in the statistics of the workout and its steps, a route at
    # 12.3456/65.4321, metadata "secret-note": none of them, no "{", no "METs" in the answer
def test_odd_values_are_gaps(tmp_path): ...
    # splits.items = [{"index": 1, "durationSeconds": "x"}, "text"], a step with statistics {"heartRate": 5}
def test_an_empty_index(tmp_path): ...                          # ReadableError: "no workouts in the Health Index yet"
```

- [ ] **Step 3: Run them** (FAIL), **implement**, **run again** (PASS).
- [ ] **Step 4: Commit** `feat: answer questions about one Watch Workout`

---

### Task 5: `list_workouts`

**Files:**
- Create: `src/omni_pilot_cloud/server/list_workouts.py`
- Modify: `periods.py`, `workouts.py`
- Test: `tests_cloud/test_server_list_workouts.py`

**Interfaces**
- Consumes: Tasks 2 and 4.
- Produces:

```python
# periods.py
def today_in_berlin(now: datetime) -> date
def period(start: str | None, end: str | None, today: date, days: int = 28) -> tuple[date, date]

# workouts.py
def in_period(connection, start: str, end: str, kind: Kind | None) -> list[Summary]   # newest first

# list_workouts.py
MAX_WORKOUTS = 50
def list_workouts(connection, today: date, start_date: str | None = None, end_date: str | None = None,
                  type: str | None = None, cursor: str | None = None) -> str
```

- `period`: nothing given → `today - 27` to today; only a start → up to today; only an end → `end - 27` to the end. Dates before the calendar begins stop at `date.min`.
- `list_workouts` passes the later of `today` and the newest workout's date as `today`.
- The cursor is `<start_utc>/<workout_id>` of the last workout shown. The next page has everything that sorts after it. Anything else in it is a readable error.
- Text and columns as in §7.2, always all of them. `1 workout` in the singular. The note is there only when more follow, and has `type=` only when a type was given.

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize(("start", "end", "expected"), [
    (None, None, ("2025-12-09", "2026-01-05")), ("2026-01-01", None, ("2026-01-01", "2026-01-05")),
    (None, "2025-12-28", ("2025-12-01", "2025-12-28")), ("2025-12-28", "2025-12-28", ("2025-12-28", "2025-12-28")),
    (None, "0001-01-05", ("0001-01-01", "0001-01-05")),
])
def test_periods(start, end, expected): ...                     # today = 2026-01-05

@pytest.mark.parametrize(("now", "expected"), [
    ("2026-01-05T22:59:00+00:00", "2026-01-05"), ("2026-01-05T23:00:00+00:00", "2026-01-06"),
    ("2026-07-05T22:00:00+00:00", "2026-07-06"),
])
def test_today_is_the_day_in_berlin(now, expected): ...

@pytest.mark.parametrize("dates", [{"start_date": "2026-01-06", "end_date": "2026-01-05"}, {"start_date": "2027-01-01"},
                                   {"end_date": "yesterday"}, {"cursor": "2"}])
def test_wrong_input_is_a_readable_error(tmp_path, dates): ...

def test_pages_have_every_workout_once(tmp_path): ...
    # 62 workouts, two of them with the same start: "This page: 1 to 50.", "12 more.", start_date, end_date, type and
    # cursor in the note. The second call, with exactly these, has "51 to 62", no note, and together all 62 IDs once.
def test_a_workout_that_arrives_in_between_shifts_nothing(tmp_path): ...   # the second page has the same 12 IDs
def test_fifty_fit_on_one_page(tmp_path): ...                   # 50: no note. 51: "1 more."
def test_a_workout_dated_tomorrow_is_in_the_default_period(tmp_path): ...  # +13:00, date 2026-01-06, today 2026-01-05
def test_the_date_is_the_local_day(tmp_path): ...               # 23:30-05:00 on 2026-01-02, period of that one day
def test_no_workouts_in_the_period(tmp_path): ...               # names the period and the type, ends with the data age
def test_the_longest_page_fits(tmp_path): ...                   # 50 workouts, 200-character IDs and types: <= 40,000
```

- [ ] **Step 2: Run them** (FAIL), **implement**, **run again** (PASS).
- [ ] **Step 3: Commit** `feat: list Watch Workouts of a period`

---

### Task 6: `get_workout_series`

**Files:**
- Create: `src/omni_pilot_cloud/server/curves.py`, `get_workout_series.py`
- Test: `tests_cloud/test_server_curves.py`, `tests_cloud/test_server_get_workout_series.py`

**Interfaces**
- Consumes: `read_object` (Task 3), `workouts.by_id`, `workout_file.read_workout`, `formats`, `answer`.
- Produces:

```python
# curves.py
Span = tuple[float, float]       # seconds since the start, pauses included; the end is not part of it
@dataclass(frozen=True)
class Sample: t: float; duration: float; value: float
def pauses(events: list[dict], elapsed: float) -> list[Span]
def row_length(seconds: float) -> int
def rows(start: float, end: float, length: int) -> list[Span]            # the last one may be shorter
def active_seconds(span: Span, pauses: list[Span]) -> float
def samples(series: dict) -> list[Sample]    # columns by name; without a duration column it's 0; odd rows are skipped
def means(samples: list[Sample], rows: list[Span]) -> list[float | None]
def amounts(samples: list[Sample], rows: list[Span]) -> list[float | None]   # None: no sample touches the row

# get_workout_series.py
Metric = Literal["heart_rate", "pace", "power", "cadence"]
def get_workout_series(connection, store: Store, workout_id: str, metrics: list[Metric] | None = None,
                       start_minute: float | None = None, end_minute: float | None = None) -> str
```

- Row lengths: 10, 15, 20, 30, 60, 120, 180, 300, 600, 900, 1,800 seconds. Above 60 hours it stays at 1,800.
- Pauses: sort by `t`; `pause` with `resume` and `motionPaused` with `motionResumed`, each pair on its own; an open one ends at `elapsed`; joined where they overlap.
- Series: `heartRate`; `runningPower`, else `cyclingPower`; the distance series with the same key as the workout's distance; `stepCount` divided by active minutes, else the mean of `cyclingCadence`. Pace and cadence from steps need a sum above zero in the workout's own `statistics`.
- The part shown ends at the workout's end at the latest. The workout's end: `elapsedSeconds`, else `durationSeconds`, else the last sample.
- A sample longer than a row: `Distance was recorded in stretches of up to 6:20, so the pace is an even spread over them.`
- A missing archived file is a readable error.

- [ ] **Step 1: Write the failing tests** for `curves.py`

```python
@pytest.mark.parametrize(("seconds", "length"), [
    (1200, 10), (1201, 15), (2460, 30), (3600, 30), (3601, 60), (216000, 1800), (900000, 1800), (5, 10)])
def test_row_length(seconds, length):
    assert row_length(seconds) == length

def test_pauses_are_joined_and_an_open_one_runs_to_the_end():
    events = [{"type": kind, "t": t} for kind, t in [
        ("pause", 2400), ("resume", 160), ("pause", 100), ("motionPaused", 150), ("lap", 5), ("motionResumed", 200)]]
    assert pauses(events, 2460) == [(100, 200), (2400, 2460)]
    assert active_seconds((90, 210), [(100, 200)]) == 20

def test_an_amount_across_an_edge_is_divided_by_time():
    parts = [Sample(-5, 10, 40), Sample(25, 10, 100), Sample(70, 0, 7)]
    assert amounts(parts, [(0, 30), (30, 60), (60, 90), (90, 120)]) == [70, 50, 7, None]

def test_means():
    assert means([Sample(-1, 0, 900), Sample(0, 0, 100), Sample(29, 0, 120), Sample(30, 0, 200)],
                 [(0, 30), (30, 60), (60, 90)]) == [110, 200, None]

def test_columns_are_found_by_name_and_odd_rows_skipped():
    series = {"fields": ["value", "t"], "data": [[150, 5], ["NaN", 6], [150], "x", [None, 7], [151, 8]]}
    assert samples(series) == [Sample(5, 0, 150), Sample(8, 0, 151)]
```

- [ ] **Step 2: Write the failing tests** for the tool, on `sample_run` with series and a pause from 1,200 to 1,260 s, archived with `helpers.archive`:

```python
def test_the_whole_answer(store, tmp_path): ...                 # the full text written out, as in §7.3; no row at 20:00
def test_a_part_has_finer_rows(store, tmp_path): ...            # minutes 5 to 15: "per 10 s", rows from "5:00" to "14:50"
def test_pace_uses_active_time(store, tmp_path): ...            # a row with 10 of 30 s paused and 100 m: "3:20 /km"
def test_missing_metrics(store, tmp_path): ...                  # one of two: "Power: not recorded"; all: ReadableError
def test_walking_in_a_strength_workout_is_no_pace(store, tmp_path): ...   # distance series, no total: not recorded
def test_long_samples_are_named(store, tmp_path): ...           # a swim with 380 s stretches: "up to 6:20"
@pytest.mark.parametrize("part", [{"start_minute": -1}, {"start_minute": 10, "end_minute": 10}, {"start_minute": 99},
                                  {"end_minute": float("nan")}])
def test_wrong_parts_are_readable_errors(store, tmp_path, part): ...
def test_an_unknown_id_and_a_missing_file(store, tmp_path): ...
def test_everything_comes_from_the_archived_file(store, tmp_path): ...
    # index: started 07:00, 41 minutes; archive: a newer export, 07:01, 50 minutes. The answer has only the second.
```

- [ ] **Step 3: Run them** (FAIL), **implement**, **run again** (PASS).
- [ ] **Step 4: Commit** `feat: show the curve of a Watch Workout`

---

### Task 7: Login

**Files:**
- Create: `src/omni_pilot_cloud/server/login.py`
- Test: `tests_cloud/test_server_login.py`

**Interfaces — produces:**

```python
class LoginUnavailable(Exception): ...     # the list can't be read, so the token can't be judged
class Tokens:
    def __init__(self, ssm, path: str = TOKEN_PATH, now: Callable[[], float] = time.monotonic): ...
    def client_of(self, token: str) -> str | None      # the client's name, None for an unknown token
def fingerprint(token: str) -> str                      # SHA-256, hex
```

- Read with the paginator of `get_parameters_by_path(Path, WithDecryption=True)`.
- The list is kept 300 s. An unknown token causes a new look when the last attempt is 10 s old or more, successful or not.
- `LoginUnavailable`, with the SSM error as its cause: the list is too old and can't be read, or an unknown token's last look failed.

- [ ] **Step 1: Write the failing tests** with moto's SSM, a clock the test moves, and a counter on the SSM client:

```python
def test_known_and_unknown_tokens(ssm): ...                     # "claude" for its token, None for others and ""
def test_a_new_token_works_at_once(ssm): ...                    # list read at 0 s, parameter added, asked at 10 s
def test_a_removed_token_stops_after_five_minutes(ssm): ...     # 299 s: "claude"; 301 s: None
def test_wrong_tokens_cause_one_look_in_ten_seconds(ssm): ...   # 20 wrong tokens at 20 s: 1 look; at 31 s: 1 more
def test_reads_every_page(ssm): ...                             # 11 clients: the token of each works
def test_while_ssm_is_down(ssm): ...
    # list read at 0 s, SSM fails from then on. At 299 s the known token gives "claude", an unknown one raises
    # LoginUnavailable, twice in a row too. At 301 s the known one raises. SSM is back: "claude".
```

- [ ] **Step 2: Run them** (FAIL), **implement**, **run again** (PASS).
- [ ] **Step 3: Commit** `feat: check the tokens of MCP clients`

---

### Task 8: The MCP server over HTTP

**Files:**
- Create: `src/omni_pilot_cloud/server/tools.py`, `app.py`, `handler.py`
- Test: `tests_cloud/test_server_app.py`, `tests_cloud/test_integration.py`

**Interfaces**
- Consumes: the three tool functions, `IndexCopy`, `Tokens`, `LoginUnavailable`, `logs.describe`, `logs.write_line`.
- Produces:

```python
# tools.py
seen: ContextVar[dict]           # what the log line says about this request; a tool call fills tool, outcome, reason, error, at
def build_server(store: Store, index: IndexCopy, now: Callable[[], datetime]) -> MCPServer
# app.py
def start(store: Store, tokens: Tokens, hostname: str, *, folder: Path = Path("/tmp"),
          now: Callable[[], datetime] = ...) -> Callable[[dict, object], dict]     # the Lambda handler
```

**The server** (checked against the SDK, 2.4):

- `MCPServer("omni-pilot", instructions=…, subscriptions=False)`. Tools with `structured_output=False`, or the text is sent twice, and `ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)`.
- A subclass overrides `async call_tool(name, arguments, context=None, **options)`, so the SDK never sees an error of ours. It
  1. notes the tool's name in `seen`, or `unknown`,
  2. drops arguments that are `None` or `""`, and refuses names the tool doesn't have: `get_workout has no parameter 'day'. It has: workout_id, date, type.` Keep the names from each function's signature at registration.
  3. turns errors into `CallToolResult(content=[TextContent(...)], is_error=True)`. The SDK wraps what a tool raises, with the original as `__cause__`: a `ReadableError` gives its text, pydantic's `ValidationError` gives `<parameter>: <msg>` per error, an unknown tool (no cause) gives `Unknown tool.`, everything else gives `Something went wrong on the server.` with `describe(cause)` in the log.
- Outcomes in the log: `answered`, `error`, `crashed`.
- Instructions and descriptions: §6 (last paragraph) and §7. Each description says what the tool is for, what happens without parameters, and the forms of dates and types.

**HTTP:**

- `streamable_http_app(stateless_http=True, json_response=True, transport_security=TransportSecuritySettings(allowed_hosts=[hostname]))`, wrapped by the login, then by `Mangum(..., lifespan="off")`.
- `start` makes its own event loop, enters `lifespan_context` once and keeps a reference to that object. The handler sets the loop before each call, so two apps in one test process don't mix.
- Login: `Authorization: Bearer <token>`, "Bearer" in any case. 401 with `www-authenticate: Bearer`, 503 for `LoginUnavailable`, both as small JSON.
- One log line per request: `client`, `tool` or `method`, `outcome`, `reason`, `status`, `bytes`, `duration_ms`. `method` comes from the request's JSON, only if it looks like `tools/list` (letters, `/` and `_`, at most 40 characters), else `unknown`. Refused logins: `outcome: "refused"`, `reason: "missing"` or `"unknown"`; 503: `outcome: "unavailable"` with `describe` of the SSM error.
- An error outside of a tool: a 500 with `Something went wrong on the server.`, and `describe` in the log.
- `handler.py` reads `BUCKET` and `MCP_HOSTNAME`, makes the clients and calls `start` at import. Timeouts: S3 2 s to connect, 10 s to read; SSM 2 s and 3 s; two attempts each, so an answer comes before Lambda's 30 seconds are over.

- [ ] **Step 1: Add `gateway_event(body, *, token, version, host="mcp.example.com", method="POST")` and `call(handle, tool, arguments, *, token, version) -> tuple[int, dict]`** to `helpers.py`: events in API Gateway's payload format 2.0. `2026-07-28` also needs `params._meta` with `io.modelcontextprotocol/protocolVersion` and `io.modelcontextprotocol/clientCapabilities` (`{}`), and the headers `mcp-method` and `mcp-name`.
- [ ] **Step 2: Write the failing tests**, each tool call in both protocol versions (`2025-11-25`, `2026-07-28`):

```python
def test_answers_a_tool_call_once(app, version): ...            # 200, isError false, one text, no structuredContent
def test_lists_three_read_only_tools(app, version): ...         # names, readOnlyHint, only workout_id of the series required
def test_unknown_parameters_are_refused_by_name(app, version): ...        # {"day": "2026-01-05"}: isError, "day", "date"
def test_empty_parameters_count_as_not_given(app, version): ...           # {"date": "", "type": None}: the last workout
def test_readable_errors_have_no_prefix(app, version): ...      # the text starts with "No workout on"
def test_wrong_metric_names_the_choices(app, version): ...      # "heart_rate" and "cadence" in the text
def test_a_crash_is_hidden_from_the_client_and_named_in_the_log(app, version, capsys, monkeypatch): ...
    # a query raises ValueError("SECRET 150"): fixed text; log: outcome "crashed", error "ValueError", at has file:line
@pytest.mark.parametrize(("header", "status"), [(None, 401), ("Bearer wrong", 401), ("Basic x", 401), ("bearer GOOD", 200)])
def test_login(app, header, status): ...                        # a 401 never reaches the MCP code or S3
def test_login_unavailable_is_a_503(app, monkeypatch): ...
def test_wrong_host_and_get(app): ...                           # 421, 405
def test_many_requests_to_one_instance(app): ...                # 5 calls after gc.collect(), all 200
def test_log_lines(app, capsys): ...                            # exactly one JSON line per request, with exactly these keys
def test_logs_hold_nothing_private(app, capsys, caplog): ...
    # caplog at DEBUG. An answer, a readable error, wrong input, a crash, a wrong token and a strange method: no token,
    # parameter, workout ID, figure or error text in stdout, stderr or caplog
def test_the_entry_starts_from_the_environment(monkeypatch): ...          # import with both variables set, one request: 401
```

In `test_integration.py`:

```python
def test_from_an_upload_to_the_answer(store, ssm, tmp_path): ...
    # upload sample_run, deliver, ask over HTTP with a token: "Average heart rate: 150 bpm".
    # Upload a newer export with 144, deliver, ask the same instance again: 144.
```

- [ ] **Step 3: Run them** (FAIL), **implement**, **run again** (PASS), then `uv run --group cloud pytest tests_cloud`.
- [ ] **Step 4: Commit** `feat: serve Watch Workouts over MCP`

---

### Task 9: Token commands

**Files:**
- Create: `src/omni_pilot_cloud/mcp_tokens.py`
- Modify: `src/omni_pilot_cloud/commands.py`, `Makefile` (targets, `.PHONY`, help)
- Test: `tests_cloud/test_mcp_tokens.py`, `tests_cloud/test_commands.py`

**Interfaces — produces:**

```python
def create_token(ssm, name: str, copy: Callable[[str], None] = to_clipboard) -> int    # exit code
def remove_token(ssm, name: str) -> int
def to_clipboard(text: str) -> None          # pbcopy, the token on stdin, never as an argument
```

- `python -m omni_pilot_cloud.commands mcp-token NAME`, `… mcp-token-remove NAME`; `rebuild-index` stays as it is. The `make` targets pass `NAME` with `shell_quote` and stop with the usage when it's missing.
- Names: `[a-z0-9][a-z0-9-]{0,49}`. Token: `secrets.token_urlsafe(32)`. `put_parameter(Type="SecureString", Overwrite=False)`.

- [ ] **Step 1: Write the failing tests**

```python
def test_stores_only_the_fingerprint(ssm, capsys): ...
    # the copied token's fingerprint is the parameter's value, its type SecureString, and Tokens(ssm).client_of(token)
    # is "claude"; the token isn't in the output
def test_an_existing_name_is_refused(ssm, capsys): ...          # 1, the old value stays, nothing is copied, "claude-2" named
def test_a_failed_copy_leaves_nothing_behind(ssm, capsys): ...  # 1, no parameter, the output says so
def test_a_failed_undo_is_named(ssm, capsys, monkeypatch): ...  # delete fails too: the output has make mcp-token-remove
@pytest.mark.parametrize("name", ["", "Claude", "a b", "-x", "a/b", "ä"])
def test_names(ssm, name): ...                                  # 1, no parameter
def test_remove(ssm): ...                                       # 0, then 1 for the name that is gone
def test_an_aws_error_is_one_line(ssm, capsys, monkeypatch): ...
```

- [ ] **Step 2: Run them** (FAIL), **implement**, **run again** (PASS). `make -n mcp-token NAME=claude` shows the command.
- [ ] **Step 3: Commit** `feat: create and remove MCP tokens`

---

### Task 10: Build and stack

**Files:**
- Create: `infra/omni_pilot_infra/server_stack.py`, `infra/tests/test_server_stack.py`
- Modify: `infra/build.sh`, `infra/app.py`, `infra/omni_pilot_infra/deploy_values.py`, `infra/deploy.env.example`, `infra/tests/{test_build,test_deploy_values}.py`, `Makefile` (help texts)

**Interfaces — produces:**

```python
# deploy_values.py
@dataclass(frozen=True)
class DeployValues:
    alert_email: str
    mcp_hostname: str            # in lower case
    hosted_zone_id: str
    @property
    def parent_domain(self) -> str    # "example.com" for "mcp.example.com"

# server_stack.py
class OmniPilotServerStack(Stack):    # keyword arguments: bucket_name, code_path, hostname, parent_domain, hosted_zone_id
```

- `infra/build.sh [folder]` (default `infra/build`) makes `<folder>/ingest` and `<folder>/server`, each from its dependency group and a list of our modules in the script. `ingest`: `__init__ errors store logs workout_file archiver health_index indexer handler`. `server`: `__init__ errors store logs workout_file health_index server`.
- Hostname: at least three parts of letters, digits and `-`. Zone ID: `Z` and capital letters or digits. The error for a wrong value names the variable and what is expected, never the value.
- The stack follows the prototype (`git show origin/prototype/remote-mcp:infra/prototype_mcp/app.py`), which was tested in AWS, with the figures from §10. The access log has request ID, time, method, status and latency only: no path, client or IP address.
- Function entry: `omni_pilot_cloud.server.handler.handler`. Environment: `BUCKET`, `MCP_HOSTNAME`.

- [ ] **Step 1: Write the failing tests.** In `test_build.py`, run every existing test for both packages, and add:

```python
@pytest.mark.parametrize(("name", "entry"), [("ingest", "handler"), ("server", "server.handler")])
def test_holds_exactly_the_modules_the_function_imports(builds, name, entry): ...
    # follow the imports of omni_pilot_cloud.* from the entry module with ast, parent packages included:
    # the set of files found == every .py below <package>/omni_pilot_cloud

def test_compiled_packages_are_for_lambda(builds, name): ...
    # bytes 18 and 19 of every .so are b"\xb7\x00" (ARM 64): some packages don't have the platform in the file name
```

The packages that must be there: `openpyxl`, `yaml` for `ingest`; `mcp`, `mangum`, `tzdata` for `server`. Neither has `boto3`, `moto` or `omni_pilot`.

In `test_deploy_values.py`: each of the three values missing is named; `https://mcp.example.com`, `example.com`, `mcp.example.com/mcp`, `mcp..com` and the zone ID `/hostedzone/Z123` are refused without the value in the text; `MCP.Example.com` works.

In `test_server_stack.py`:

```python
def test_function(template): ...        # name, python3.14, arm64, 512, 30, 10, entry, environment
def test_role(template): ...
    # exactly: s3:GetObject on index/* and archive/workouts/*, ssm:GetParametersByPath on parameter/omni-pilot/mcp-tokens
def test_api(template): ...             # one route "ANY /mcp", DisableExecuteApiEndpoint, 2 per second, burst 20
def test_access_log(template): ...      # "$context.requestId" in it; no "ip", "path", "user" in any case
def test_domain(template): ...          # certificate *.example.com, record mcp.example.com
def test_logs_are_kept_30_days(template): ...    # both groups
def test_outputs_have_no_hostname(template): ... # "example.com" not in the outputs
```

- [ ] **Step 2: Run them** (FAIL): `uv run --group infra pytest infra/tests`.
- [ ] **Step 3: Implement**, and add the stack `OmniPilotServer` to `infra/app.py`. `deploy.env.example` gets `OMNI_PILOT_MCP_HOSTNAME=YOUR_HOSTNAME` and `OMNI_PILOT_HOSTED_ZONE_ID=YOUR_HOSTED_ZONE_ID`, each with a comment (`mcp.example.com`, one level below the zone).
- [ ] **Step 4: Run** `make test-cloud && make test && make lint`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: define the server stack and build one package per function`

---

### Task 11: Documentation, deploy and live check

**Files:**
- Modify: `README.md`, `CLAUDE.md`, `docs/specs/2026-12-23-workout-mcp-server-design.md` (only where the work showed something different)

- [ ] **Step 1: README.** A section "Ask Claude about Watch Workouts" after "Watch Workouts in the Cloud": what can be asked, `make mcp-token`, where the connector goes, paste only the token without "Bearer", "Always allow", replacing a token through a second name. The deploy section gets the third stack and the two new values.
- [ ] **Step 2: CLAUDE.md.** The server and its modules under "Cloud backend", the stack and `build.sh` under "Infrastructure", the commands, and as invariants for later tools: §6, §9, "the SDK never sees an error of ours", "the start-up object must stay referenced".
- [ ] **Step 3: Check the whole branch.** `make test && make test-cloud && make lint`, then search the diff for the user's name, email address, domain and IDs. Commit `docs: describe the MCP server`.
- [ ] **Step 4: Ask the user** to fill in the two values in `infra/deploy.env`. Run `make infra-diff` and show what changes. Expected: the new stack, and new code for `ingest` (its package lost `commands.py` and got `logs.py`), nothing else. **Stop until the user agrees.**
- [ ] **Step 5: Deploy** with `make infra-deploy`. The user creates the tokens and connects the clients.
- [ ] **Step 6: Live check**, §12 of the spec, points 2 to 6. The copy of about ten real files needs the user's go-ahead of its own. It is a script in the scratchpad, not in the repo, and uses the key and metadata that `archiver.py` writes, only for IDs the archive doesn't have. No figure from it goes into the repo, a commit or the ticket.
- [ ] **Step 7: Record** in the design doc what the live check showed (duration after a pause, clients), without private values.
