"""Runs one file, a rebuild of the Health Index or the lookup step, and logs it: for an event of S3, a command and the
Ingest Check. The check runs the lookup step once, after its repair.

Every file, rebuild and lookup step gives one JSON line. File names from the phone hold the activity and the
distance, and error texts of libraries can hold values from a file, so neither is ever logged. Nor are
the names of columns and sheets that only a file has.
Errors are raised outside of `except` blocks: Lambda logs what a run raises, with any error it came from.
"""
from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass, field
from typing import NamedTuple

from omni_pilot_cloud import (
    ARCHIVE_PREFIX,
    DELETED_INBOX_PREFIX,
    EXPORTS_PREFIX,
    IN_PLACE,
    INBOX_PREFIXES,
    MAPPINGS_KEY,
    RECIPES_KEY,
)
from omni_pilot_cloud.archiver import archive_upload
from omni_pilot_cloud.deletions import erase, is_deleted
from omni_pilot_cloud.errors import FieldError, IngestError
from omni_pilot_cloud.food_lookup import WRITTEN_BY_US, LookedUp, Lookups, look_up_foods
from omni_pilot_cloud.indexer import RebuildResult, index_file, rebuild, refresh_catalog, remove_workout
from omni_pilot_cloud.logs import describe, write_line
from omni_pilot_cloud.store import Store

_ID_KEY = re.compile(re.escape(ARCHIVE_PREFIX) + r"[0-9A-Fa-f]{8}(-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}\.json")
_EXPORT_KEY = re.compile(re.escape(EXPORTS_PREFIX) + r"\d{4}-\d\d-\d\d_\d{4}-\d\d-\d\d_[0-9a-f]{8}\.xlsx", re.ASCII)


@dataclass(frozen=True)
class FileRun:
    outcome: str
    failed: dict[str, str] = field(default_factory=dict)
    """Key -> reason that is safe to log. Also of other files, when the run rebuilt the index."""


class LookupRun(NamedTuple):
    reason: str | None  # why the run of an event has to fail, so that AWS tries again
    found: LookedUp | None  # None when the step crashed before it had a result
    error: str | None  # why it crashed, also when only the Food Catalog couldn't be updated. Safe to log


class RebuildFailed(IngestError):
    def __init__(self, reason: str):
        super().__init__(f"the rebuild failed: {reason}")
        self.reason = reason


def is_no_file(key: str) -> bool:
    """Whether it is a folder made in the console, or the phone's connection check."""
    return key.endswith(("/", "/.check"))


def run_file(store: Store, key: str, version_id: str | None = None) -> FileRun:
    """Archive or index one file, or erase the workout that a Deletion Notice names. Logs and returns the outcome, and
    raises nothing."""
    started = time.monotonic()
    failed: dict[str, str] = {}
    if key.startswith(INBOX_PREFIXES):
        job = "delete" if key.startswith(DELETED_INBOX_PREFIX) else "archive"
        known = {"folder": key.rpartition("/")[0]}
    else:
        job, known = "index", safe_name(key)
    try:
        if is_no_file(key):
            outcome = "ignored"
        elif key.startswith(IN_PLACE) and key not in IN_PLACE:  # S3 only knows how a key begins
            outcome = "ignored"
        elif job == "delete":
            workout_id = erase(store, key, version_id)
            known |= {"workout_id": workout_id}
            remove_workout(store, f"{ARCHIVE_PREFIX}{workout_id}.json")
            outcome = "deleted"
        elif job == "archive":
            archived = archive_upload(store, key, version_id)
            outcome = archived.outcome
            known |= {"content": archived.content, "workout_id": archived.workout_id, "export": archived.export_key}
        elif _is_erased(store, key):  # after its file was archived, and before the event for that arrived
            remove_workout(store, key)
            outcome = "ignored"
        else:
            indexed = index_file(store, key)
            outcome = indexed.outcome
            # Missing columns have our names. Unknown ones have the file's, so they are only counted.
            known |= {"missing_columns": indexed.missing or None, "unknown_columns": indexed.unknown or None}
            if indexed.rebuilt is not None:
                _log_rebuild(indexed.rebuilt, started)
                failed |= indexed.rebuilt.failed
                if key in failed:
                    raise FieldError(failed[key])
    except Exception as error:  # noqa: BLE001 - the other files still have to be processed
        outcome = "failed"
        found = describe(error)
        failed[key] = str(found["error"])
        known |= found
    log(job, outcome, started, **known)
    return FileRun(outcome, failed)


