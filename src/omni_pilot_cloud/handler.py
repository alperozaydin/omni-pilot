"""Entry point of the Lambda function: picks the job from the event, logs it, and decides if the run failed.

Every file and command gives one JSON line. File names from the phone hold the activity and the
distance, and error texts of libraries can hold values from a file, so neither is ever logged.
Errors are raised outside of `except` blocks: Lambda logs what a run raises, with any error it came from.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import traceback
from functools import cache
from pathlib import Path
from urllib.parse import unquote_plus

import boto3
from botocore.exceptions import ClientError

from omni_pilot_cloud import ARCHIVE_PREFIX, INBOX_PREFIXES, TRIGGER_PREFIXES
from omni_pilot_cloud.archiver import archive_upload
from omni_pilot_cloud.errors import FieldError, IngestError
from omni_pilot_cloud.indexer import RebuildResult, index_file, rebuild
from omni_pilot_cloud.store import Store

_ID_KEY = re.compile(re.escape(ARCHIVE_PREFIX) + r"[0-9A-Fa-f]{8}(-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}\.json")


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
        elif job == "archive":
            archived = archive_upload(store, key, version_id)
            outcome = archived.outcome
            known |= {"content": archived.content, "workout_id": archived.workout_id}
        else:
            outcome, result = index_file(store, key)
            if result is not None:
                _log_rebuild(result, started)
                if key in result.failed:
                    raise FieldError(result.failed[key])
    except Exception as error:  # noqa: BLE001 - the other files of the event still have to be processed
        outcome = "failed"
        known |= _describe(error)
    _log(job, outcome, started, **known)
    return outcome


def _run_rebuild(store: Store) -> dict:
    started = time.monotonic()
    failure = None
    try:
        result = rebuild(store)
    except Exception as error:  # noqa: BLE001 - its own text must not reach the log
        failure = _describe(error)
    if failure:
        _log("rebuild", "failed", started, **failure)
        raise IngestError(f"the rebuild failed: {failure['error']}")
    _log_rebuild(result, started)
    return {"indexed": result.indexed, "failed": result.failed}


def _log_rebuild(result: RebuildResult, started: float) -> None:
    for archive_key, reason in result.failed.items():
        _log("rebuild", "failed", started, **_loggable(archive_key), error=reason)
    _log("rebuild", "rebuilt", started, indexed=result.indexed, failed=len(result.failed))


def _loggable(archive_key: str) -> dict[str, str]:
    """Name an archived file in the log: by its key when that is a workout ID, else by the key's hash.

    A file that someone copied straight into the archive can still have its name from the phone.
    `make rebuild-index` prints the real key.
    """
    if _ID_KEY.fullmatch(archive_key):
        return {"key": archive_key}
    return {"key_hash": hashlib.sha256(archive_key.encode()).hexdigest()[:8]}


def _describe(error: Exception) -> dict[str, object]:
    """Return what may be logged about an error: our own texts, else only its kind, and the place in our code."""
    if isinstance(error, IngestError):
        text = str(error)
    elif isinstance(error, ClientError):
        text = f"ClientError {error.response.get('Error', {}).get('Code', '')}".strip()
    else:
        text = type(error).__name__
    package = Path(__file__).parent.name
    frames = traceback.extract_tb(error.__traceback__)
    at = [f"{Path(frame.filename).name}:{frame.lineno}" for frame in frames if package in Path(frame.filename).parts]
    return {"error": text, "at": at}


def _log(job: str, outcome: str, started: float, **known: object) -> None:
    line = {"job": job, "outcome": outcome, "duration_ms": round((time.monotonic() - started) * 1000), **known}
    print(json.dumps({key: value for key, value in line.items() if value is not None}, ensure_ascii=False))
