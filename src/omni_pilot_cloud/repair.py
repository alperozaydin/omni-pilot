"""The first part of the Ingest Check: process every file that is missing in the Raw Archive or the Health Index.

It runs the Archiver's and the Indexer's own code. S3's ETag is the same for the same bytes, wherever they are, so most
files need no download. One whose ETag isn't found is simply processed again, which does no harm.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from omni_pilot_cloud import (
    ARCHIVE_PREFIX,
    DELETED_INBOX_PREFIX,
    DELETED_PREFIX,
    EXPORT_INBOX_PREFIX,
    EXPORTS_PREFIX,
    IN_PLACE,
    INBOX_PREFIXES,
    UNREADABLE_PREFIX,
)
from omni_pilot_cloud.archiver import retry_unreadable
from omni_pilot_cloud.days import today_in_berlin
from omni_pilot_cloud.indexer import reading
from omni_pilot_cloud.jobs import RebuildFailed, is_no_file, log, run_file, run_rebuild
from omni_pilot_cloud.logs import describe
from omni_pilot_cloud.store import Store, StoredFile, StoredVersion

INBOX_DAYS = 60  # older uploads are left alone
_MOST_ONE_BY_ONE = 20  # with more missing files, a rebuild is faster

# How long the bucket keeps files (infra/omni_pilot_infra/data_stack.py).
_KEPT_IN_INBOX = timedelta(days=30)  # but nothing expires under macrofactor/
_KEPT_WHEN_REPLACED = timedelta(days=30)


@dataclass(frozen=True)
class FailedFile:
    key: str
    reason: str  # safe to log
    uploaded_at: datetime
    version_id: str | None = None  # of an upload
    gone_on: date | None = None  # when S3 deletes the last copy of an upload


@dataclass(frozen=True)
class Repaired:
    count: int  # files that are in the index now and were not before
    not_archived: list[FailedFile]
    not_indexed: list[FailedFile]  # may have the user's own files and food files
    unreadable: list[StoredFile]
    index_error: str | None  # why the index couldn't be built


def repair(store: Store, today: date) -> Repaired:
    """Process what is missing. One file that fails stops no other. Only an S3 error while looking is raised."""
    not_archived = _archive_uploads(store, today)
    unreadable = _retry_unreadable(store)

    archived = {file.key: file for file in _archived_files(store)}
    held = _held(store)
    failed, index_error = _index_missing(store, archived, held)
    now_held = _held(store) or {}
    return Repaired(
        count=sum(etag is not None and (held or {}).get(key) != etag for key, etag in now_held.items()),
        not_archived=not_archived,
        not_indexed=[FailedFile(key, failed[key], file.uploaded_at) for key, file in archived.items()
                     if key in failed and now_held.get(key) != file.etag],
        unreadable=unreadable,
        index_error=index_error,
    )


def _archive_uploads(store: Store, today: date) -> list[FailedFile]:
    """Run the Archiver for every upload, also overwritten and deleted ones, whose content isn't archived yet, and
    then every Deletion Notice whose workout isn't erased yet."""
    known = {file.etag for prefix in (ARCHIVE_PREFIX, EXPORTS_PREFIX, UNREADABLE_PREFIX)
             for file in store.list_files(prefix)}
    erased = _erased_by(store)
    failed = []
    for prefix in INBOX_PREFIXES:
        for upload in store.list_versions(prefix):
            age = today - today_in_berlin(upload.uploaded_at)
            if is_no_file(upload.key) or upload.etag in known or upload.key in erased or age.days > INBOX_DAYS:
                continue
            run = run_file(store, upload.key, upload.version_id)
            if run.failed:
                failed.append(FailedFile(upload.key, run.failed[upload.key], upload.uploaded_at, upload.version_id,
                                         _gone_on(upload)))
            else:
                known.add(upload.etag)
    return failed


def _erased_by(store: Store) -> set[str]:
    """The keys of the Deletion Notices with nothing left to do in the archive. One whose archived file is still there
    was interrupted. Rows left in the index are found like those of any file that is gone."""
    archived = set(store.list_keys(ARCHIVE_PREFIX))
    names = [marker.removeprefix(DELETED_PREFIX) for marker in store.list_keys(DELETED_PREFIX)]
    return {DELETED_INBOX_PREFIX + name for name in names if ARCHIVE_PREFIX + name not in archived}


def _gone_on(upload: StoredVersion) -> date | None:
    if upload.replaced_at is not None:
        return today_in_berlin(upload.replaced_at) + _KEPT_WHEN_REPLACED
    if upload.key.startswith(EXPORT_INBOX_PREFIX):
        return None
    return today_in_berlin(upload.uploaded_at) + _KEPT_IN_INBOX + _KEPT_WHEN_REPLACED


def _retry_unreadable(store: Store) -> list[StoredFile]:
    """Archive what a fix of our code made readable. Returns the files that still can't be read."""
    unreadable = []
    for file in store.list_files(UNREADABLE_PREFIX):
        started = time.monotonic()
        folder = UNREADABLE_PREFIX.rstrip("/")
        try:
            archived = retry_unreadable(store, file.key)
        except Exception as error:  # noqa: BLE001 - the other files still have to be processed
            log("archive", "failed", started, folder=folder, **describe(error))
            unreadable.append(file)
            continue
        if archived.outcome == "unreadable":
            unreadable.append(file)
        elif archived.outcome == "archived":
            log("archive", "archived", started, folder=folder, content=archived.content,
                workout_id=archived.workout_id, export=archived.export_key)
    return unreadable


def _archived_files(store: Store) -> list[StoredFile]:
    """The Raw Archive, the user's own files and the food files: everything the index has to hold."""
    files = [*store.list_files(ARCHIVE_PREFIX), *store.list_files(EXPORTS_PREFIX)]
    own = [file for name in IN_PLACE for file in store.list_files(name) if file.key == name]
    return [file for file in files + own if not is_no_file(file.key)]


def _held(store: Store) -> dict[str, str | None] | None:
    """The ETag of every file the index holds. None without a usable index.

    A broken config file or food file is there without an ETag: the index doesn't hold it, but has to notice when it is
    deleted.
    """
    with reading(store) as connection:
        if connection is None:
            return None
        return dict(connection.execute(
            "SELECT source_key, etag FROM indexed_sources UNION ALL "
            "SELECT source_key, NULL FROM config_files WHERE state = 'invalid' UNION ALL "
            "SELECT source_key, NULL FROM food_files WHERE state = 'invalid'"))


def _index_missing(
    store: Store, archived: dict[str, StoredFile], held: dict[str, str | None] | None
) -> tuple[dict[str, str], str | None]:
    """Returns the reasons by key, and why the index couldn't be built."""
    failed: dict[str, str] = {}
    missing = [key for key, file in archived.items() if held is None or held.get(key) != file.etag]
    if held is None or held.keys() - archived.keys() or len(missing) > _MOST_ONE_BY_ONE:
        try:
            return run_rebuild(store).failed, None
        except RebuildFailed as error:
            return failed, error.reason
    for key in missing:
        failed |= run_file(store, key).failed
    return failed, None