def _is_erased(store: Store, key: str) -> bool:
    return key.startswith(ARCHIVE_PREFIX) and is_deleted(store, key.removeprefix(ARCHIVE_PREFIX).removesuffix(".json"))


def run_rebuild(store: Store) -> RebuildResult:
    """Build the index again from every archived file. Raises RebuildFailed."""
    started = time.monotonic()
    failure = None
    try:
        result = rebuild(store)
    except Exception as error:  # noqa: BLE001 - its own text must not reach the log
        failure = describe(error)
    if failure:
        log("rebuild", "failed", started, **failure)
        raise RebuildFailed(str(failure["error"]))
    _log_rebuild(result, started)
    return result


def starts_lookups(store: Store, key: str, version_id: str | None) -> bool:
    """Whether this new file may bring foods to look up: an export, the recipes, or lookup texts from a person.

    The mappings that the lookup step wrote itself start no other one. That is read from the event's own version,
    because the file may have changed again since. When it can't be read, one step too many does no harm.
    """
    if key != MAPPINGS_KEY:
        return key.startswith(EXPORTS_PREFIX) or key == RECIPES_KEY
    try:
        written = store.head(key, version_id)
    except Exception:  # noqa: BLE001 - see above
        return True
    return written is None or not WRITTEN_BY_US.items() <= written.metadata.items()


def run_lookups(store: Store, lookups: Lookups) -> LookupRun:
    """Run the lookup step and bring the Food Catalog up to date. Logs one line, and raises nothing.

    A broken food file is no reason to fail the run of an event: a retry wouldn't help.
    """
    started = time.monotonic()
    found = failure = None
    try:
        found = look_up_foods(store, lookups.keys(), lookups.gemini_model)
    except Exception as error:  # noqa: BLE001 - its own text must not reach the log
        failure = describe(error)
    try:
        refresh_catalog(store)  # after a failure too: the database may have been saved before it
    except Exception as error:  # noqa: BLE001 - the same
        failure = failure or describe(error)

    known: dict[str, object] = {}
    if found is not None:
        known = {**found.counts, "failed": found.failed or None, "stopped": found.stopped, "error": found.broken}
    reason = None
    if found is not None and found.failed:
        reason = f"{found.failed} lookups failed"
    elif failure is not None:
        reason = f"the lookups failed: {failure['error']}"
    if reason is not None:
        outcome = "failed"
    elif found.broken is not None:
        outcome = "stopped"
    else:
        outcome = "saved" if found.saved else "unchanged"
    log("lookup", outcome, started, **known | (failure or {}))
    return LookupRun(reason, found, str(failure["error"]) if failure else None)


def _log_rebuild(result: RebuildResult, started: float) -> None:
    for archive_key, reason in result.failed.items():
        log("rebuild", "failed", started, **safe_name(archive_key), error=reason)
    log("rebuild", "rebuilt", started, workouts=result.workouts, exports=result.exports, failed=len(result.failed))


def safe_name(archive_key: str) -> dict[str, str]:
    """Name an archived file in a log or an email: by its key when that is a workout ID, has the form of an export's
    name or is one of the user's own files or a food file, else by the key's hash.

    A file that someone copied straight into the archive can still have its name from the phone.
    `make rebuild-index` prints the real key.
    """
    if archive_key in IN_PLACE or _ID_KEY.fullmatch(archive_key) or _EXPORT_KEY.fullmatch(archive_key):
        return {"key": archive_key}
    return {"key_hash": hashlib.sha256(archive_key.encode()).hexdigest()[:8]}


def log(job: str, outcome: str, started: float, **known: object) -> None:
    write_line(job=job, outcome=outcome, duration_ms=round((time.monotonic() - started) * 1000), **known)
