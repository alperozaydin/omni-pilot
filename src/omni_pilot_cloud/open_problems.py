"""Open problems: what the Ingest Check couldn't repair, and index/status.json, which holds them. No S3.

The check writes the file and the server reads it. It is a file of its own, so it works when the index is broken.
"""
from __future__ import annotations

import json
from collections.abc import Collection
from dataclasses import asdict, dataclass
from datetime import date, datetime
from typing import Literal, get_args

# recordings: that a session has a Watch Workout.
Data = Literal["workouts", "nutrition", "strength", "recordings", "micronutrients"]


@dataclass(frozen=True)
class Affected:
    data: Data
    first: str | None = None  # None: no limit
    last: str | None = None


@dataclass(frozen=True)
class Problem:
    id: str  # the same as long as it is the same problem
    kind: str
    weekly: bool  # whether the emails repeat it, until it is solved
    text: str  # what is wrong, for the email
    advice: str  # what to do, may have several lines
    note: str | None  # for answers, without a full stop; None when it affects none
    affects: tuple[Affected, ...] = ()
    since: str = ""  # the day it was first found
    emailed: str | None = None  # the day of the last email that named it

    def touches(self, data: Collection[Data], first: str | None, last: str | None) -> bool:
        """Whether it affects any of this data on a day from `first` to `last`. None: no limit."""
        return any(
            one.data in data
            and (one.last is None or first is None or first <= one.last)
            and (one.first is None or last is None or one.first <= last)
            for one in self.affects)


@dataclass(frozen=True)
class Status:
    checked_at: datetime
    problems: tuple[Problem, ...]


def config_problem_id(key: str) -> str:
    """The ID of whatever is wrong with this config file."""
    return f"config_file:{key}"


def write_status(status: Status) -> bytes:
    content = {"checked_at": status.checked_at.isoformat(), "problems": [asdict(one) for one in status.problems]}
    return json.dumps(content, ensure_ascii=False, indent=1).encode()


def read_status(body: bytes) -> Status | None:
    """None when it is not one: broken, or written by other code."""
    try:
        content = json.loads(body)
        checked_at = datetime.fromisoformat(content["checked_at"])
        if checked_at.tzinfo is None:
            return None
        return Status(checked_at, tuple(_problem(one) for one in _checked(content["problems"], list)))
    except (ValueError, KeyError, TypeError, RecursionError):
        return None


def _problem(found: dict) -> Problem:
    texts = {name: _checked(found[name], str) for name in ("id", "kind", "text", "advice", "since")}
    return Problem(
        **texts,
        weekly=_checked(found["weekly"], bool),
        note=None if found["note"] is None else _checked(found["note"], str),
        affects=tuple(_affected(one) for one in _checked(found["affects"], list)),
        emailed=_day(found["emailed"]),
    )


def _affected(found: dict) -> Affected:
    if found["data"] not in get_args(Data):
        raise ValueError("unknown data")
    return Affected(found["data"], _day(found["first"]), _day(found["last"]))


def _checked[Kind](value: object, kind: type[Kind]) -> Kind:
    if not isinstance(value, kind):
        raise TypeError("wrong type")
    return value


def _day(value: object) -> str | None:
    """The days are compared and calculated with later, so they have to be some."""
    return None if value is None else date.fromisoformat(_checked(value, str)).isoformat()
