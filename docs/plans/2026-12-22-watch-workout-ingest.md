# Watch Workouts Archived and Indexed in the Cloud: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Watch Workout file that lands in `omni-pilot-data` is archived unchanged and appears in the Health Index by itself; one command rebuilds the index.

**Architecture:** One Lambda function, `omni-pilot-ingest`, picks its job from the event: archive an upload, index an archived file, or rebuild. The code is a new package, `omni_pilot_cloud`, next to the app. A rebuild adds every archived file to an empty SQLite file with the same code as a single upload.

**Tech Stack:** Python 3.14, sqlite3, boto3 (from Lambda), moto, pytest, uv, AWS CDK (Python), ruff.

**Spec:** `docs/specs/2026-12-22-watch-workout-ingest-design.md`

## Global Constraints

- `omni_pilot_cloud` may import `omni_pilot`, never the reverse. `requirements.txt` and the app's `dependencies` don't change.
- The repo is public: only made-up workouts, dates and figures in code, tests, docs and commits. No real email address, domain or account ID. Test addresses end in `@example.com`.
- No test talks to AWS.
- Logs and error messages never contain a value from a file or the phone's file name.
- Bucket `omni-pilot-data`, region `eu-central-1`, function `omni-pilot-ingest`, Python 3.14, ARM, 1 parallel run, 15 minutes, 512 MB, logs kept 30 days.
- The `ingest` role can't delete anything.
- A missing value is `NULL`, never zero.
- No AWS change without the user's go-ahead after they have seen the diff (Task 10).
- Commit messages are one line. Never use bare `git stash` (the stack is shared with other worktrees).

## Review Focus

1. **S3 fails halfway through a rebuild:** the old index stays; no index with holes is written (Task 4).
2. **File names with spaces, `+` or umlauts:** S3 sends them URL-encoded; the file is still found (Task 5).
3. **A late-evening workout in another time zone:** its date is the local day it started on, not the UTC day (Task 2).
4. **Explicit `null` for an object, a list or a number:** treated like a missing one (Task 2).
5. **The rebuild takes minutes, or the connection drops:** the command never starts a second rebuild by itself (Task 6).

## Files

| File | Responsibility |
| -- | -- |
| `src/omni_pilot_cloud/__init__.py` | Names shared with the stacks: region, function, prefixes |
| `src/omni_pilot_cloud/errors.py` | Errors whose text is safe to log |
| `src/omni_pilot_cloud/store.py` | S3 calls for one bucket |
| `src/omni_pilot_cloud/workout_file.py` | Reads a watch file; no I/O |
| `src/omni_pilot_cloud/archiver.py` | Upload Inbox → Raw Archive |
| `src/omni_pilot_cloud/health_index.py` | The SQLite schema and writing rows |
| `src/omni_pilot_cloud/indexer.py` | Raw Archive → Health Index, rebuild |
| `src/omni_pilot_cloud/handler.py` | Lambda entry: picks the job, logs |
| `src/omni_pilot_cloud/commands.py` | `rebuild-index` on the Mac |
| `tests_cloud/` | Tests of the package, with `helpers.py` and `conftest.py` |
| `tests/test_cloud_boundary.py` | The app never imports the cloud package |
| `infra/omni_pilot_infra/data_stack.py` | Lifecycle rules, tighter app policy |
| `infra/omni_pilot_infra/ingest_stack.py` | Function, triggers, role, logs, budget |
| `infra/omni_pilot_infra/deploy_values.py`, `infra/deploy.env.example` | Private values |
| `infra/build.sh` | Builds the package |

---

### Task 1: The cloud package's base and S3 access

**Files:**
- Create: `src/omni_pilot_cloud/__init__.py`, `errors.py`, `store.py`; `tests_cloud/__init__.py`, `conftest.py`, `test_store.py`; `tests/test_cloud_boundary.py`
- Modify: `pyproject.toml`, `uv.lock`, `Makefile`

**Interfaces — produces:**

```python
# omni_pilot_cloud/__init__.py (no imports, so the stacks can use it without boto3)
REGION = "eu-central-1"
FUNCTION_NAME = "omni-pilot-ingest"
INBOX_PREFIXES = ("workouts/", "manual/")
ARCHIVE_PREFIX = "archive/workouts/"
UNREADABLE_PREFIX = "archive/unreadable/"
INDEX_KEY = "index/health.sqlite"
TRIGGER_PREFIXES = (*INBOX_PREFIXES, ARCHIVE_PREFIX)

# errors.py
class IngestError(Exception): ...          # its text never holds a value from a file
class WriteConflict(IngestError): ...      # a conditional write was refused
class UnreadableFile(IngestError): ...     # no usable workout.id or exportedAt
class FieldError(IngestError): ...         # a field can't be read; names the field only

# store.py
@dataclass(frozen=True)
class StoredObject:
    body: bytes
    etag: str
    metadata: dict[str, str]

class Store:
    def __init__(self, client, bucket: str): ...
    def get(self, key: str, version_id: str | None = None) -> StoredObject | None
    def head(self, key: str) -> StoredObject | None          # body is b""
    def put(self, key: str, body: bytes, *, if_match: str | None = None,
            if_absent: bool = False, metadata: dict[str, str] | None = None) -> None
    def list_keys(self, prefix: str) -> list[str]            # follows pages, sorted
```

- `get` and `head` return `None` for the error codes `404`, `NoSuchKey` and `NoSuchVersion`. Every other `ClientError` is passed on, a 403 too.
- `put` raises `WriteConflict` for `PreconditionFailed` (412) and `ConditionalRequestConflict` (409).
- `tests_cloud/conftest.py` gives the fixture `store`: a `Store` on moto's fake, versioned bucket `omni-pilot-data`. An autouse fixture sets made-up AWS credentials, so nothing can reach the real account.

- [ ] **Step 1: Add the dependency groups** to `pyproject.toml`, then run `uv lock`:

```toml
ingest = ["openpyxl>=3.1.0", "pyyaml>=6.0"]
cloud = [{include-group = "ingest"}, "boto3>=1.45.0", "moto[s3]>=5.2.7"]
```

