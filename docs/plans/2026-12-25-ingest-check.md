# The Daily Ingest Check: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every morning the `ingest` function processes what is missing, emails the user once if something still needs them, and Claude's answers mention an open problem that affects the question.

**Architecture:** A new job `check` in the `ingest` function repairs with the Archiver's and Indexer's own code, works out the open problems, stores them in `index/status.json` and sends one email through SNS. The server reads that file next to the index and adds one line above the last line of an answer. The ingest stack gets the topic, the schedule and the alarm, switched off until BAR-151.

**Tech Stack:** Python 3.14, sqlite3, boto3 (from Lambda), moto, pytest, uv, AWS CDK (Python), ruff.

**Spec:** `docs/specs/2026-12-25-ingest-check-design.md`. "§" below means its sections. Read it with this plan.

## Global Constraints

- The repo is public: only made-up data in code, tests, docs and commits. No address, domain, account ID or real figure.
- No test talks to AWS. `moto` fakes S3. SNS is faked by hand, because `moto` never counts a confirmed subscription.
- `omni_pilot` doesn't change and never imports `omni_pilot_cloud`. `requirements.txt` doesn't change.
- Modules of `ingest` never import from `omni_pilot_cloud.server`.
- Nothing is ever deleted from S3. The role gets no delete right.
- Logs never hold a value from a file or a file name from the phone. Emails and `status.json` texts hold no health values, no file names from the phone and no names of foods, exercises or sessions. Unknown columns and sheets are only counted.
- Errors are raised outside of `except` blocks, as in the rest of the package.
- Days are Berlin days, and ages are differences between days, never hours.
- Limits: inbox and missing days 60 days, missing data from day 30, no Watch Workout from day 5, session without a workout from day 2, weekly = 7 days, rebuild above 20 missing files, status ignored after 2 days (48 hours).
- An answer keeps its data-age line last, and at most 40,000 characters.
- Commit messages are one line. Never use bare `git stash`.
- No AWS change without the user's go-ahead after they have seen the diff (Task 9).

## Review Focus

1. **A code bug makes every archived file fail at once:** the email stays readable, with 5 problems of a kind in full and the rest counted (Task 4).
2. **The very first run on an empty bucket:** it finishes, builds an empty index and reports that no Watch Workout has arrived (Task 5).
3. **A workout or a planned day of food dated in the future:** it doesn't hide that nothing has arrived for days (Task 3).
4. **An upload shortly after midnight in Berlin,** which is still the day before in UTC: the email names the Berlin day (Task 3).
5. **A problem that was solved and comes back:** it counts as new and is emailed at once (Task 5).

## Files

| File | Responsibility |
| -- | -- |
| `src/omni_pilot_cloud/days.py` (new, shared) | How days are written, and today in Berlin. Moved from `server/formats.py` and `server/periods.py` |
| `src/omni_pilot_cloud/open_problems.py` (new, shared) | A problem, the status, and `index/status.json` |
| `src/omni_pilot_cloud/workout_links.py` | Also: why a strength workout has no sets. Moved from `server/entries.py` |
| `src/omni_pilot_cloud/store.py` | Also: list files with ETag, and all versions |
| `src/omni_pilot_cloud/archiver.py` | Also: try an unreadable file again |
| `src/omni_pilot_cloud/indexer.py` | Also: open the stored index for reading |
| `src/omni_pilot_cloud/jobs.py` (new) | Run one file or a rebuild and log it. Moved from `handler.py` |
| `src/omni_pilot_cloud/repair.py` (new) | §5 |
| `src/omni_pilot_cloud/problems.py` (new) | §6: what is still wrong, with its texts |
| `src/omni_pilot_cloud/email_text.py` (new) | §7: which problems are due, subject and text |
| `src/omni_pilot_cloud/ingest_check.py` (new) | The job: repair, find, store, send |
| `src/omni_pilot_cloud/{handler,commands,__init__}.py` | The command `check`, `make ingest-check`, `STATUS_KEY` |
| `src/omni_pilot_cloud/server/open_problems_copy.py` (new) | The server's current copy of the status |
| `src/omni_pilot_cloud/server/{data_age,index_copy,app,tools}.py`, all nine tool modules, `strength.py`, `workouts.py` | §8 |
| `infra/omni_pilot_infra/ingest_stack.py`, `infra/app.py`, `infra/build.sh`, `Makefile` | §10 |

---

### Task 1: Shared days and reasons

A refactoring: the ingest function needs code that only the server has today. No answer changes.

