"""Upload Inbox to Raw Archive: keep every file unchanged, of a Watch Workout only the newest export."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import quote

from omni_pilot_cloud import ARCHIVE_PREFIX, EXPORT_INBOX_PREFIX, UNREADABLE_PREFIX
from omni_pilot_cloud.deletions import is_deleted
from omni_pilot_cloud.errors import IngestError, UnreadableFile, WriteConflict
from omni_pilot_cloud.export_file import read_export_file
from omni_pilot_cloud.store import Store
from omni_pilot_cloud.workout_file import read_identity

MAX_ATTEMPTS = 4  # the first try and up to three new ones after a conflict

_EXPORTED_AT = "exported-at"
_EXPORT_SUFFIX = ".xlsx"  # of an export under archive/unreadable/; a Watch Workout has .json
_LONG_AGO = datetime.min.replace(tzinfo=UTC)


@dataclass(frozen=True)
class Archived:
    outcome: Literal["archived", "not_newer", "already_archived", "unreadable", "deleted"]
    content: str  # the start of the file's SHA-256, to name it in the log
    workout_id: str | None
    export_key: str | None = None


def archive_upload(store: Store, key: str, version_id: str | None = None) -> Archived:
    """Copy one uploaded file to the Raw Archive, unless the same or a newer copy is there or the workout was deleted
    in Apple Health."""
    uploaded = store.get(key, version_id)
    if uploaded is None:
        raise IngestError("the uploaded file no longer exists")
    is_export = key.startswith(EXPORT_INBOX_PREFIX)
    archived = _archive(store, uploaded.body, is_export)
    if archived.outcome == "unreadable":
        digest = hashlib.sha256(uploaded.body).hexdigest()
        _keep_unreadable(store, key, uploaded.body, f"{digest}{_EXPORT_SUFFIX if is_export else '.json'}")
    return archived


def retry_unreadable(store: Store, key: str) -> Archived:
    """Archive a file under archive/unreadable/ if it can be read now. Its copy there stays.

    The outcome is "unreadable" when nothing has changed.
    """
    kept = store.get(key)
    if kept is None:
        raise IngestError("the unreadable file no longer exists")
    return _archive(store, kept.body, key.endswith(_EXPORT_SUFFIX))


def _archive(store: Store, body: bytes, is_export: bool) -> Archived:
    """Write nothing when the file can't be read."""
    digest = hashlib.sha256(body).hexdigest()
    try:
        if is_export:
            return _archive_export(store, read_export_file(body).key, body, digest)
        identity = read_identity(body)
    except UnreadableFile:
        return Archived("unreadable", digest[:8], None)
    if is_deleted(store, identity.workout_id):
        return Archived("deleted", digest[:8], identity.workout_id)

    archive_key = f"{ARCHIVE_PREFIX}{identity.workout_id}.json"
    metadata = {_EXPORTED_AT: identity.exported_at.isoformat()}
    for attempt in range(1, MAX_ATTEMPTS + 1):
        etag, archived_at = _look(store, archive_key)
        if etag is not None and archived_at >= identity.exported_at:
            return Archived("not_newer", digest[:8], identity.workout_id)
        try:
            store.put(archive_key, body, if_match=etag, if_absent=etag is None, metadata=metadata)
        except WriteConflict:
            if attempt == MAX_ATTEMPTS:
                raise
        else:
            break
    return Archived("archived", digest[:8], identity.workout_id)


def _archive_export(store: Store, export_key: str, body: bytes, digest: str) -> Archived:
    """Keep the export under the app's name for it, which holds a hash: under the same name is the same file."""
    try:
        store.put(export_key, body, if_absent=True)
    except WriteConflict:
        return Archived("already_archived", digest[:8], None, export_key)
    return Archived("archived", digest[:8], None, export_key)


def _look(store: Store, archive_key: str) -> tuple[str | None, datetime]:
    """Return the archived copy's ETag (None without a copy) and when it was exported."""
    head = store.head(archive_key)
    if head is None:
        return None, _LONG_AGO
    try:
        return head.etag, datetime.fromisoformat(head.metadata[_EXPORTED_AT]).astimezone(UTC)
    except (KeyError, ValueError):
        pass  # not written by this function: the file itself says when it was exported
    archived = store.get(archive_key)
    if archived is None:
        return None, _LONG_AGO
    try:
        return archived.etag, read_identity(archived.body).exported_at
    except UnreadableFile:
        return archived.etag, _LONG_AGO


def _keep_unreadable(store: Store, key: str, body: bytes, name: str) -> None:
    try:
        store.put(f"{UNREADABLE_PREFIX}{name}", body, if_absent=True, metadata={"source-key": quote(key, safe="/")})
    except WriteConflict:
        pass  # the same file is already there