- [ ] **Step 2: Write the failing tests** in `tests_cloud/test_store.py`:

```python
def test_missing_objects_and_versions_are_none(store):
    assert store.get("nope") is None
    assert store.head("nope") is None

def test_reads_an_overwritten_version(store):
    old = store._client.put_object(Bucket="omni-pilot-data", Key="k", Body=b"old")["VersionId"]
    store.put("k", b"new")
    assert store.get("k", old).body == b"old"
    assert store.get("k").body == b"new"

def test_conditional_writes(store):
    store.put("k", b"1", if_absent=True, metadata={"exported-at": "x"})
    first = store.head("k")
    assert first.metadata == {"exported-at": "x"}
    with pytest.raises(WriteConflict):
        store.put("k", b"2", if_absent=True)
    store.put("k", b"2", if_match=first.etag)
    with pytest.raises(WriteConflict):
        store.put("k", b"3", if_match=first.etag)
    assert store.get("k").body == b"2"

def test_other_errors_are_not_hidden(store):
    with pytest.raises(ClientError):
        Store(store._client, "another-made-up-bucket").get("k")   # NoSuchBucket

def test_lists_more_than_one_page(store):
    for n in range(1001):
        store.put(f"a/{n:04}", b"")
    store.put("b/1", b"")
    assert len(store.list_keys("a/")) == 1001
```

`head` can't tell a missing bucket from a missing key, so `test_other_errors_are_not_hidden` uses `get` only.

- [ ] **Step 3: Write the boundary tests** in `tests/test_cloud_boundary.py` (they run with `make test`, without cloud packages):
  - `test_the_app_never_imports_the_cloud_package`: walk the `ast` of every `.py` file in `src/omni_pilot`, `scripts` and `.agents/skills`; no `Import` or `ImportFrom` names `omni_pilot_cloud`. Assert that at least 10 files were checked.
  - `test_the_iphone_copy_leaves_the_cloud_code_out`: the `Makefile` contains `--exclude='src/omni_pilot_cloud/'` and `--exclude='tests_cloud/'`.
  - `test_requirements_have_no_cloud_packages`: `requirements.txt` names none of `boto3`, `botocore`, `moto`, `aws-cdk-lib`.

- [ ] **Step 4: Run them.** `uv run --group cloud pytest tests_cloud tests/test_cloud_boundary.py`. Expected: FAIL (no module `omni_pilot_cloud`, no excludes).
- [ ] **Step 5: Implement** the three modules, the two excludes, and in the `Makefile` (with a help line):

```make
test-cloud:
	uv run --group cloud pytest tests_cloud
	uv run --group infra pytest infra/tests
```

- [ ] **Step 6: Run** `make test`, `make test-cloud`, `make lint`. Expected: all pass, and `make test` runs nothing from `tests_cloud`.
- [ ] **Step 7: Check the iPhone copy** in a temp folder: `make sync-iphone ICLOUD_DEST="$(mktemp -d)"`. Expected: no `omni_pilot_cloud` or `tests_cloud` in the output, and `git status` shows `requirements.txt` unchanged.
- [ ] **Step 8: Commit** `feat: add the cloud package with S3 access and its test setup`

---

### Task 2: Read a Watch Workout file

**Files:**
- Create: `src/omni_pilot_cloud/workout_file.py`, `tests_cloud/helpers.py`, `tests_cloud/test_workout_file.py`

**Interfaces:**
- Consumes: `UnreadableFile`, `FieldError` (Task 1)
- Produces:

```python
@dataclass(frozen=True)
class Identity:
    workout_id: str
    exported_at: datetime          # in UTC

@dataclass(frozen=True)
class Workout:
    workout_id: str
    exported_at: str               # UTC, "2026-01-05T08:30:00Z"
    row: dict[str, object]         # columns of watch_workouts, without archive_key
    zones: list[dict[str, object]] # columns of watch_workout_zones, without workout_id
    steps: list[dict[str, object]] # columns of watch_workout_steps, without workout_id

def read_identity(body: bytes) -> Identity      # raises UnreadableFile
def read_workout(body: bytes) -> Workout        # raises UnreadableFile or FieldError

# tests_cloud/helpers.py
def watch_document() -> dict                    # complete, below
def watch_file(document: dict | None = None) -> bytes
def simple_document(workout_id="TEST-1", exported_at="2026-01-05T09:30:00+01:00",
                    start="2026-01-05T07:00:00+01:00", **workout) -> dict   # required fields plus `workout` overrides
```

**The file format.** `watch_document()` holds every field the app can write. Most are optional and left out when missing:

