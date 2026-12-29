# Deletion Notices Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** When My Workouts reports that a workout was deleted in Apple Health, erase it from the Raw Archive and the Health Index, for good.

**Architecture:** The phone uploads `deleted/<workout ID>.json`. The ingest function first stores it unchanged as a permanent marker, `archive/deleted/<workout ID>.json`, then deletes the archived workout and its index rows. Every path that could bring the workout back checks the marker.

**Tech Stack:** Python 3.14, boto3, SQLite, moto, AWS CDK

**Spec:** `docs/superpowers/specs/2026-12-29-follow-health-changes-design.md` in the `my-workouts` repo, section "Design: Omni Pilot"

## Global Constraints

- Order on a notice: marker, archived file, index rows. A run cut short is finished by the retry or the daily check.
- A notice is `{"schemaVersion": 1, "workoutId": "<ID>", "deletedAt": "<ISO 8601 with offset>"}`. Only `workoutId` is needed. It has to match `_SAFE_ID` (`workout_file.py`) and the key's file name.
- An invalid notice fails the run and deletes nothing.
- No new table, no `SCHEMA_VERSION` change.
- Delete right only `s3:DeleteObject` on `archive/workouts/*`, never `s3:DeleteObjectVersion`: old versions are the 30-day undo.
- Logs and errors hold no health data. A workout ID may be logged.
- Follow `CLAUDE.md`. Checks: `make test-cloud`, `make test`, `make lint`. Never deploy: the user approves the diff first.

## Review Focus

- The notice arrives before the workout's upload: the late upload is not archived (Task 2).
- The daily check finds old upload versions of an erased workout: it stays erased, and nothing is emailed (Task 2).
- The archive event of a workout that was erased meanwhile: ignored, not a failed run that AWS retries (Task 2).
- A notice whose ID differs from its file name: refused, neither workout is touched (Task 1).
- The run stops between marker and index: the next daily check finishes the erasure (Task 2).

---

### Task 1: A notice erases the workout

**Files:**
- Create: `src/omni_pilot_cloud/deletions.py`, `tests_cloud/test_deletions.py`
- Modify: `src/omni_pilot_cloud/__init__.py`, `store.py`, `indexer.py`, `jobs.py`
- Modify: `tests_cloud/helpers.py`, `infra/tests/test_ingest_stack.py`, `infra/tests/test_data_stack.py`

**Interfaces:**
- Produces:
  - `DELETED_INBOX_PREFIX = "deleted/"`, added to the end of `INBOX_PREFIXES`; `DELETED_PREFIX = "archive/deleted/"`
  - `Store.delete(key: str) -> None` (a missing key is no error)
  - `deletions.erase(store: Store, key: str, version_id: str | None = None) -> str`, the workout ID
  - `deletions.is_deleted(store: Store, workout_id: str) -> bool`
  - `indexer.remove_workout(store: Store, archive_key: str) -> None`; with an unusable index it builds a new one
  - test helper `deletion_notice(workout_id: str) -> tuple[str, bytes]`, key and body

- [ ] **Step 1: Write the failing tests** in `test_deletions.py`, using `watch_file`, `deliver`, `index_rows` and the `store` fixture

```python
def test_a_notice_erases_the_workout(store):
    # upload and deliver workouts "A" and "B", then the notice for "A"
    assert store.get("archive/workouts/A.json") is None
    assert store.get("archive/deleted/A.json").body == body  # the notice, unchanged
    assert [row["workout_id"] for row in index_rows(store)["watch_workouts"]] == ["B"]
    # and no row of "A" in watch_workout_zones, watch_workout_steps, workout_links, unlinked_workouts, indexed_sources

def test_an_erased_strength_workout_gives_its_session_to_the_other_one(store): ...  # workout_links equal those of a rebuild
def test_the_same_notice_twice_changes_nothing(store): ...
def test_an_unknown_workout_gets_a_marker(store): ...

@pytest.mark.parametrize("key, body", [
    ("deleted/A.json", b"no json"), ("deleted/A.json", b"[]"), ("deleted/A.json", b'{"workoutId": 5}'),
    ("deleted/A.json", b'{"workoutId": "B"}'), ("deleted/a b.json", b'{"workoutId": "a b"}'),
])
def test_an_invalid_notice_deletes_nothing(store, key, body):
    # run(s3_event(...)) raises IngestError; A and B stay archived and indexed; archive/deleted/ is empty
```