**Files:**
- Create: `src/omni_pilot_cloud/days.py`, `tests_cloud/test_days.py`
- Modify: `src/omni_pilot_cloud/server/{formats,periods,entries}.py`, `src/omni_pilot_cloud/workout_links.py`, every module that imports the moved names, `infra/build.sh` (`days` in both lists), `pyproject.toml` (`tzdata` in the group `ingest`, as in `server`), `uv.lock`
- Test: move the tests of `day`, `month`, `day_ranges` and `today_in_berlin` to `test_days.py`; `tests_cloud/test_workout_links.py`

**Interfaces — Produces:**
- `days.day(iso: str) -> str`, `days.month(iso: str) -> str`, `days.day_ranges(days: list[date]) -> str`, `days.today_in_berlin(now: datetime) -> date`: unchanged, with their constants. The old places don't re-export them.
- `workout_links.Missing = Literal["not_logged", "not_reached", "no_export", "too_far", "ambiguous", "no_duration"]`
- `workout_links.why_missing(connection: sqlite3.Connection, workout_id: str, date: str) -> Missing`: the body of `entries._why_missing`, reading columns by position so that it works with any `row_factory`. `entries.py` calls it.

- [ ] **Step 1:** Move the tests and add to `test_workout_links.py` a `test_why_missing_works_without_named_rows`: with an index whose only export covers the day and has a later session, a plain connection (no `row_factory`) gives `"not_logged"`; with a session on an earlier day only, `"not_reached"`; without an export, `"no_export"`.
- [ ] **Step 2:** `uv run --group cloud pytest tests_cloud -q`. Expected: import errors for the new names.
- [ ] **Step 3:** Move the code, update the imports, run `uv lock`.
- [ ] **Step 4:** `make test-cloud` and `make lint`. Expected: all pass, including `test_holds_exactly_the_modules_the_function_imports`.
- [ ] **Step 5:** `git commit -am "refactor: share days and the reasons for missing sets with the ingest function"` (after `git add` of the new files).

### Task 2: Repair

**Files:**
- Create: `src/omni_pilot_cloud/jobs.py`, `src/omni_pilot_cloud/repair.py`, `tests_cloud/test_repair.py`
- Modify: `store.py`, `archiver.py`, `indexer.py`, `handler.py`
- Test: `tests_cloud/test_store.py`, `test_archiver.py`

**Interfaces — Consumes:** `days.today_in_berlin`.

**Produces:**

```python
# store.py
class StoredFile(NamedTuple):
    key: str
    etag: str               # with quotes, as `StoredObject.etag`
    uploaded_at: datetime
class StoredVersion(NamedTuple):
    key: str
    version_id: str
    etag: str
    uploaded_at: datetime
    replaced_at: datetime | None    # when a newer version or a delete marker took its place
Store.list_files(prefix: str) -> list[StoredFile]        # by key, without keys that end in "/"
Store.list_versions(prefix: str) -> list[StoredVersion]  # oldest first, without delete markers

# archiver.py
def retry_unreadable(store: Store, key: str) -> Archived  # outcome "unreadable" when nothing has changed

# indexer.py
@contextmanager
def reading(store: Store) -> Iterator[sqlite3.Connection | None]  # None: missing, broken or outdated

# jobs.py
@dataclass(frozen=True)
class FileRun:
    outcome: str
    failed: dict[str, str]  # key → reason that is safe to log; also other files when the run rebuilt the index
def run_file(store: Store, key: str, version_id: str | None = None) -> FileRun
def run_rebuild(store: Store) -> RebuildResult      # raises IngestError
def safe_name(archive_key: str) -> dict[str, str]   # was handler._loggable
def log(job: str, outcome: str, started: float, **known: object) -> None

# repair.py
@dataclass(frozen=True)
class FailedFile:
    key: str
    reason: str
    uploaded_at: datetime
    version_id: str | None = None   # of an upload
    gone_on: date | None = None     # when S3 deletes the last copy of an upload
@dataclass(frozen=True)
class Repaired:
    count: int                      # files that are in the index now and were not before
    not_archived: list[FailedFile]
    not_indexed: list[FailedFile]   # may have the alias file
    unreadable: list[StoredFile]
    index_error: str | None         # why the index couldn't be built
def repair(store: Store, today: date) -> Repaired
```