```python
def _statistics(n: float) -> dict:
    return {
        "heartRate": {"unit": "count/min", "average": n + 0.1, "min": n + 0.2, "max": n + 0.3},
        "distanceWalkingRunning": {"unit": "m", "sum": n + 0.4},
        "runningPower": {"unit": "W", "average": n + 0.5, "mostRecent": n + 0.6},
    }

def _zones(n: float) -> list[dict]:
    return [{"metric": "heartRate", "unit": "count/min", "source": "apple", "configurationSource": "system", "zones": [
        {"index": 0, "max": n + 0.1, "seconds": n + 0.2},
        {"index": 1, "min": n + 0.1, "max": n + 0.3, "seconds": n + 0.4},
        {"index": 2, "min": n + 0.3, "seconds": n + 0.5}]}]

def _events(n: float) -> list[dict]:
    return [{"type": f"event-{n}", "t": n + 0.1, "durationSeconds": n + 0.2, "metadata": {"key": f"event-note-{n}"}}]

def watch_document() -> dict:
    return {
        "schemaVersion": 1,
        "exportedAt": "2026-01-05T09:30:00+01:00",
        "exporter": {"app": "Test Exporter", "version": "9.8"},
        "conventions": {"t": "left out: convention"},
        "workout": {
            "id": "TEST-1", "activityType": "running", "activityTypeRaw": 37,
            "start": "2026-01-05T07:00:00+01:00", "end": "2026-01-05T07:41:00+01:00", "timeZone": "Europe/Berlin",
            "durationSeconds": 2400.5, "elapsedSeconds": 2460.25, "indoor": False,
            "swimmingLocationType": "pool", "lapLengthMeters": 25.5,
            "source": {"name": "Test Watch", "bundleId": "test.bundle", "version": "5.4", "productType": "Test1,1",
                       "osVersion": "3.2.1"},
            "device": {"name": "Device N", "manufacturer": "Device M", "model": "Device O",
                       "hardwareVersion": "Device H", "softwareVersion": "Device S"},
            "statistics": _statistics(1000),
            "weather": {"temperatureCelsius": 4.25, "humidityPercent": 8300, "condition": "cloudy"},
            "elevation": {"ascendedMeters": 31.5, "descendedMeters": 29.5},
            "averageMETs": 7.75, "averageSpeedMetersPerSecond": 2.625, "maximumSpeedMetersPerSecond": 3.875,
            "effort": {"rated": 6, "estimated": 5.5},
            "metadata": {"HKWeatherHumidity": {"unit": "%", "value": 8300}, "HKTimeZone": "Europe/Berlin",
                         "custom": ["deep", {"flag": True}]},
        },
        "athlete": {"ageAtWorkout": 91, "biologicalSex": "notSet", "bodyMassKg": 123.5, "heightCm": 211,
                    "restingHeartRate": 99, "vo2Max": 11.5, "cyclingFTPWatts": 77.5},
        "zones": _zones(2000),
        "activities": [
            {"activityType": "running", "activityTypeRaw": 37, "locationType": "outdoor", "startT": 0, "endT": 600.5,
             "durationSeconds": 590.5, "statistics": _statistics(3000), "metadata": {"WOIntervalStepKeyPath": "0.0.0"},
             "events": _events(3100), "zones": _zones(3200)},
            {"activityType": "walking", "activityTypeRaw": 52, "locationType": "indoor", "swimmingLocationType": "openWater",
             "lapLengthMeters": 33.5, "startT": 601.5, "endT": 1200.5, "durationSeconds": 580.5,
             "statistics": _statistics(4000), "metadata": {}, "events": [], "zones": []},
        ],
        "events": _events(5000),
        "splits": {"unit": "km", "splitLengthMeters": 1000, "paceUnit": "s/km", "items": [
            {"index": 1, "distanceMeters": 1000.5, "durationSeconds": 361.5, "pace": 361.25, "avgHeartRate": 141.5,
             "maxHeartRate": 152.5, "avgRunningPower": 201.5, "avgCyclingPower": 202.5, "avgCadence": 163.5,
             "elevationGainMeters": 6.5, "elevationLossMeters": 7.5}]},
        "series": {"heartRate": {"unit": "left out: series", "sources": [], "fields": ["left out: field"], "data": [[0, 1]]}},
        "routes": [{"fields": ["left out: route"], "units": {}, "data": [[0, 1.5, 2.5]]}],
        "postWorkout": {"heartRate": {"unit": "count/min", "sources": ["Test Watch"], "fields": ["t", "value"],
                                      "data": [[2470.5, 118.5]]}, "heartRateRecoveryOneMinute": 27.5},
        "dataNotes": ["Made-up note"],
    }
```

**Columns of `row`** (path in the file → column):

| Path | Column |
| -- | -- |
| `workout.id`, `exportedAt` | `workout_id`, `exported_at` (UTC, ending in `Z`) |
| `workout.start` | `date` (local day), `start_time` (text as in the file), `start_utc` |
| `workout.end` | `end_time`, `end_utc` |
| `workout.timeZone`, `schemaVersion` | `time_zone`, `file_schema_version` |
| `exporter.app`, `.version` | `exporter_app`, `exporter_version` |
| `workout.activityType`, `activityTypeRaw` | `activity_type`, `activity_type_raw` |
| `workout.durationSeconds`, `elapsedSeconds` | `duration_s`, `elapsed_s` |
| `workout.indoor`, `swimmingLocationType`, `lapLengthMeters` | `indoor`, `swimming_location_type`, `lap_length_m` |
| first `workout.statistics.<distance key>.sum` above 0 | `distance_m` |
| `workout.statistics.heartRate.average`, `.min`, `.max` | `avg_heart_rate`, `min_heart_rate`, `max_heart_rate` |
| `workout.effort.rated`, `.estimated` | `effort_rated`, `effort_estimated` |
| `workout.weather.temperatureCelsius`, `humidityPercent`, `condition` | `weather_temperature_c`, `weather_humidity_pct`, `weather_condition` |
| `workout.elevation.ascendedMeters`, `descendedMeters` | `elevation_ascended_m`, `elevation_descended_m` |
| `workout.averageMETs`, `averageSpeedMetersPerSecond`, `maximumSpeedMetersPerSecond` | `average_mets`, `average_speed_mps`, `maximum_speed_mps` |
| `athlete.ageAtWorkout`, `biologicalSex`, `bodyMassKg`, `heightCm`, `restingHeartRate`, `vo2Max`, `cyclingFTPWatts` | `athlete_age`, `athlete_sex`, `athlete_body_mass_kg`, `athlete_height_cm`, `athlete_resting_heart_rate`, `athlete_vo2max`, `athlete_cycling_ftp_w` |
| `postWorkout.heartRateRecoveryOneMinute` | `heart_rate_recovery_1min` |
| `workout.statistics`, `splits`, `events`, `workout.metadata`, `workout.source`, `workout.device`, `postWorkout.heartRate`, `dataNotes` | `statistics_json`, `splits_json`, `events_json`, `metadata_json`, `source_json`, `device_json`, `post_workout_heart_rate_json`, `data_notes_json` |

