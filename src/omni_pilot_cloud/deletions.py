"""Deletion Notices: the phone names a workout that was deleted in Apple Health, and its archived file goes.

The notice itself is kept in the archive as a marker. No other code deletes from the archive, and none archives or
indexes a workout that has a marker.
"""
from __future__ import annotations

import json

from omni_pilot_cloud import ARCHIVE_PREFIX, DELETED_INBOX_PREFIX, DELETED_PREFIX
from omni_pilot_cloud.errors import FieldError, IngestError, WriteConflict
from omni_pilot_cloud.store import Store
from omni_pilot_cloud.workout_file import SAFE_ID


def erase(store: Store, key: str, version_id: str | None = None) -> str:
    """Keep the uploaded notice as a marker, then delete the workout's archived file. Returns the workout's ID.

    The marker comes first, so nothing can archive the workout again in between. The index still has its rows
    afterwards. S3 keeps the deleted file as an old version for 30 days.
    """
    notice = store.get(key, version_id)
    if notice is None:
        raise IngestError("the deletion notice no longer exists")
    workout_id = _workout_id(notice.body)
    if key != f"{DELETED_INBOX_PREFIX}{workout_id}.json":
        raise FieldError("workoutId doesn't match the notice's file name")
    try:
        store.put(_marker(workout_id), notice.body, if_absent=True)
    except WriteConflict:
        if not is_deleted(store, workout_id):  # S3 also refuses while another write is under way, which can fail
            raise
    archive_key = f"{ARCHIVE_PREFIX}{workout_id}.json"
    if store.head(archive_key) is not None:  # or S3 would add another delete marker with every repeated notice
        store.delete(archive_key)
    return workout_id


def is_deleted(store: Store, workout_id: str) -> bool:
    """Whether a Deletion Notice for this workout has arrived."""
    return store.head(_marker(workout_id)) is not None


def _marker(workout_id: str) -> str:
    return f"{DELETED_PREFIX}{workout_id}.json"


def _workout_id(body: bytes) -> str:
    try:
        notice = json.loads(body)
    except (ValueError, RecursionError):
        raise FieldError("the deletion notice is not JSON") from None
    workout_id = notice.get("workoutId") if isinstance(notice, dict) else None
    if not isinstance(workout_id, str) or not SAFE_ID.fullmatch(workout_id):
        raise FieldError("workoutId is missing or can't be a file name")
    return workout_id