- [ ] **Step 1: Tests for `store` and `archiver`.** `test_list_versions_knows_when_each_was_replaced`: a key written twice and then deleted gives two versions, oldest first, the first replaced at the second's `uploaded_at`, the second at the marker's time; a key written once has `replaced_at is None`; two keys whose names start alike don't mix. `test_list_files_leaves_out_folders`. `test_an_unreadable_file_that_can_be_read_now_is_archived`: put a valid Watch Workout under `archive/unreadable/<sha>.json` and a valid export under `<sha>.xlsx`; `retry_unreadable` returns `"archived"`, the bytes are under `archive/workouts/` and `exports/`, and the unreadable copy is still there; a second call returns `"not_newer"` and `"already_archived"`; a broken file returns `"unreadable"` and writes nothing.
- [ ] **Step 2:** Run them. Expected: FAIL, names not defined.
- [ ] **Step 3:** Implement them. `archive_upload` and `retry_unreadable` share the part after reading; the kind of an unreadable file is its suffix.
- [ ] **Step 4:** Move `_run_file`, `_run_rebuild`, `_log_rebuild`, `_loggable` and `_log` from `handler.py` to `jobs.py` with the interface above. `handler.run` behaves as before. Run `tests_cloud/test_handler.py`: PASS without changes to its assertions.
- [ ] **Step 5: Tests for `repair`**, with `TODAY = date(2026, 1, 10)`. moto stamps every upload with the real time, so a test helper `uploaded(store, monkeypatch, {key: datetime})` wraps `store.list_versions` and `store.list_files` and replaces `uploaded_at` (and `replaced_at` by the same shift) for these keys:

| Test | Asserts |
| -- | -- |
| `test_a_lost_event_is_made_up_for` | files under `workouts/`, `manual/`, `macrofactor/` that no event was run for: archived and in `index_rows`, `count` is their number, no failures |
| `test_overwritten_and_deleted_uploads_are_found` | two exports under the same key, a workout deleted by the phone: all in the archive |
| `test_nothing_to_do_downloads_nothing` | after `deliver`, `Store.get` is only called for the index and for unreadable files, `count == 0`, nothing written |
| `test_uploads_older_than_60_days_are_left_alone` | 60 days old: archived; 61: not |
| `test_a_folder_and_the_connection_check_are_ignored` | `workouts/` and `workouts/.check` |
| `test_an_unusable_index_is_rebuilt` | parametrized: missing, broken, schema 0 |
| `test_a_deleted_alias_file_takes_effect` | `exercise_aliases` is empty afterwards |
| `test_many_missing_files_lead_to_one_rebuild` | 20 missing: `indexer.rebuild` not called; 21: called once |
| `test_a_file_that_fails_stops_no_other` | one workout with a wrong type in `workout.durationSeconds`, one good one: the good one is indexed, `not_indexed` has the key and the `FieldError` text; the same with 21 more files, through the rebuild |
| `test_a_broken_alias_file_is_a_failed_file` | its key and reason are in `not_indexed` at every run |
| `test_an_upload_that_cannot_be_archived` | `store.put` fails with `s3_error("SlowDown")` for `archive/`: `not_archived` with reason `ClientError SlowDown`; `gone_on` is 60 days after the upload for a current file under `workouts/`, 30 days after `replaced_at` for a replaced one, `None` for the current `macrofactor/macrofactor.xlsx` |
| `test_an_index_that_cannot_be_built` | `store.put` fails for `index/`: `index_error == "ClientError SlowDown"`, no exception |
| `test_an_error_while_listing_stops_the_check` | `list_versions` raises: so does `repair` |

- [ ] **Step 6:** Run. Expected: FAIL, `repair` not defined.
- [ ] **Step 7: Implement `repair`** in the order of §5. An upload is skipped when its ETag is among those under `archive/workouts/`, `exports/` or `archive/unreadable/`. Unreadable files are listed after the uploads were archived; an error while retrying one is logged and leaves it unreadable. A file counts as not indexed only if it was listed, isn't held by the final index with its ETag, and a run gave a reason, so a file that arrives meanwhile is no failure.
- [ ] **Step 8:** `uv run --group cloud pytest tests_cloud -q`, `make lint`. Expected: PASS.
- [ ] **Step 9:** Commit: `feat: find and process files the ingest function missed`

### Task 3: Open problems

**Files:**
- Create: `src/omni_pilot_cloud/open_problems.py`, `src/omni_pilot_cloud/problems.py`, `tests_cloud/test_open_problems.py`, `tests_cloud/test_problems.py`
- Modify: `src/omni_pilot_cloud/__init__.py` (`STATUS_KEY = "index/status.json"`)

