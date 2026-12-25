"""A current copy of the Health Index in a local folder, for the server's tools."""
from __future__ import annotations

import os
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from botocore.exceptions import BotoCoreError, ClientError

from omni_pilot_cloud import INDEX_KEY, health_index
from omni_pilot_cloud.errors import NotChanged
from omni_pilot_cloud.open_problems import Problem
from omni_pilot_cloud.server.answer import ReadableError
from omni_pilot_cloud.store import Store, StoredObject

MISSING = "The Health Index doesn't exist yet, or this server may not read it."
OUTDATED = "The Health Index has to be rebuilt: run `make rebuild-index`."
UNREACHABLE = "S3 can't be reached right now. Try again."


def read_object(store: Store, key: str, *, unless_etag: str | None = None) -> StoredObject | None:
    """Read an object. None when it's missing or S3 refuses (403: the role may not list, so a missing file looks so).

    Raises NotChanged when `unless_etag` is still current, and ReadableError(reason="unreachable") otherwise.
    """
    try:
        return store.get(key, unless_etag=unless_etag)
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") in {"403", "AccessDenied"}:
            return None
    except BotoCoreError:
        pass
    raise ReadableError(UNREACHABLE, reason="unreachable")


class IndexConnection(sqlite3.Connection):
    """A connection that also carries the open problems, so that `data_age` can name them in every answer."""

    problems: tuple[Problem, ...] = ()


class IndexCopy:
    """The index in `folder`, replaced as a whole when S3 has a newer one. `problems` gives the current open ones."""

    def __init__(self, store: Store, folder: Path, problems: Callable[[], tuple[Problem, ...]] = tuple):
        self._store = store
        self._problems = problems
        self._path = folder / "health.sqlite"
        self._etag: str | None = None  # of the file at `_path`, known only after it passed the check

    @contextmanager
    def open(self) -> Iterator[IndexConnection]:
        """A read-only connection of its own, closed at the end, to the index S3 has right now."""
        self._refresh()
        connection = sqlite3.connect(f"{self._path.as_uri()}?mode=ro", uri=True, factory=IndexConnection)
        connection.row_factory = sqlite3.Row
        with closing(connection):
            connection.problems = self._problems()
            yield connection

    def _refresh(self) -> None:
        try:
            stored = read_object(self._store, INDEX_KEY, unless_etag=self._etag)
        except NotChanged:
            return
        if stored is None:
            self._etag = None
            raise ReadableError(MISSING, reason="missing")
        self._replace(stored)

    def _replace(self, stored: StoredObject) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        download = self._path.with_name(self._path.name + ".download")
        download.write_bytes(stored.body)
        try:
            checked = health_index.open_current(download)
            if checked is not None:
                checked.close()
                os.replace(download, self._path)
                self._etag = stored.etag
        finally:
            download.unlink(missing_ok=True)
        if checked is None:
            self._etag = None
            raise ReadableError(OUTDATED, reason="outdated")
