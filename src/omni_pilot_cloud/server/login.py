"""Whose bearer token is this? SSM holds only the SHA-256 fingerprint of each token, one parameter per client.

Nothing from the rest of `server/` is imported here: the token commands on the Mac use this file too.
"""
from __future__ import annotations

import hashlib
import time
from collections.abc import Callable

from botocore.exceptions import BotoCoreError, ClientError

from omni_pilot_cloud import TOKEN_PATH

LIST_VALID_SECONDS = 300  # a removed token stops working within this time
LOOK_AGAIN_SECONDS = 10  # an unknown token causes a new look at most this often


class LoginUnavailable(Exception):
    """The list of tokens can't be read, so the token can't be judged. The cause is the SSM error."""


def fingerprint(token: str) -> str:
    """Return the SHA-256 of a token as hex, which is all that is stored."""
    return hashlib.sha256(token.encode()).hexdigest()


class Tokens:
    """The known clients, kept for 5 minutes and read again when an unknown token shows up."""

    def __init__(self, ssm, path: str = TOKEN_PATH, now: Callable[[], float] = time.monotonic):
        self._ssm = ssm
        self._path = path
        self._now = now
        self._clients: dict[str, str] = {}  # fingerprint -> client name
        self._read_at: float | None = None  # when the list was last read successfully
        self._looked_at: float | None = None  # when it was last tried, successful or not
        self._failure: BaseException | None = None  # why the last try failed

    def client_of(self, token: str) -> str | None:
        """Return the client's name, or None for an unknown token. Raise LoginUnavailable when it can't be judged."""
        if not token:
            return None
        now = self._now()
        valid = self._read_at is not None and now - self._read_at < LIST_VALID_SECONDS  # else nobody gets in
        name = self._clients.get(fingerprint(token)) if valid else None
        if name is not None:
            return name
        if not valid or now - self._looked_at >= LOOK_AGAIN_SECONDS:
            self._look(now)
        if self._failure is not None:
            raise LoginUnavailable("The list of tokens can't be read.") from self._failure
        return self._clients.get(fingerprint(token))

    def _look(self, now: float) -> None:
        self._looked_at = now
        clients: dict[str, str] = {}
        failure: BaseException | None = None
        try:
            pages = self._ssm.get_paginator("get_parameters_by_path").paginate(Path=self._path, WithDecryption=True)
            for page in pages:
                for parameter in page["Parameters"]:
                    clients[parameter["Value"]] = parameter["Name"].rsplit("/", 1)[-1]
        except (ClientError, BotoCoreError) as error:
            failure = error
        self._failure = failure
        if failure is None:
            self._clients = clients
            self._read_at = now
