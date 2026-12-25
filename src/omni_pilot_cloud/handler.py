"""Entry point of the Lambda function: picks the job from the event, and decides if the run failed."""
from __future__ import annotations

import os
from functools import cache
from urllib.parse import unquote_plus

import boto3

from omni_pilot_cloud import TRIGGER_PREFIXES
from omni_pilot_cloud.errors import IngestError
from omni_pilot_cloud.jobs import run_file, run_rebuild
from omni_pilot_cloud.store import Store


def handler(event: dict, context: object) -> dict:
    return run(event, _store())


@cache
def _store() -> Store:
    return Store(boto3.client("s3"), os.environ["BUCKET"])


def run(event: dict, store: Store) -> dict:
    """Do the event's job. Raises IngestError when it, or any of its files, failed."""
    if event.get("command") == "rebuild":
        result = run_rebuild(store)
        return {"workouts": result.workouts, "exports": result.exports, "failed": result.failed}
    objects = _new_objects(event)
    if not objects:
        raise IngestError("unknown event")
    outcomes = [run_file(store, key, version_id).outcome for key, version_id in objects]
    failed = outcomes.count("failed")
    if failed:
        raise IngestError(f"{failed} of {len(outcomes)} files failed, see the log")
    return {"processed": len(outcomes) - outcomes.count("ignored")}


def _new_objects(event: dict) -> list[tuple[str, str | None]]:
    """Return key and version of the objects in an S3 event. Empty for any other event."""
    objects = [record.get("s3", {}).get("object", {}) for record in event.get("Records") or []]
    found = [(unquote_plus(item.get("key", "")), item.get("versionId")) for item in objects]
    return found if all(key.startswith(TRIGGER_PREFIXES) for key, _ in found) else []
