"""Entry point of the Lambda function: picks the job from the event, logs it, and decides if the run failed.

Every file and command gives one JSON line. File names from the phone hold the activity and the
distance, and error texts of libraries can hold values from a file, so neither is ever logged. Nor are
the names of columns and sheets that only a file has.
Errors are raised outside of `except` blocks: Lambda logs what a run raises, with any error it came from.
"""
from __future__ import annotations

import hashlib
import os
import re
import time
from functools import cache
from urllib.parse import unquote_plus

import boto3

from omni_pilot_cloud import ALIASES_KEY, ARCHIVE_PREFIX, EXPORTS_PREFIX, INBOX_PREFIXES, TRIGGER_PREFIXES
from omni_pilot_cloud.archiver import archive_upload
from omni_pilot_cloud.errors import FieldError, IngestError
from omni_pilot_cloud.indexer import RebuildResult, index_file, rebuild
from omni_pilot_cloud.logs import describe, write_line
from omni_pilot_cloud.store import Store

_ID_KEY = re.compile(re.escape(ARCHIVE_PREFIX) + r"[0-9A-Fa-f]{8}(-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}\.json")
_EXPORT_KEY = re.compile(re.escape(EXPORTS_PREFIX) + r"\d{4}-\d\d-\d\d_\d{4}-\d\d-\d\d_[0-9a-f]{8}\.xlsx", re.ASCII)


def handler(event: dict, context: object) -> dict:
    return run(event, _store())


@cache
def _store() -> Store:
    return Store(boto3.client("s3"), os.environ["BUCKET"])


def run(event: dict, store: Store) -> dict:
    """Do the event's job. Raises IngestError when it, or any of its files, failed."""
    if event.get("command") == "rebuild":
        return _run_rebuild(store)
    objects = _new_objects(event)
    if not objects:
        raise IngestError("unknown event")
    outcomes = [_run_file(store, key, version_id) for key, version_id in objects]
    failed = outcomes.count("failed")
    if failed:
        raise IngestError(f"{failed} of {len(outcomes)} files failed, see the log")
    return {"processed": len(outcomes) - outcomes.count("ignored")}


def _new_objects(event: dict) -> list[tuple[str, str | None]]:
    """Return key and version of the objects in an S3 event. Empty for any other event."""
    objects = [record.get("s3", {}).get("object", {}) for record in event.get("Records") or []]
    found = [(unquote_plus(item.get("key", "")), item.get("versionId")) for item in objects]
    return found if all(key.startswith(TRIGGER_PREFIXES) for key, _ in found) else []


def _run_file(store: Store, key: str, version_id: str | None) -> str:
    """Archive or index one file. Logs and returns the outcome, and raises nothing."""
    started = time.monotonic()
    if key.startswith(INBOX_PREFIXES):
        job, known = "archive", {"folder": key.rpartition("/")[0]}
    else:
        job, known = "index", _loggable(key)
    try:
        if key.endswith(("/", "/.check")):  # a folder made in the console, or the phone's connection check
            outcome = "ignored"
        elif key.startswith(ALIASES_KEY) and key != ALIASES_KEY:  # S3 only knows how a key begins
            outcome = "ignored"
        elif job == "archive":
            archived = archive_upload(store, key, version_id)
            outcome = archived.outcome
            known |= {"content": archived.content, "workout_id": archived.workout_id, "export": archived.export_key}
        else:
            indexed = index_file(store, key)
            outcome = indexed.outcome
            # Missing columns have our names. Unknown ones have the file's, so they are only counted.
            known |= {"missing_columns": indexed.missing or None, "unknown_columns": indexed.unknown or None}
            if indexed.rebuilt is not None:
                _log_rebuild(indexed.rebuilt, started)
                if key in indexed.rebuilt.failed:
                    raise FieldError(indexed.rebuilt.failed[key])
    except Exception as error:  # noqa: BLE001 - the other files of the event still have to be processed
        outcome = "failed"
        known |= describe(error)
    _log(job, outcome, started, **known)
    return outcome


def _run_rebuild(store: Store) -> dict:
    started = time.monotonic()
    failure = None
    try:
        result = rebuild(store)
    except Exception as error:  # noqa: BLE001 - its own text must not reach the log
        failure = describe(error)
    if failure:
        _log("rebuild", "failed", started, **failure)
        raise IngestError(f"the rebuild failed: {failure['error']}")
    _log_rebuild(result, started)
    return {"workouts": result.workouts, "exports": result.exports, "failed": result.failed}


def _log_rebuild(result: RebuildResult, started: float) -> None:
    for archive_key, reason in result.failed.items():
        _log("rebuild", "failed", started, **_loggable(archive_key), error=reason)
    _log("rebuild", "rebuilt", started, workouts=result.workouts, exports=result.exports, failed=len(result.failed))


def _loggable(archive_key: str) -> dict[str, str]:
    """Name an archived file in the log: by its key when that is a workout ID, has the form of an export's name or is
    the alias file's, else by the key's hash.

    A file that someone copied straight into the archive can still have its name from the phone.
    `make rebuild-index` prints the real key.
    """
    if archive_key == ALIASES_KEY or _ID_KEY.fullmatch(archive_key) or _EXPORT_KEY.fullmatch(archive_key):
        return {"key": archive_key}
    return {"key_hash": hashlib.sha256(archive_key.encode()).hexdigest()[:8]}


def _log(job: str, outcome: str, started: float, **known: object) -> None:
    write_line(job=job, outcome=outcome, duration_ms=round((time.monotonic() - started) * 1000), **known)