- Distance keys in this order: `distanceWalkingRunning`, `distanceCycling`, `distanceSwimming`, `distanceWheelchair`, `distanceDownhillSnowSports`, `distanceRowing`, `distancePaddleSports`, `distanceCrossCountrySkiing`, `distanceSkatingSports`.
- **Zones** (`zones[].zones[]`): `metric`, `zone` (index + 1), `min_value`, `max_value`, `seconds`, `unit`, `source`, `configuration_source`.
- **Steps** (`activities[]`): `step` (position from 1), `activity_type`, `activity_type_raw`, `location_type`, `swimming_location_type`, `lap_length_m`, `start_s`, `end_s`, `duration_s`, `statistics_json`, `zones_json`, `events_json`, `metadata_json`. In `zones_json`, `index` is replaced by `zone` (index + 1).
- JSON is written with sorted keys, no spaces and `ensure_ascii=False`. A missing part is `NULL`, an empty list `[]`.
- `NaN`, `Infinity` and `-Infinity`, as text or as bare JSON tokens, become `None` everywhere.

- [ ] **Step 1: Write the failing tests** in `tests_cloud/test_workout_file.py`. The most important ones:

```python
def leaves(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from leaves(item)
    elif isinstance(value, list):
        for item in value:
            yield from leaves(item)
    else:
        yield value

def indexed_values(workout):
    for row in (workout.row, *workout.zones, *workout.steps):
        for column, value in row.items():
            if column.endswith("_json") and value is not None:
                yield from leaves(json.loads(value))
            else:
                yield value

def test_every_value_except_series_routes_and_conventions_is_kept():
    document = watch_document()
    found = list(indexed_values(read_workout(watch_file(document))))
    for left_out in ("series", "routes", "conventions"):
        assert not [v for v in leaves(document.pop(left_out)) if isinstance(v, str) and v in found]
    document.pop("exportedAt")                               # checked as UTC below
    document["workout"]["weather"].pop("humidityPercent")    # corrected, checked below
    document["workout"]["metadata"].pop("HKWeatherHumidity")
    assert [v for v in leaves(document) if v not in found] == []

def test_corrected_and_derived_values():
    workout = read_workout(watch_file())
    row = workout.row
    assert (row["date"], row["start_utc"], row["end_utc"]) == ("2026-01-05", "2026-01-05T06:00:00Z", "2026-01-05T06:41:00Z")
    assert row["exported_at"] == workout.exported_at == "2026-01-05T08:30:00Z"
    assert row["weather_humidity_pct"] == 83
    assert json.loads(row["metadata_json"])["HKWeatherHumidity"] == {"unit": "%", "value": 83}
    assert (row["distance_m"], row["avg_heart_rate"], row["max_heart_rate"]) == (1000.4, 1000.1, 1000.3)
    assert [z["zone"] for z in workout.zones] == [1, 2, 3]
    assert workout.zones[0]["min_value"] is None and workout.zones[2]["max_value"] is None
    assert [s["step"] for s in workout.steps] == [1, 2]
    assert [z["zone"] for z in json.loads(workout.steps[0]["zones_json"])[0]["zones"]] == [1, 2, 3]

def test_a_late_workout_in_another_time_zone_keeps_its_local_day():
    row = read_workout(watch_file(simple_document(start="2026-01-05T23:30:00-05:00"))).row
    assert (row["date"], row["start_utc"]) == ("2026-01-05", "2026-01-06T04:30:00Z")
```

  Further tests, one behaviour each:
  - `simple_document()` (only the required fields): every other column is `None`, `zones` and `steps` are `[]`.
  - Explicit `null` for `workout.weather`, `athlete`, `zones`, `activities`, `workout.statistics` and `workout.durationSeconds` gives the same result as leaving them out.
  - `"NaN"`, `"Infinity"`, `"-Infinity"` and a bare `NaN` in `workout.durationSeconds` and in a split's `pace` give `None` and `null`.
  - Humidity of exactly 100 and of 55 stay as they are.
  - Distance: `distanceWalkingRunning.sum` of 0 with `distanceCycling.sum` of 12000.5 gives 12000.5; no distance gives `None`.
  - `FieldError` with the path and without the value, for `"SECRET"` in `workout.durationSeconds` (`workout.durationSeconds`), `zones[0].zones[1].seconds` and `activities[0].startT`, for a list in `athlete`, `true` in a number field, and a missing or offset-less `workout.start`.
  - `read_identity`: `exported_at` in UTC. `UnreadableFile` for `b""`, `b"\xff\xfe"`, `b"[]"`, `b"{}"`, `workout` as a list, a missing, empty or numeric `id`, an `id` of `a/b`, `a b` or `ä`, and `exportedAt` missing, `"soon"`, a number, or without an offset. No message repeats the value.

- [ ] **Step 2: Run** `uv run --group cloud pytest tests_cloud/test_workout_file.py`. Expected: FAIL (no module).
- [ ] **Step 3: Implement** `workout_file.py`. Small typed getters (`number`, `text`, `boolean`, `mapping`, `items`) take the parent, the key and the path for the message. A valid ID matches `[A-Za-z0-9._-]{1,200}`. `RecursionError` from `json.loads` counts as unreadable.
- [ ] **Step 4: Run the tests again.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: read Watch Workout files for the Health Index`

---

### Task 3: Archiver

**Files:**
- Create: `src/omni_pilot_cloud/archiver.py`, `tests_cloud/test_archiver.py`
- Modify: `tests_cloud/helpers.py`

**Interfaces:**
- Consumes: `Store`, `WriteConflict`, the prefixes (Task 1); `read_identity` (Task 2)
- Produces:

```python
MAX_ATTEMPTS = 4     # the first try and up to 3 new ones

@dataclass(frozen=True)
class Archived:
    outcome: Literal["archived", "not_newer", "unreadable"]
    content: str                # first 8 characters of the file's SHA-256
    workout_id: str | None

def archive_upload(store: Store, key: str, version_id: str | None = None) -> Archived