**Interfaces — Consumes:** `Repaired`, `FailedFile`, `StoredFile`, `jobs.safe_name`, `workout_links.why_missing`, `days.*`.

**Produces:**

```python
# open_problems.py
Data = Literal["workouts", "nutrition", "strength", "recordings"]  # recordings: that a session has a Watch Workout
@dataclass(frozen=True)
class Affected:
    data: Data
    first: str | None = None  # None: no limit
    last: str | None = None
@dataclass(frozen=True)
class Problem:
    id: str
    kind: str
    weekly: bool
    text: str                 # what is wrong, for the email
    advice: str               # what to do, may have several lines
    note: str | None          # for answers, without a full stop; None when it affects none
    affects: tuple[Affected, ...] = ()
    since: str = ""           # the day it was first found
    emailed: str | None = None
    def touches(self, data: Collection[Data], first: str | None, last: str | None) -> bool
@dataclass(frozen=True)
class Status:
    checked_at: datetime
    problems: tuple[Problem, ...]
def write_status(status: Status) -> bytes
def read_status(body: bytes) -> Status | None   # None when it is not one

# problems.py
FROM_INDEX: frozenset[str]  # the kinds that only the index's content can tell
def find(connection: sqlite3.Connection | None, repaired: Repaired, today: date) -> list[Problem]
```

The kinds with their exact texts. `DAY` is `days.day(…)`, `DAYS` is `days.day_ranges(…)`, WHAT is `Watch Workout` or `MacroFactor export`. "Ask" stands for `Ask Claude Code in the omni-pilot repo to look at it.`

| Kind and ID | Text | Advice | Note |
| -- | -- | -- | -- |
| `index` | `The Health Index can't be built: REASON.` | Ask | `the Health Index couldn't be updated, so newer data may be missing` |
| `aliases` | `exercise_aliases.yaml can't be used, so renamed exercises aren't joined: REASON.` | `Correct the file and upload it again.` | `exercise_aliases.yaml is broken, so renamed exercises aren't joined` |
| `not_archived:<8 of the key's SHA-256>:<version>` | `A WHAT uploaded on DAY can't be copied to the archive: REASON.` | Ask, and with `gone_on` a second line `S3 deletes its last copy on DAY.` | `a WHAT uploaded on DAY couldn't be processed, so it may be missing here` |
| `not_indexed:<key's SHA-256, 8>` | `A WHAT uploaded on DAY can't be added to the Health Index: REASON. It is safe in the archive as NAME.` | Ask | as above |
| `missing_columns:<sheet>:<8 of the names' SHA-256>` | `MacroFactor's sheet SHEET no longer has: NAME, NAME.` | `Ask Claude Code in the omni-pilot repo to adapt the MacroFactor reader.` | `MacroFactor changed its sheet SHEET, so figures may be missing here` |
| `no_workouts` | `No Watch Workout has arrived since DAY (N days).` or `No Watch Workout has arrived yet.` | `Nothing, if it was a rest week. Otherwise open My Workouts on the phone and check its upload.` | `no Watch Workout has arrived since DAY, so newer ones may be missing` (`no Watch Workout has arrived yet`) |
| `missing_data` | one or both lines: `Nutrition is missing for DAYS.` `Sets are missing for the strength workouts of DAYS.` | `Share a MacroFactor export that starts on DAY or earlier.` / `After DAY+60, DAY can no longer be exported.` / when it applies `This is the last reminder about DAYS.` | `MacroFactor data is missing for DAYS, because no export has brought it` |
| `no_workout_for:<date>` | `The Strength Session on DAY has no Watch Workout.` (`The N Strength Sessions on DAY have no Watch Workout.`) | `Export that day's workout from My Workouts by hand.` | the text in lower case at the start, `so it doesn't count here` (`they don't`) added |
| `unreadable:<key>` | `A WHAT uploaded on DAY can't be read.` | `Export that workout again from My Workouts.` or `Share a new export from MacroFactor.` | `a WHAT uploaded on DAY can't be read, so it may be missing here` |
| `unknown_columns:<sheet>:<8>`, `unknown_sheets:<8>` | `MacroFactor's sheet SHEET has N columns the backend doesn't know.` / `MacroFactor's export has N sheets the backend doesn't know.` (singular for 1) | `Ask Claude Code in the omni-pilot repo whether they are useful. Everything else was read as usual.` | None |

NAME of an indexed file is its key, or `a file with the key hash …` when `safe_name` gives only a hash. Weekly: the first seven rows. `kind` is the ID's part before the first `:`. `affects` follows §8. The order of the list is the order of this table.