- [ ] **Step 2: Run** `uv run --group cloud pytest tests_cloud/test_deletions.py`. Expected: FAIL, no module `deletions`.
- [ ] **Step 3: Implement.** `run_file` handles keys under `deleted/` as job `"delete"`, outcome `"deleted"`, logging `workout_id`. `remove_workout` goes through `_update` and `health_index.remove_file`.
- [ ] **Step 4: Update the expected lists** in the infra tests: `deleted/` after `macrofactor/` in the triggers (now 11), `deleted/*` in the phone's `s3:PutObject`.
- [ ] **Step 5: Run** `make test-cloud`. Expected: PASS.
- [ ] **Step 6: Commit** `Erase a workout when the phone reports its deletion`

### Task 2: Nothing brings it back

**Files:**
- Modify: `src/omni_pilot_cloud/archiver.py`, `jobs.py`, `repair.py`
- Test: `tests_cloud/test_deletions.py`

**Interfaces:**
- Consumes: `is_deleted`, `DELETED_PREFIX`, `deletion_notice` from Task 1
- Produces: outcome `"deleted"` in `Archived.outcome`

- [ ] **Step 1: Write the failing tests**

```python
def test_a_late_upload_is_not_archived(store): ...          # notice first, then the upload: outcome "deleted"
def test_a_newer_export_is_not_archived(store): ...         # erased, then a file with a newer exportedAt
def test_an_unreadable_file_that_can_be_read_now_stays_erased(store): ...  # retry_unreadable
def test_the_daily_check_does_not_restore_it(store): ...    # repair(): not archived, count == 0, not_archived == []
def test_a_missed_notice_is_picked_up(store): ...           # notice put without its event, then repair()
def test_a_done_notice_is_not_processed_again(store): ...   # repair() after deliver() logs no "delete" line
def test_an_interrupted_erasure_is_finished(store): ...     # marker only, then repair(): archive and index are clean
def test_a_rebuild_leaves_it_out(store): ...
def test_the_index_event_of_an_erased_workout_is_ignored(store): ...  # run() of the archive key: {"processed": 0}
```

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** `_archive` checks `is_deleted` right after `read_identity`. `run_file` on `archive/workouts/<ID>.json` with a marker calls `remove_workout` and returns `"ignored"`. `_archive_uploads` counts a notice as done only when its marker exists and `archive/workouts/<ID>.json` doesn't, so an interrupted one runs again.
- [ ] **Step 4: Run** `make test-cloud`. Expected: PASS.
- [ ] **Step 5: Commit** `Keep erased workouts out of the archive and the index`

### Task 3: Rights, expiry and documentation

**Files:**
- Modify: `infra/omni_pilot_infra/ingest_stack.py`, `infra/omni_pilot_infra/data_stack.py`, both infra tests
- Modify: `CLAUDE.md`, `CONTEXT.md`, `README.md`

- [ ] **Step 1: Change the tests.** `READABLE` gains `"deleted/*"`. The role gains `"s3:DeleteObject": [objects("archive/workouts/*")]`. `test_nothing_may_delete` becomes `test_only_archived_workouts_may_be_deleted`: that is the only delete action in the stack. `test_lifecycle_rules` gains `{"Status": "Enabled", "Prefix": "deleted/", "ExpirationInDays": 30}`.
- [ ] **Step 2: Run** `uv run --group infra pytest infra/tests`. Expected: FAIL.
- [ ] **Step 3: Implement,** then run it again. Expected: PASS.
- [ ] **Step 4: Documentation.** Every statement that the archive is kept forever or that the function can delete nothing gets its one exception, the deletion notice. `CONTEXT.md` gains the term **Deletion Notice**. `README.md` says how to undo one within 30 days: delete `archive/deleted/<ID>.json`, then the delete marker of `archive/workouts/<ID>.json`, then `make rebuild-index`.
- [ ] **Step 5: Run** `make test-cloud`, `make test` and `make lint`. Expected: PASS.
- [ ] **Step 6: Commit** `Let the ingest function delete archived workouts`