# tests_cloud/helpers.py
def before_put(store, monkeypatch, action, times=1) -> None   # runs `action()` before each of the next `times` puts
def upload(store, key, body) -> str                           # like the phone; returns the version ID
```

- Metadata on an archived file: `exported-at`, UTC ISO text. On an unreadable file: `source-key`, the original key URL-encoded (S3 metadata must be ASCII).
- Raises `IngestError` when the uploaded version no longer exists, and `WriteConflict` after `MAX_ATTEMPTS`.

- [ ] **Step 1: Write the failing tests:**
  - `test_the_unmodified_file_is_archived`: a body with unusual spacing; the archived bytes are identical, `exported-at` is `2026-01-05T08:30:00+00:00`, outcome `archived`.
  - `test_the_newest_export_wins_in_both_orders`: older then newer, and newer then older; the archive holds the newer body both times, and the outcomes are `archived, archived` and `archived, not_newer`.
  - `test_offsets_are_compared_as_points_in_time`: `10:00:00+02:00` is older than `09:30:00+01:00`, though its text is larger.
  - `test_a_repeated_event_changes_nothing`: the archived key has one version after two calls.
  - `test_an_overwritten_upload_is_read_by_version`: same key uploaded twice with two workout IDs; both versions archived.
  - `test_two_copies_at_once`: with `before_put`, a newer copy is archived between look and write; the newer one stays. Once with an empty archive, once with an older copy in it. The other way round, the arriving newer copy wins after a new attempt.
  - `test_gives_up_after_four_attempts`: a changed archive before every put raises `WriteConflict`; exactly 4 puts were tried.
  - `test_missing_metadata_falls_back_to_the_file`: an archived object without metadata and with a newer `exportedAt` in the file stays.
  - `test_unreadable_files_are_kept_once`: parametrized with `b"not json"`, no `id` and no `exportedAt`; two calls leave one version at `archive/unreadable/<sha256>.json` with the same bytes and `source-key`; nothing under `archive/workouts/`.
  - `test_a_deleted_upload_fails`: an unknown version raises `IngestError`.
- [ ] **Step 2: Run** `uv run --group cloud pytest tests_cloud/test_archiver.py`. Expected: FAIL.
- [ ] **Step 3: Implement** `archive_upload`. The loop is look (`head`), compare, conditional `put`. An archived object that is itself unreadable counts as older.
- [ ] **Step 4: Run again.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: archive Watch Workouts, newest export wins`

---

### Task 4: Health Index and Indexer

**Files:**
- Create: `src/omni_pilot_cloud/health_index.py`, `src/omni_pilot_cloud/indexer.py`, `tests_cloud/test_indexer.py`
- Modify: `tests_cloud/helpers.py`

**Interfaces:**
- Consumes: `Store` (Task 1), `Workout`, `read_workout` (Task 2), `MAX_ATTEMPTS` (Task 3)
- Produces:

```python
# health_index.py
SCHEMA_VERSION = 1
def create(path: Path) -> sqlite3.Connection
def open_current(path: Path) -> sqlite3.Connection | None    # None: broken or another schema_version
def holds(connection, archive_key: str, etag: str) -> bool
def add_workout(connection, workout: Workout, archive_key: str, etag: str) -> None   # one transaction, replaces all rows

# indexer.py
@dataclass(frozen=True)
class RebuildResult:
    indexed: int
    failed: dict[str, str]      # archive key -> safe reason

def index_file(store: Store, archive_key: str) -> tuple[Literal["indexed", "unchanged", "rebuilt"], RebuildResult | None]
def rebuild(store: Store) -> RebuildResult

# tests_cloud/helpers.py
def index_rows(store) -> dict[str, list[dict]]   # every table of the stored index, rows sorted
def archive(store, *documents) -> None           # puts documents under archive/workouts/<id>.json
```