- [ ] **Step 1: Tests for `open_problems`.** `read_status(write_status(status)) == status`; `read_status` gives `None` for `b""`, `b"broken"`, `b"[]"`, a missing field and a wrong type. `touches`, parametrized: same day, the day before the first, the day after the last, no limits on either side, another kind of data.
- [ ] **Step 2: Tests for `find`**, with `TODAY = date(2026, 3, 1)` and `connect(tmp_path, …)`:

| Test | Asserts |
| -- | -- |
| `test_no_workout_for_days` | last one 4 days ago: none; 5: the text with `(5 days)`; one dated tomorrow besides it changes nothing; an empty index: `has arrived yet` |
| `test_nutrition_that_never_arrived` | a hole at age 29: none; at 30 and at 60: open; at 61: none; a day in Quick Export without food: none; a strength-only export that covers the hole: open |
| `test_sets_that_never_arrived` | a strength workout 30 days old with `no_export` and with `not_reached`: open; `not_logged`, `too_far` and a linked one: none; a day without lifting that no export covers: only nutrition |
| `test_the_reminder_names_the_first_day_and_the_last_chance` | holes at ages 60, 53 and 40: one problem; starts on the oldest; `After TODAY, …`; `last reminder` names the day aged 60 only, since 53 + 7 is still 60 |
| `test_a_session_without_a_workout` | 1 day old: none; 2 and 60: open; 61: none; a strength workout without a link that day: none; a run that day: open; two sessions: plural |
| `test_missing_columns` | an export of the last 60 days without `Protein (g)`: weekly, affects nutrition on its days; one with a latest day 61 days ago: none |
| `test_unknown_columns_are_counted` | two unknown columns: `2 columns`, and neither name anywhere in the `Problem`; one more later: another ID |
| `test_failed_and_unreadable_files` | each text and `affects` for a workout and an export; an export file whose upload day has nutrition already affects nothing; an upload at 23:30 UTC is named by the next day, the Berlin one |
| `test_without_an_index` | `connection=None` with `index_error`: only `index`, file and alias problems |
| `test_a_healthy_index_has_no_problems` | an empty list |

- [ ] **Step 3:** Run. Expected: FAIL, modules missing.
- [ ] **Step 4:** Implement both modules. "Last reminder" days are those whose age plus 7 is over 60.
- [ ] **Step 5:** Run the two test files and `make lint`. Expected: PASS.
- [ ] **Step 6:** Commit: `feat: work out what is still wrong after the repair`

### Task 4: The email

**Files:** Create `src/omni_pilot_cloud/email_text.py`, `tests_cloud/test_email_text.py`

**Interfaces — Consumes:** `Problem`. **Produces:**

```python
class Email(NamedTuple):
    subject: str
    text: str
    named: frozenset[str]   # the IDs it lists, whose week starts again
def email_for(problems: Sequence[Problem], today: date) -> Email | None  # None: nothing is new or due
```

- [ ] **Step 1: Tests.** `test_the_sample_email`: an unreadable workout never emailed and `missing_data` emailed 3 days ago give exactly this (days as in §7):

```
Omni Pilot: 1 new problem, 1 still open

NEW

A Watch Workout uploaded on Mon 5 Jan 2026 can't be read.
  What to do: Export that workout again from My Workouts.

STILL OPEN

Nutrition is missing for Tue 2 Dec 2025 to Thu 4 Dec 2025.
  What to do: Share a MacroFactor export that starts on Tue 2 Dec 2025 or earlier.
  After Sat 31 Jan 2026, Tue 2 Dec 2025 can no longer be exported.
```

Subject variants: `Omni Pilot: 2 new problems`, `Omni Pilot: 1 problem still open`, `Omni Pilot: 2 problems still open`. `test_when_an_email_is_due`: weekly emailed 6 days ago: `None`; 7: due; once, emailed: `None` and not listed next to others. `test_an_email_lists_every_open_weekly_problem`: `named` has also the one that isn't due. `test_many_problems_of_a_kind_are_counted`: 283 `not_indexed`: 5 in full, then `… and 278 more like these.`, all 283 in `named`, the subject counts 283, and the subject is ASCII and under 100 characters.

