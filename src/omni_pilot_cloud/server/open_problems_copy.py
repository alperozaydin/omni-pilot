"""A current copy of the open problems that the Ingest Check found, for the server's tools."""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta

from omni_pilot_cloud import STATUS_KEY
from omni_pilot_cloud.errors import NotChanged
from omni_pilot_cloud.open_problems import Problem, Status, read_status
from omni_pilot_cloud.server.answer import ReadableError
from omni_pilot_cloud.server.index_copy import read_object
from omni_pilot_cloud.store import Store

_LONGEST_AGE = timedelta(hours=48)  # after that, the check has stopped, and what it said may be solved


class OpenProblems:
    def __init__(self, store: Store, now: Callable[[], datetime]):
        self._store = store
        self._now = now
        self._etag: str | None = None
        self._status: Status | None = None

    def current(self) -> tuple[Problem, ...]:
        """Asks S3 at every call. An answer is worth more than this line, so nothing in here fails: without a status
        that can be read and is recent, there are no problems to name."""
        try:
            stored = read_object(self._store, STATUS_KEY, unless_etag=self._etag)
        except NotChanged:
            pass
        except ReadableError:
            return ()
        else:
            self._etag = None if stored is None else stored.etag
            self._status = None if stored is None else read_status(stored.body)
        if self._status is None or self._now() - self._status.checked_at > _LONGEST_AGE:
            return ()
        return self._status.problems
