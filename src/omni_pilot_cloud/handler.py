"""Entry point of the Lambda function: picks the job from the event, and decides if the run failed."""
from __future__ import annotations

import os
import time
from collections import Counter
from datetime import UTC, datetime
from functools import cache
from urllib.parse import unquote_plus

import boto3

from omni_pilot_cloud import TRIGGER_PREFIXES
from omni_pilot_cloud.errors import IngestError
from omni_pilot_cloud.ingest_check import Topic, check
from omni_pilot_cloud.jobs import log, run_file, run_rebuild
from omni_pilot_cloud.logs import describe
from omni_pilot_cloud.store import Store


def handler(event: dict, context: object) -> dict:
    return run(event, _store())


@cache
def _store() -> Store:
    return Store(boto3.client("s3"), os.environ["BUCKET"])


@cache
def _topic() -> Topic:
    return Topic(boto3.client("sns"), os.environ["TOPIC_ARN"])


def run(event: dict, store: Store, topic: Topic | None = None, now: datetime | None = None) -> dict:
    """Do the event's job. Raises IngestError when it, or any of its files, failed.

    Only the check uses `topic` and `now`: by default the one of the function's settings, and the current time.
    """
    if event.get("command") == "check":
        return _run_check(store, topic, now or datetime.now(UTC))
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


def _run_check(store: Store, topic: Topic | None, now: datetime) -> dict:
    """The "finished" line comes last, and only when all went well: an alarm goes off when it is missing."""
    started = time.monotonic()
    failure = None
    try:
        checked = check(store, topic or _topic(), now)
    except Exception as error:  # noqa: BLE001 - its own text must not reach the log
        failure = describe(error)
    if failure:
        log("check", "failed", started, **failure)
        raise IngestError(f"the check failed: {failure['error']}")
    log("check", "finished", started, repaired=checked.repaired, open=Counter(one.kind for one in checked.problems),
        emailed=checked.emailed)
    return {"repaired": checked.repaired, "emailed": checked.emailed,
            "problems": [{"text": one.text, "advice": one.advice} for one in checked.problems]}


def _new_objects(event: dict) -> list[tuple[str, str | None]]:
    """Return key and version of the objects in an S3 event. Empty for any other event."""
    objects = [record.get("s3", {}).get("object", {}) for record in event.get("Records") or []]
    found = [(unquote_plus(item.get("key", "")), item.get("versionId")) for item in objects]
    return found if all(key.startswith(TRIGGER_PREFIXES) for key, _ in found) else []