- [ ] **Step 2:** Run. Expected: FAIL. **Step 3:** Implement. Lines of the advice after the first are indented by two spaces. **Step 4:** Run. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: write one email about new and open problems`

### Task 5: The job and its command

**Files:**
- Create: `src/omni_pilot_cloud/ingest_check.py`, `tests_cloud/test_ingest_check.py`
- Modify: `handler.py`, `commands.py`, `Makefile` (target `ingest-check` and its help line `Process missed files now and email about problems`), `infra/build.sh` (new modules in both lists as imported), `tests_cloud/helpers.py`
- Test: `tests_cloud/test_handler.py`, `test_commands.py`

**Interfaces — Consumes:** Tasks 2 to 4. **Produces:**

```python
# ingest_check.py
class Topic:
    def __init__(self, client, arn: str)
    def send(self, subject: str, text: str) -> None   # IngestError when no address is confirmed
class Checked(NamedTuple):
    repaired: int
    problems: tuple[Problem, ...]
    emailed: bool
def check(store: Store, topic: Topic, now: datetime) -> Checked
# handler.py
def run(event: dict, store: Store, topic: Topic | None = None, now: datetime | None = None) -> dict
# helpers.py
class FakeSns:   # get_topic_attributes and publish; .confirmed: int = 1, .error: Exception | None, .sent: list[dict]
```

`{"command": "check"}` returns `{"repaired": 2, "emailed": true, "problems": [{"text": …, "advice": …}]}`. The topic's ARN is in the environment variable `TOPIC_ARN`.

- [ ] **Step 1: Tests for `check`:**

| Test | Asserts |
| -- | -- |
| `test_a_healthy_bucket_gets_no_email` | nothing sent, status with `checked_at == now` and no problems |
| `test_the_first_run_on_an_empty_bucket` | an index exists, `no_workouts` and `missing_data` are open, one email |
| `test_two_runs_on_one_day_send_one_email` | the second returns `emailed is False`; `since` and `emailed` stay |
| `test_a_weekly_problem_comes_again_after_7_days` | runs on day 0, 6, 7: emails on 0 and 7 |
| `test_a_problem_that_comes_back_is_new` | open, solved, open again within a week: two emails, `since` is the later day |
| `test_a_failed_email_is_sent_by_the_next_run` | `publish` fails: `check` raises, the status has the problem with `emailed is None`; the next run sends it |
| `test_an_address_that_is_not_confirmed_counts_as_not_sent` | `confirmed = 0`: `publish` isn't called, error `no email address is confirmed for the alerts` |
| `test_a_broken_status_starts_empty` | `b"broken"` in `index/status.json`: one email, a good status afterwards |
| `test_problems_of_the_index_stay_when_it_cannot_be_built` | yesterday's `missing_data` is still there next to `index` |

- [ ] **Step 2: Tests for the handler:** the last log line of a good run is `{"job": "check", "outcome": "finished", "repaired": 0, "open": {"no_workouts": 1}, "emailed": true, "duration_ms": …}`; a failed one ends in `"outcome": "failed"` with `describe`'s fields and raises `IngestError("the check failed: …")`; no line and no error holds a food, exercise, column from the file or phone file name.
- [ ] **Step 3: Tests for the command** in the style of `test_rebuild_index`:

```
Repaired: 2 files. Email sent: yes.
No Watch Workout has arrived since Mon 5 Jan 2026 (7 days).
  What to do: Nothing, if it was a rest week. Otherwise open My Workouts on the phone and check its upload.
```

`Repaired: 0 files. Email sent: no.` and `No open problems.` otherwise. Exit code 0 for a finished check, also with problems, and 1 for `Check failed: …`, a busy function, a lost connection and a timeout, with the same sentences as the rebuild ("the check" for "the rebuild").
- [ ] **Step 4:** Run. Expected: FAIL.
- [ ] **Step 5:** Implement. `check` in this order: repair, read the old status, find, take over `since` and `emailed` by ID (and the old problems of `FROM_INDEX` when there is no index), store the status, send if due, store it again with `emailed = today` for `Email.named`. The status is written without a condition, because only this job writes it and one run is active at a time. The commands share the code that calls the function.
- [ ] **Step 6:** `make test-cloud`, `make lint`. Expected: PASS.
- [ ] **Step 7:** Commit: `feat: run the Ingest Check by command`

### Task 6: Open problems in answers

**Files:**
- Create: `src/omni_pilot_cloud/server/open_problems_copy.py`, `tests_cloud/test_server_open_problems.py`
- Modify: `server/{data_age,index_copy,app,tools,strength,workouts}.py` and the nine tool modules
- Test: also `tests_cloud/helpers.py` (`connect(tmp_path, *files, problems=())`)

**Interfaces — Consumes:** `Problem.touches`, `read_status`, `STATUS_KEY`. **Produces:**

```python
# open_problems_copy.py
class OpenProblems:
    def __init__(self, store: Store, now: Callable[[], datetime])
    def current(self) -> tuple[Problem, ...]  # () when missing, broken, older than 48 hours or S3 can't be read