- [ ] **Step 1: Write the failing tests:**
  - `test_indexes_a_complete_file`: every column of `watch_workouts`, `watch_workout_zones` and `watch_workout_steps` equals `read_workout`'s value; `archive_key` is `archive/workouts/TEST-1.json`; `indexed_sources` has the key, ETag and `exported_at`; `index_meta` has `schema_version` `1`.
  - `test_the_archived_file_keeps_its_humidity`: the archived bytes are unchanged after indexing.
  - `test_any_order_and_a_rebuild_give_the_same_rows`: three workouts indexed in all 6 orders; `index_rows` is equal each time and equal after `rebuild`. (Two versions of one workout are the Archiver's job, see Task 5.)
  - `test_a_newer_version_replaces_all_rows`: from 3 zones and 2 steps to 1 zone and no steps; no old row is left.
  - `test_the_same_file_again_writes_nothing`: `unchanged`; the index key still has one version.
  - `test_a_write_conflict_loses_nothing`: with `before_put`, another workout is indexed in between; both are in the index.
  - `test_gives_up_after_four_attempts`: `WriteConflict`.
  - `test_missing_broken_or_outdated_index_is_rebuilt`: parametrized with no index, `b"broken"`, a SQLite file without tables, and `schema_version` `0`. With two archived files, indexing one gives `rebuilt` and both in the index.
  - `test_one_bad_file_does_not_stop_a_rebuild`: one of three has text in `durationSeconds`; `indexed == 2`, `failed` names its key and `workout.durationSeconds`, not the text.
  - `test_a_rebuild_started_by_a_file_reports_all_bad_files`: no index, two good files and a bad one. `index_file` on any of them gives `rebuilt`, a result with the bad key in `failed`, and an index with the good ones. Once the index exists, `index_file` on the bad one raises `FieldError`.
  - `test_an_id_that_does_not_match_its_key_is_a_failed_file`.
  - `test_an_s3_error_in_a_rebuild_keeps_the_old_index`: `get` raises `ClientError` (`SlowDown`) for the second file; the error is passed on, and the index key has no new version.
  - `test_a_file_missing_from_the_archive_fails`: `IngestError`.
- [ ] **Step 2: Run** `uv run --group cloud pytest tests_cloud/test_indexer.py`. Expected: FAIL.
- [ ] **Step 3: Implement `health_index.py`.** The tables:

```sql
CREATE TABLE index_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE indexed_sources (source_key TEXT PRIMARY KEY, etag TEXT NOT NULL, exported_at TEXT);
CREATE TABLE watch_workouts (
    workout_id TEXT PRIMARY KEY, archive_key TEXT NOT NULL, exported_at TEXT NOT NULL,
    date TEXT NOT NULL, start_time TEXT NOT NULL, start_utc TEXT NOT NULL, end_time TEXT, end_utc TEXT, time_zone TEXT,
    file_schema_version INTEGER, exporter_app TEXT, exporter_version TEXT,
    activity_type TEXT, activity_type_raw INTEGER, duration_s REAL, elapsed_s REAL, indoor INTEGER,
    swimming_location_type TEXT, lap_length_m REAL, distance_m REAL,
    avg_heart_rate REAL, min_heart_rate REAL, max_heart_rate REAL, effort_rated REAL, effort_estimated REAL,
    weather_temperature_c REAL, weather_humidity_pct REAL, weather_condition TEXT,
    elevation_ascended_m REAL, elevation_descended_m REAL,
    average_mets REAL, average_speed_mps REAL, maximum_speed_mps REAL,
    athlete_age INTEGER, athlete_sex TEXT, athlete_body_mass_kg REAL, athlete_height_cm REAL,
    athlete_resting_heart_rate REAL, athlete_vo2max REAL, athlete_cycling_ftp_w REAL, heart_rate_recovery_1min REAL,
    statistics_json TEXT, splits_json TEXT, events_json TEXT, metadata_json TEXT, source_json TEXT, device_json TEXT,
    post_workout_heart_rate_json TEXT, data_notes_json TEXT
);
CREATE INDEX watch_workouts_by_start ON watch_workouts (start_utc);
CREATE TABLE watch_workout_zones (
    workout_id TEXT NOT NULL, metric TEXT NOT NULL, zone INTEGER NOT NULL, min_value REAL, max_value REAL, seconds REAL,
    unit TEXT, source TEXT, configuration_source TEXT, PRIMARY KEY (workout_id, metric, zone)
);
CREATE TABLE watch_workout_steps (
    workout_id TEXT NOT NULL, step INTEGER NOT NULL, activity_type TEXT, activity_type_raw INTEGER, location_type TEXT,
    swimming_location_type TEXT, lap_length_m REAL, start_s REAL, end_s REAL, duration_s REAL,
    statistics_json TEXT, zones_json TEXT, events_json TEXT, metadata_json TEXT, PRIMARY KEY (workout_id, step)
);
```

  A `NOT NULL` or key violation (a zone without `metric` or `index`) must surface as `FieldError`, so read those as required in `workout_file.py` and add a test there.

- [ ] **Step 4: Implement `indexer.py`.** Work in a `TemporaryDirectory`, close the connection before reading the file's bytes. Only `FieldError` and `UnreadableFile` count as a failed file in a rebuild; everything else is passed on. Both functions share one loop: read the index with its ETag, change it, conditional `put`, and start again on `WriteConflict`.
- [ ] **Step 5: Run again.** Expected: PASS.
- [ ] **Step 6: Commit** `feat: index archived Watch Workouts and rebuild the Health Index`

---

### Task 5: The function: jobs, logs and the whole chain

**Files:**
- Create: `src/omni_pilot_cloud/handler.py`, `tests_cloud/test_handler.py`, `tests_cloud/test_integration.py`
- Modify: `tests_cloud/helpers.py`

**Interfaces:**
- Consumes: `archive_upload`, `index_file`, `rebuild`
- Produces:

```python
def handler(event: dict, context: object) -> dict     # Lambda's entry; bucket from the variable BUCKET
def run(event: dict, store: Store) -> dict            # {"processed": n} or {"indexed": n, "failed": {key: reason}}

# tests_cloud/helpers.py
def s3_event(*objects: tuple[str, str | None]) -> dict    # (key, version ID); keys encoded with quote_plus(key, safe="/")
def deliver(store) -> None    # calls `run` once for every new object under TRIGGER_PREFIXES until nothing new appears
```

- **A log line** is one JSON object on stdout: `job` (`archive`, `index`, `rebuild`), `outcome`, `duration_ms`, and where known `folder` (the key without its file name), `content`, `workout_id`, `key` (archive keys only). A failure has `outcome: "failed"`, `error` and `at`.
- `error` is the text of an `IngestError`, `ClientError <code>` for S3, and only the class name for anything else. `at` lists `file:line` of the frames inside `omni_pilot_cloud`.
- Failed files don't stop the others in the event. Afterwards `run` raises `IngestError("<n> of <m> files failed, see the log")`, outside any `except` block so that no original error is attached.
- A rebuild logs one `failed` line per bad file and one summary line. By command it doesn't raise for bad files. Started by a file, it counts that file as failed if its own key is in `failed`.
- An unknown event raises `IngestError("unknown event")`.

- [ ] **Step 1: Write the failing tests** in `test_handler.py`:
  - `workouts/…` and `manual/…` archive, `archive/workouts/…` indexes, `{"command": "rebuild"}` rebuilds; each logs its job.
  - `workouts/.check`, `workouts/` and `manual/2026-01-05/` are ignored: nothing archived, no failure.
  - A key `manual/2026-01-05/Läufe + mehr.json` is found.
  - Of three files in one event the second has a deleted version: the other two are archived, and the run raises `1 of 3 files failed, see the log`.
  - No index, one good and one bad file in the archive: the event for the good one passes and logs the bad one as failed; the event for the bad one raises.
  - `{}`, `{"command": "other"}` and an S3 event for `exports/x.xlsx` raise `IngestError`.
  - `test_logs_and_errors_hold_no_health_data`, parametrized over success, unreadable file, `FieldError`, `ClientError` and an unexpected `ValueError("SECRET-VALUE")` from a patched `read_workout`. The file is `workouts/2026-01-05/2026-01-05_0700_running_7.77km.json` with `SECRET-VALUE` in it. Neither `capsys` output nor the raised error with its `__cause__` and `__context__` contains `running`, `7.77` or `SECRET-VALUE`.
- [ ] **Step 2: Write the integration tests** in `test_integration.py`, using `upload` and `deliver`:
  - Three workouts from `workouts/` and `manual/`, one exported twice: three files in the archive, three rows in the index, the newest version of the double one.
  - The same uploads in reverse order, and `run({"command": "rebuild"}, store)`, give equal `index_rows`.
  - An older export that arrives late changes neither archive nor index.
  - An unreadable file is in `archive/unreadable/`, and the index holds the others.
- [ ] **Step 3: Run** `uv run --group cloud pytest tests_cloud`. Expected: the new tests FAIL.
- [ ] **Step 4: Implement** `handler.py`. Create the boto3 client once per instance, on first use.
- [ ] **Step 5: Run again.** Expected: PASS.
- [ ] **Step 6: Commit** `feat: add the ingest function's entry point and logs`

---

### Task 6: `make rebuild-index`

**Files:**
- Create: `src/omni_pilot_cloud/commands.py`, `tests_cloud/test_commands.py`
- Modify: `Makefile`

**Interfaces:**
- Produces: `rebuild_index(client) -> int` (exit code), `lambda_client()`, `main(argv: list[str] | None = None) -> int`

- [ ] **Step 1: Write the failing tests** with a small fake client whose `invoke` returns or raises:

| The function answers | Printed | Exit code |
| -- | -- | -- |
| `{"indexed": 3, "failed": {}}` | `Health Index rebuilt: 3 workouts` | 0 |
| `{"indexed": 2, "failed": {"archive/workouts/A.json": "workout.start is missing"}}` | the count, then the key with its reason | 1 |
| `FunctionError` with `errorMessage` | `Rebuild failed: <errorMessage>` | 1 |
| `TooManyRequestsException` | `The function is busy with another file. Try again in a minute.` | 1 |
| `ReadTimeoutError` | `No answer after 15 minutes. See the function's log before you start it again.` | 1 |

  Also: `invoke` gets `FunctionName="omni-pilot-ingest"`, `InvocationType="RequestResponse"` and the payload `{"command": "rebuild"}`, and is called exactly once in every row. `lambda_client()` has `read_timeout` 910, `retries["total_max_attempts"]` 1 and `tcp_keepalive` on; boto3's default would start a second rebuild after a timeout.

- [ ] **Step 2: Run** `uv run --group cloud pytest tests_cloud/test_commands.py`. Expected: FAIL.
- [ ] **Step 3: Implement** the command and the target, with a help line:

```make
rebuild-index:
	PYTHONPATH=src uv run --group cloud python -m omni_pilot_cloud.commands rebuild-index
```

- [ ] **Step 4: Run again.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: add make rebuild-index`

---

### Task 7: Data stack: lifecycle rules and a tighter app policy

**Files:**
- Modify: `infra/omni_pilot_infra/data_stack.py`, `infra/tests/test_data_stack.py`

**Interfaces — produces:** `BUCKET_NAME = "omni-pilot-data"` in `data_stack.py`

- [ ] **Step 1: Change the tests first:**
  - The app user's actions stay `s3:ListBucket` (whole bucket), `s3:GetObject`, `s3:PutObject`. The resources of the last two are exactly `food_db.json`, `food_mappings.yaml`, `custom_foods.yaml` and `exports/*` in this bucket.
  - Lifecycle rules, exactly four, all enabled: the existing one unchanged (all keys, old versions 30 days, `ExpiredObjectDeleteMarker`), `workouts/` with `ExpirationInDays` 30, `manual/` with `ExpirationInDays` 30, `index/` with old versions 3 days.
  - The existing tests for encryption, TLS, `Retain`, no access key and the outputs stay as they are.
- [ ] **Step 2: Run** `uv run --group infra pytest infra/tests`. Expected: the two changed tests FAIL.
- [ ] **Step 3: Implement**, then run again. Expected: PASS.
- [ ] **Step 4: Commit** `feat: limit the app user to its own files and expire the Upload Inbox`

---

### Task 8: Private values and the ingest stack

**Files:**
- Create: `infra/omni_pilot_infra/deploy_values.py`, `infra/omni_pilot_infra/ingest_stack.py`, `infra/deploy.env.example`, `infra/tests/test_deploy_values.py`, `infra/tests/test_ingest_stack.py`
- Modify: `infra/app.py`, `.gitignore`

**Interfaces:**
- Consumes: `FUNCTION_NAME`, `REGION`, `TRIGGER_PREFIXES` (Task 1), `BUCKET_NAME` (Task 7)
- Produces:

```python
@dataclass(frozen=True)
class DeployValues:
    alert_email: str            # OMNI_PILOT_ALERT_EMAIL

class DeployValueError(Exception): ...
def load_deploy_values(path: Path) -> DeployValues

class OmniPilotIngestStack(Stack):
    def __init__(self, scope, construct_id, *, bucket_name: str, code_path: str, alert_email: str, **kwargs)
```

- `infra/deploy.env.example` holds a comment and `OMNI_PILOT_ALERT_EMAIL=YOUR_EMAIL_ADDRESS`. `infra/deploy.env` and `infra/build/` go into `.gitignore`.
- `app.py` creates `OmniPilotData` and `OmniPilotIngest`, takes the code from `infra/build/ingest`, and on `DeployValueError` prints the message and exits with 1.
- `infra/app.py` runs in `infra/`, so it adds `../src` to `sys.path` for the shared names.

- [ ] **Step 1: Write the failing tests** for the values: a good file (comments, blank lines and quotes allowed); no file, a missing line, an empty value and `YOUR_EMAIL_ADDRESS` each raise `DeployValueError`, which names `OMNI_PILOT_ALERT_EMAIL` and `infra/deploy.env`; the example file itself is refused.
- [ ] **Step 2: Write the failing tests** for the stack, with a temp folder as `code_path` and `test@example.com`:
  - The function: `FunctionName` equals `FUNCTION_NAME`, `python3.14`, `arm64`, handler `omni_pilot_cloud.handler.handler`, timeout 900, memory 512, `ReservedConcurrentExecutions` 1, variable `BUCKET`. Only one more function exists, CDK's `BucketNotificationsHandler`.
  - The log group keeps logs 30 days, and the function uses it.
  - The notification's prefixes are exactly `TRIGGER_PREFIXES`, each for `s3:ObjectCreated:*`.
  - The policy with `s3:PutObject` allows exactly: `s3:ListBucket` on the bucket; `s3:GetObject` and `s3:GetObjectVersion` on `workouts/*`, `manual/*`, `macrofactor/*`, `archive/*`, `exports/*`, `index/*` and `exercise_aliases.yaml`; `s3:PutObject` on `archive/*`, `exports/*`, `index/*`. No action in the whole template contains `Delete` or is `s3:*` or `*`.
  - The budget: `COST`, `MONTHLY`, 5 USD, no filters; notifications `ACTUAL` 3, `ACTUAL` 5 and `FORECASTED` 5, each `ABSOLUTE_VALUE`, `GREATER_THAN`, by `EMAIL` to the given address.
  - `test_no_stack_needs_the_other`: both stacks in one `App`; neither has dependencies, and neither template contains `Fn::ImportValue`.
- [ ] **Step 3: Run** `uv run --group infra pytest infra/tests`. Expected: FAIL.
- [ ] **Step 4: Implement.** `Bucket.from_bucket_name(...).add_event_notification(...)` per prefix, `CfnBudget` for the budget, outputs `FunctionName` and `LogGroupName`.
- [ ] **Step 5: Run again.** Expected: PASS.
- [ ] **Step 6: Commit** `feat: add the ingest stack with triggers, limited role and budget`

---

### Task 9: Build, commands and documentation

**Files:**
- Create: `infra/build.sh`, `infra/tests/test_build.py`
- Modify: `Makefile`, `README.md`, `CLAUDE.md`

- [ ] **Step 1: Write the failing test** `infra/tests/test_build.py`: run `infra/build.sh <folder>` for two temp folders. Then:
  - both have the same relative paths and bytes;
  - every `.py` has a `.pyc` with unchecked hash (bytes 4 to 8 are `01 00 00 00`);
  - every `.so` name contains `aarch64-linux-gnu`, and there is at least one;
  - `omni_pilot_cloud/handler.py` is there; `boto3`, `moto`, `bin` and `omni_pilot` aren't.
  The first run downloads the packages, so it needs a network connection.

- [ ] **Step 2: Run it.** Expected: FAIL (no script).
- [ ] **Step 3: Write `infra/build.sh`** (executable). These flags were tried out and gave identical files twice:

```bash
#!/usr/bin/env bash
# Builds the ingest function's package for Linux ARM, without Docker.
# Lambda can't store compiled files and CDK resets file dates, so compiled code ships with unchecked hashes.
set -euo pipefail
cd "$(dirname "$0")/.."
out=${1:-infra/build/ingest}
requirements=$(mktemp)
trap 'rm -f "$requirements"' EXIT

rm -rf "$out"
mkdir -p "$out"
uv export -q --locked --only-group ingest --no-emit-project -o "$requirements"
uv pip install -q --target "$out" --python-version 3.14 --python-platform aarch64-manylinux_2_28 \
    --only-binary :all: --no-deps --require-hashes -r "$requirements"
rm -rf "$out/bin" "$out/.lock"
rsync -a --exclude __pycache__ src/omni_pilot_cloud "$out/"
uv run -q --no-project -p 3.14 python -m compileall -q -j 0 --invalidation-mode unchecked-hash \
    -s "$out" -p /var/task "$out"
```

- [ ] **Step 4: Change the Makefile targets:**

```make
infra-build:
	./infra/build.sh

infra-diff: infra-build
	cd infra && cdk diff $(STACK)

infra-deploy: infra-build
	cd infra && cdk deploy $(or $(STACK),--all)
```

- [ ] **Step 5: Run** `make test-cloud`. Expected: PASS. Then `make infra-diff` without `infra/deploy.env`. Expected: it stops and names `OMNI_PILOT_ALERT_EMAIL`.
- [ ] **Step 6: Documentation,** without private values:
  - `README.md`: rename "Deploying the Bucket" to "Deploying the AWS Stacks" and fix the link to it; add `deploy.env`, both stacks, `STACK=`, the app user's new limits; add a short section on the Watch Workout backend with `make rebuild-index` (also needed after a deploy that raises `schema_version`); add `make test-cloud`.
  - `CLAUDE.md`: commands; a "Cloud backend" part in Architecture (modules, jobs, tables); Infrastructure (two stacks, private values, the app's new policy); invariants: the archive is written first and never deleted from, newest `exportedAt` wins, one code path for single files and rebuilds, `schema_version` instead of migrations, no file names or values in logs, the app never imports the cloud package.
- [ ] **Step 7: Run everything:** `make test`, `make test-cloud`, `make lint`. Expected: all pass.
- [ ] **Step 8: Search the branch for private data:** `git diff main...HEAD | grep -n -i -E '@[a-z0-9.-]+\.[a-z]{2,}|[0-9]{12}'`. Expected: only `@example.com` and the made-up account `123456789012`.
- [ ] **Step 9: Commit** `feat: build and deploy the ingest function without Docker`

---

### Task 10: Live check (with the user)

Nothing here runs without the user's go-ahead. Real data stays out of the repo, commits and the pull request.

- [ ] **Step 1:** The user creates `infra/deploy.env` from the example, with their email address.
- [ ] **Step 2:** Run `make infra-diff` and show the user a summary. Expected for the data stack: one changed user policy and three new lifecycle rules, no replaced bucket. The ingest stack is new. **Wait for approval.**
- [ ] **Step 3:** Deploy the data stack first (`STACK=OmniPilotData`). The user then runs `make pull`, `make analyze FILE=…` and `make push` in their own checkout. If one of them is refused, deploy the old policy from `main` again before looking for the cause.
- [ ] **Step 4:** Deploy the ingest stack (`STACK=OmniPilotIngest`).
- [ ] **Step 5:** With the user's go-ahead, copy the Watch Workouts of the old bucket to `workouts/<export-date>/` in the new one. Check: the archived bytes equal the originals, the index has one row per workout, humidity is between 0 and 100, and the log has no file name or value.
- [ ] **Step 6:** Download the index, run `make rebuild-index`, download it again. Expected: the same rows in every table.
- [ ] **Step 7:** Copy one of the files to `manual/` as well. Expected: outcome `not_newer`, no new version in the archive.
- [ ] **Step 8:** Write the results as counts into the pull request, and tick the ticket's criteria.
