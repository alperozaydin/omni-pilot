"""Entry point of the Lambda function: picks the job from the event, starts the lookup step after new files that may
bring foods, and decides if the run failed. The Ingest Check and the analysis run a lookup step of their own."""
from __future__ import annotations

import logging
import os
import time
from collections import Counter
from datetime import UTC, date, datetime
from functools import cache
from urllib.parse import unquote_plus

import boto3

from omni_pilot_cloud import GEMINI_MODEL_SETTING, MICRONUTRIENTS_SETTING, TRIGGER_PREFIXES
from omni_pilot_cloud.analyze_job import Answer, analyze
from omni_pilot_cloud.errors import IngestError
from omni_pilot_cloud.food_lookup import Lookups
from omni_pilot_cloud.ingest_check import Topic, check
from omni_pilot_cloud.jobs import log, run_file, run_lookups, run_rebuild, starts_lookups
from omni_pilot_cloud.logs import describe
from omni_pilot_cloud.store import Store


def handler(event: dict, context: object) -> dict:
    logging.disable(logging.CRITICAL)  # the app and urllib3 log lookup texts and URLs. Our own lines are printed.
    switched_on = os.environ.get(MICRONUTRIENTS_SETTING) == "on"
    return run(event, _store(), lookups=_lookups() if switched_on else None)


@cache
def _store() -> Store:
    return Store(boto3.client("s3"), os.environ["BUCKET"])


@cache
def _topic() -> Topic:
    return Topic(boto3.client("sns"), os.environ["TOPIC_ARN"])


@cache
def _lookups() -> Lookups:
    return Lookups(boto3.client("ssm"), os.environ[GEMINI_MODEL_SETTING])


def run(event: dict, store: Store, topic: Topic | None = None, now: datetime | None = None,
        lookups: Lookups | None = None) -> dict:
    """Do the event's job. Raises IngestError when it, any of its files or any lookup failed. For the check and the
    analysis, failed lookups are part of the result.

    Only the check uses `topic` and `now`: by default the one of the function's settings, and the current time.
    Without `lookups`, the switch is off and no food is looked up.
    """
    if event.get("command") == "check":
        return _run_check(store, topic, now or datetime.now(UTC), lookups)
    if event.get("command") == "rebuild":
        result = run_rebuild(store)
        return {"workouts": result.workouts, "exports": result.exports, "failed": result.failed}
    if event.get("command") == "analyze":
        return _run_analysis(event, store, lookups)
    objects = _new_objects(event)
    if not objects:
        raise IngestError("unknown event")
    outcomes = [run_file(store, key, version_id).outcome for key, version_id in objects]
    failed = outcomes.count("failed")
    failures = [f"{failed} of {len(outcomes)} files failed"] if failed else []
    # Once, after all files are in the index: with USDA down, a step per file could take longer than the function may.
    if lookups is not None and any(outcome not in ("failed", "ignored") and starts_lookups(store, key, version_id)
                                   for (key, version_id), outcome in zip(objects, outcomes)):
        reason = run_lookups(store, lookups).reason
        failures += [reason] if reason else []
    if failures:
        raise IngestError(f"{' and '.join(failures)}, see the log")
    return {"processed": len(outcomes) - outcomes.count("ignored")}


def _run_check(store: Store, topic: Topic | None, now: datetime, lookups: Lookups | None) -> dict:
    """The "finished" line comes last, and only when all went well: an alarm goes off when it is missing."""
    started = time.monotonic()
    failure = None
    try:
        checked = check(store, topic or _topic(), now, lookups)
    except Exception as error:  # noqa: BLE001 - its own text must not reach the log
        failure = describe(error)
    if failure:
        log("check", "failed", started, **failure)
        raise IngestError(f"the check failed: {failure['error']}")
    log("check", "finished", started, repaired=checked.repaired, open=Counter(one.kind for one in checked.problems),
        emailed=checked.emailed)
    return {"repaired": checked.repaired, "emailed": checked.emailed,
            "problems": [{"text": one.text, "advice": one.advice} for one in checked.problems]}


def _run_analysis(event: dict, store: Store, lookups: Lookups | None) -> Answer:
    """The event has the last day and, for named days, the first one. A refusal is an answer, no error."""
    started = time.monotonic()
    failure = None
    try:
        first = event["first"] and date.fromisoformat(event["first"])
        answer, reason = analyze(store, lookups, first, date.fromisoformat(event["last"]))
    except Exception as error:  # noqa: BLE001 - its own text must not reach the log
        failure = describe(error)
    if failure:
        log("analyze", "failed", started, **failure)
        raise IngestError(f"the analysis failed: {failure['error']}")
    analysis = answer["analysis"]
    if analysis is None:
        log("analyze", "refused", started, reason=reason)
    else:
        log("analyze", "shown", started, not_counted=len(analysis["periods"][-1]["not_counted"]) or None)
    return answer


def _new_objects(event: dict) -> list[tuple[str, str | None]]:
    """Return key and version of the objects in an S3 event. Empty for any other event."""
    objects = [record.get("s3", {}).get("object", {}) for record in event.get("Records") or []]
    found = [(unquote_plus(item.get("key", "")), item.get("versionId")) for item in objects]
    return found if all(key.startswith(TRIGGER_PREFIXES) for key, _ in found) else []