# index_copy.py
class IndexConnection(sqlite3.Connection):
    problems: tuple[Problem, ...] = ()
class IndexCopy:
    def __init__(self, store: Store, folder: Path, problems: Callable[[], tuple[Problem, ...]] = tuple)
# data_age.py
class DataAge: …; problem: str | None = None
def data_age(connection, data: Collection[Data] = (), first: str | None = None, last: str | None = None) -> DataAge
def data_age_line(age: DataAge) -> str    # the problem's line first, when there is one
# workouts.py
def age_with_workouts(connection, data: Collection[Data] = ("workouts",), first=None, last=None) -> DataAge
```

The connection carries the problems, so every place that already calls `data_age` can name them and no tool's signature changes. `write` needs no change: it measures and writes `data_age_line`.

The line: `Open problem: NOTE.` For several: `Open problems: NOTE; NOTE; NOTE; and 2 more.`, three at most, in the order of the status.

What each tool asks about, set as soon as its period is known and used for its answer and its "nothing found" errors:

| Tool | Data | Days |
| -- | -- | -- |
| `get_workout` | `workouts`, `recordings`, and `strength` when an entry is a strength workout or `type` is strength | with a date: that day. With an ID: the workout's day. Else: from the day of the workout shown, no end |
| `list_workouts` | the same | the period |
| `get_workout_series` | `workouts` | the workout's day |
| `get_nutrition` | `nutrition` | the period |
| `list_meals` | `nutrition` | the days asked for. Without dates: from the latest day with meals, no end |
| `get_fitness_trend` | `workouts` for VO₂max and resting heart rate, `nutrition` for trend weight | the period |
| `get_strength_progress`, `get_exercise_history` | `strength` | the period as asked (`strength._asked_period`), without an end when none was given |
| `get_training_summary` | `workouts`, `strength` | the period |

Errors for an index without any data of the kind, and for an unknown type or exercise, ask about the tool's data without limits. Errors about wrong parameters, such as an unknown ID, stay as they are.

- [ ] **Step 1: Tests.** `test_every_tool_names_a_problem_that_touches_its_period`, parametrized over the table: a problem on the last day of the period gives the line directly above the data-age line, one on the day after gives none, one with another kind of data gives none. `test_nothing_found_names_it_too` for an empty period of each tool. `test_the_latest_workout_and_no_uploads_since`: `no_workouts` from the day after the shown workout is named; with `date=` of an older day it isn't. `test_several_problems_share_a_line` (2 and 5). `test_an_answer_with_a_problem_keeps_the_limit`: over 40,000 characters of meals with a problem, `len(answer) <= 40_000` and the two last lines are whole. For `OpenProblems`: missing, 403, `SlowDown`, broken, 48 hours old (used), a minute more (ignored), and an unchanged file isn't downloaded again.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement. Add to `INSTRUCTIONS`, before the paragraph about the last line: `A line that starts with "Open problem" names something that is missing from the data behind this answer. Tell the user in one sentence, and still answer the question.` Extend `test_says_how_to_read_the_answers` by it.
- [ ] **Step 4:** Add the modules to the `server` list in `infra/build.sh`. `make test-cloud`, `make lint`. Expected: PASS, with every existing sample answer unchanged.
- [ ] **Step 5:** Commit: `feat: mention an open problem that affects the answer`

### Task 7: Topic, schedule and alarm

**Files:** Modify `infra/omni_pilot_infra/ingest_stack.py`, `infra/app.py`. Test: `infra/tests/test_ingest_stack.py`, `infra/tests/test_server_stack.py` if it builds the ingest stack.

**Interfaces — Produces:** `OmniPilotIngestStack(…, alert_email: str, check_switched_on: bool)`; in `infra/app.py` the constant `CHECK_SWITCHED_ON = False` with a comment that BAR-151 turns it on after a first run of `make ingest-check`.

- [ ] **Step 1: Tests:**

| Test | Asserts |
| -- | -- |
| `test_emails` | one `AWS::SNS::Topic` without a `KmsMasterKeyId` (CloudWatch couldn't publish to an encrypted one), one subscription with protocol `email` and `test@example.com`; the function's environment has `BUCKET` and `TOPIC_ARN` |
| `test_the_check_runs_at_8_in_berlin` | one `AWS::Scheduler::Schedule`: `cron(0 8 * * ? *)`, `Europe/Berlin`, no flexible window, input `{"command":"check"}`, `State` `DISABLED` and with the switch on `ENABLED` |
| `test_an_alarm_when_no_check_finished` | a metric filter on the function's log with the pattern for `$.job = "check"` and `$.outcome = "finished"`, value 1, without a default value; an alarm `omni-pilot-ingest-check` on its sum: period 3600, 26 periods and 26 datapoints, `LessThanThreshold` 1, `TreatMissingData` `breaching`, action the topic, `ActionsEnabled` as the switch |
| `test_role_reads_and_writes_only_what_it_needs` | extended by `s3:ListBucketVersions` on the bucket, `sns:Publish` and `sns:GetTopicAttributes` on the topic |
| `test_nothing_may_delete` | unchanged, passes |
| `test_it_is_off_until_the_go_live` | `infra/app.py` has `CHECK_SWITCHED_ON = False` |

- [ ] **Step 2:** Run `uv run --group infra pytest infra/tests -q`. Expected: FAIL.
- [ ] **Step 3:** Implement with `aws_sns`, `aws_sns_subscriptions`, `aws_scheduler`, `aws_scheduler_targets` (`retry_attempts=2`), `aws_cloudwatch`, `aws_cloudwatch_actions`. Take care that the cron field for the weekday comes out as in the test.
- [ ] **Step 4:** Run. Expected: PASS. **Step 5:** Commit: `feat: schedule the Ingest Check and watch that it runs`

### Task 8: The whole chain, and the docs

**Files:** Modify `tests_cloud/test_integration.py`, `README.md`, `CLAUDE.md`, `CONTEXT.md`, the spec if something came out differently.

- [ ] **Step 1: Integration tests**, over HTTP for the answers, with a clock given to both functions:
  - `test_a_broken_file_is_emailed_once_and_named_only_where_it_matters`: a broken file under `workouts/`, two checks on two days: one email; `get_workout` for that day has the line; `get_nutrition` and `list_workouts` for the month before don't.
  - `test_a_file_whose_event_got_lost_is_picked_up`: a workout uploaded without `deliver`, then a check: `get_workout` shows it. The events of the check's own copies, delivered afterwards, change nothing (`versions(store, INDEX)` stays).
  - `test_a_strength_only_export_causes_no_email`: with recent nutrition and its Watch Workout there: nothing sent, the sets are in the answer.
- [ ] **Step 2:** Run `make test` and `make test-cloud`. Expected: PASS.
- [ ] **Step 3: README:** a section after the rebuild: what the check does, what an email means, `make ingest-check`, that it is switched off until the go-live; confirming the address as in §11, as a deploy step; the alert email's second use; the new parts of `OmniPilotIngest`.
- [ ] **Step 4: CLAUDE.md:** the command, the new modules, the data flow, the stack, and these invariants with their tests: the check uses the Archiver's and Indexer's own code; the status is stored before the email; a problem's `since` and `emailed` go by its ID; unknown names are only counted; the server only reads the status and ignores an old one; the alarm depends on the "finished" line.
- [ ] **Step 5: CONTEXT.md:** `**Open Problem**: Something the Ingest Check could not repair, with the data and the days it affects. It stays open until a later check no longer finds it. _Avoid_: error, incident, alert`
- [ ] **Step 6:** `make lint`. Commit: `docs: describe the Ingest Check`

### Task 9: Deploy and live check

Needs the user. Nothing here starts without their go-ahead.

- [ ] **Step 1:** `make infra-diff`. Show the user the changes of `OmniPilotIngest` and `OmniPilotServer` (`OmniPilotData` has none) and wait.
- [ ] **Step 2:** `make infra-deploy STACK=OmniPilotIngest`, then `STACK=OmniPilotServer`.
- [ ] **Step 3:** The user confirms the address in the SNS console (§11).
- [ ] **Step 4:** `make ingest-check` twice. Expected: one email about the missing Watch Workouts, none from the second run.
- [ ] **Step 5:** The user asks Claude about the last workout (the problem is mentioned) and about nutrition (it isn't).
- [ ] **Step 6:** With the user's go-ahead: turn the alarm's actions on, set it to `ALARM`, wait for the email, turn them off again.
- [ ] **Step 7:** Read both logs. Note the run time and the alarm's cost in BAR-150, and the results in the spec's live check. Commit: `docs: record the live check`
