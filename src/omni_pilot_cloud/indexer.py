"""Raw Archive, the user's own files and the food files to Health Index: one file at a time, or all of them again.
After the lookup step, only the Food Catalog.

The index is one object in S3. It is read, changed in a temporary folder and written back only
if nothing else has written it since. Otherwise the job starts again from the new index.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal, NamedTuple

from omni_pilot_cloud import (
    ALIASES_KEY,
    ARCHIVE_PREFIX,
    CONFIG_KEYS,
    DELETED_PREFIX,
    EXPORTS_PREFIX,
    FOOD_FILES,
    INDEX_KEY,
    USER_FILES,
    export_index,
    health_index,
)
from omni_pilot_cloud.aliases import read_aliases, replace_aliases
from omni_pilot_cloud.archiver import MAX_ATTEMPTS
from omni_pilot_cloud.config_files import read_config, refuse_config, replace_config
from omni_pilot_cloud.errors import FieldError, IngestError, UnreadableFile, WriteConflict
from omni_pilot_cloud.export_file import Export, read_export_file
from omni_pilot_cloud.food_catalog import read_food_files, update_catalog
from omni_pilot_cloud.store import Store, StoredObject
from omni_pilot_cloud.workout_file import read_workout


@dataclass(frozen=True)
class RebuildResult:
    workouts: int
    exports: int
    failed: dict[str, str]  # archive key -> reason, safe to log


class Indexed(NamedTuple):
    outcome: Literal["indexed", "unchanged", "rebuilt"]
    rebuilt: RebuildResult | None = None
    missing: tuple[str, ...] = ()  # known columns this export lacks, as "Food Log: Protein (g)"
    unknown: int = 0  # unknown columns and sheets of this export


def index_file(store: Store, archive_key: str) -> Indexed:
    """Bring one archived file into the index. Without a usable index, build it from all files.

    When a Watch Workout can't be indexed, rows of an older export of it are removed before the error is
    raised: the index answers only from what is archived now, as after a rebuild. The same goes for the user's own
    files. A MacroFactor export can't be taken out of the merged tables, so one that comes back with other content
    rebuilds the index.

    A food file and a new export bring the whole Food Catalog up to date. A broken food file fails only the run of a
    food file, whichever of them is broken, and leaves the catalog as it was.
    """

    def change(stored: StoredObject | None, path: Path):
        archived = store.get(archive_key)  # after the index, so a newer copy can't be overwritten by an older one
        if archived is None:
            raise IngestError("the file is not in the archive")
        connection = _open(stored, path)
        if connection is None:
            return True, Indexed("rebuilt", _build(store, path))
        with closing(connection):
            if health_index.holds(connection, archive_key, archived.etag):
                return False, Indexed("unchanged")
            if archive_key in FOOD_FILES:
                changed, reason = _refresh_foods(store, connection)
                return changed, Indexed("indexed") if reason is None else FieldError(reason)
            if not export_index.knows(connection, archive_key):
                try:
                    indexed = _add(connection, archive_key, archived)
                except (FieldError, UnreadableFile) as error:
                    return _remove(connection, archive_key, str(error)), error
                if archive_key.startswith(EXPORTS_PREFIX):
                    _refresh_foods(store, connection)  # for its new foods; a broken food file doesn't stop an export
                return True, indexed
        return True, Indexed("rebuilt", _build(store, path))

    answer = _update(store, change)
    if isinstance(answer, IngestError):
        raise answer
    return answer


def rebuild(store: Store) -> RebuildResult:
    """Build the index again from every file. The old index stays until the new one is complete."""
    return _update(store, lambda stored, path: (True, _build(store, path)))


def remove_workout(store: Store, archive_key: str) -> None:
    """Take a workout that was deleted from the archive out of the index too, and link its day again. Without a usable
    index, build it from all files."""

    def change(stored: StoredObject | None, path: Path):
        connection = _open(stored, path)
        if connection is None:
            _build(store, path)
            return True, None
        with closing(connection):
            return health_index.remove_file(connection, archive_key), None

    _update(store, change)


def refresh_catalog(store: Store) -> None:
    """Bring the Food Catalog up to date with the food files in S3. Without a usable index, build it from all files."""

    def change(stored: StoredObject | None, path: Path):
        connection = _open(stored, path)
        if connection is None:
            _build(store, path)
            return True, None
        with closing(connection):
            changed, _ = _refresh_foods(store, connection)
        return changed, None

    _update(store, change)


@contextmanager
def reading(store: Store) -> Iterator[sqlite3.Connection | None]:
    """The stored index, only for reading. None when it is missing, broken or outdated."""
    stored = store.get(INDEX_KEY)
    with TemporaryDirectory() as folder:
        connection = _open(stored, Path(folder) / "health.sqlite")
        if connection is None:
            yield None
            return
        with closing(connection):
            yield connection


def _update[Answer](store: Store, change: Callable[[StoredObject | None, Path], tuple[bool, Answer]]) -> Answer:
    """Let `change` leave a new index at the path it gets, and store it. It returns whether there is one."""
    attempt = 1
    while True:
        stored = store.get(INDEX_KEY)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "health.sqlite"
            changed, answer = change(stored, path)
            if not changed:
                return answer
            body = path.read_bytes()
        try:
            store.put(INDEX_KEY, body, if_match=stored.etag if stored else None, if_absent=stored is None)
            return answer
        except WriteConflict:
            if attempt == MAX_ATTEMPTS:
                raise
            attempt += 1


def _open(stored: StoredObject | None, path: Path) -> sqlite3.Connection | None:
    if stored is None:
        return None
    path.write_bytes(stored.body)
    return health_index.open_current(path)


def _remove(connection: sqlite3.Connection, archive_key: str, reason: str) -> bool:
    """Take out what an older version of the file left. Returns whether the index changed."""
    if archive_key in CONFIG_KEYS:
        return refuse_config(connection, archive_key, reason)
    removed = health_index.remove_file(connection, archive_key)
    if archive_key == ALIASES_KEY:
        replace_aliases(connection, {}, None)
    return removed


def _refresh_foods(store: Store, connection: sqlite3.Connection) -> tuple[bool, str | None]:
    """Work the Food Catalog out again from the three food files. Returns whether the index changed, and why the files
    can't be used.

    They are read after the index, like every other file, and in the order of FOOD_FILES.
    """
    found = {key: store.get(key) for key in FOOD_FILES}
    files = read_food_files({key: stored and stored.body for key, stored in found.items()})
    etags = {key: stored.etag for key, stored in found.items() if stored is not None}
    try:
        return update_catalog(connection, files, etags), files.error
    except FieldError as error:  # what SQLite refuses is known only now, and not from which file it is
        files = files.refused(str(error))
    return update_catalog(connection, files, etags), files.error


def _build(store: Store, path: Path) -> RebuildResult:
    """Without the workouts that have a marker, whose files may still be there after an interrupted erasure."""
    added = dict.fromkeys((ARCHIVE_PREFIX, EXPORTS_PREFIX), 0)
    failed = {}
    erased = {ARCHIVE_PREFIX + marker.removeprefix(DELETED_PREFIX) for marker in store.list_keys(DELETED_PREFIX)}

    def add(connection: sqlite3.Connection, archive_key: str) -> bool:
        archived = store.get(archive_key)
        if archived is None:
            return False  # deleted since the listing, or a file the user hasn't uploaded
        try:
            _add(connection, archive_key, archived)
        except (FieldError, UnreadableFile) as error:
            failed[archive_key] = str(error)
            if archive_key in CONFIG_KEYS:
                refuse_config(connection, archive_key, str(error))
            return False
        return True

    with closing(health_index.create(path)) as connection:
        for prefix in added:
            for archive_key in store.list_keys(prefix):
                if archive_key not in erased and not archive_key.endswith("/"):  # a folder made in the console
                    added[prefix] += add(connection, archive_key)
        for archive_key in USER_FILES:
            add(connection, archive_key)
        _refresh_foods(store, connection)
        failed |= dict(connection.execute("SELECT source_key, reason FROM food_files WHERE state = 'invalid'"))
    return RebuildResult(workouts=added[ARCHIVE_PREFIX], exports=added[EXPORTS_PREFIX], failed=failed)


def _add(connection: sqlite3.Connection, archive_key: str, archived: StoredObject) -> Indexed:
    if archive_key == ALIASES_KEY:
        replace_aliases(connection, read_aliases(archived.body), archived.etag)
        return Indexed("indexed")
    if archive_key in CONFIG_KEYS:
        replace_config(connection, archive_key, read_config(archive_key, archived.body), archived.etag)
        return Indexed("indexed")
    if archive_key.startswith(EXPORTS_PREFIX):
        export = read_export_file(archived.body)
        export_index.add_export(connection, export, archive_key, archived.etag, archived.uploaded_at)
        return _indexed(export)
    workout = read_workout(archived.body)
    if archive_key != f"{ARCHIVE_PREFIX}{workout.workout_id}.json":
        raise FieldError("workout.id doesn't match the file's name in the archive")
    health_index.add_workout(connection, workout, archive_key, archived.etag)
    return Indexed("indexed")


def _indexed(export: Export) -> Indexed:
    missing = tuple(f"{found.sheet}: {found.name}" for found in export.findings if found.kind == "missing_column")
    return Indexed("indexed", missing=missing, unknown=len(export.findings) - len(missing))
