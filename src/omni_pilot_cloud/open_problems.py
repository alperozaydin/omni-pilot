"""Open problems: what the Ingest Check couldn't repair, and index/status.json, which holds them. No S3.

The check writes the file and the server reads it. It is a file of its own, so it works when the index is broken.
"""
from __future__ import annotations

import json
from collections.abc import Collection
from dataclasses import asdict, dataclass, field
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
class Mornings:
    """On how many mornings in a row something was wrong. A day counts once, and one without a check changes nothing."""

    count: int
    last: str  # the last day that counted


@dataclass(frozen=True)
class Status:
    checked_at: datetime
    problems: tuple[Problem, ...]
    failing: dict[str, Mornings] = field(default_factory=dict)  # the hash of a food's name -> its failed lookups
    crashed: Mornings | None = None  # of the lookup step


# The kinds of problems with food lookups
FOOD_FILE, MISSING_ID, API_KEY, FAILING_FOODS, LOOKUPS = (
    "food_file", "missing_id", "api_key", "failing_foods", "lookups")
FOOD_KINDS = frozenset({FOOD_FILE, MISSING_ID, API_KEY, FAILING_FOODS, LOOKUPS})


def food_file_problem_id(key: str) -> str:
    """The ID of whatever is wrong with this food file, a missing USDA ID in a recipe included."""
    return f"food_file:{key}"


def config_problem_id(key: str) -> str:
    """The ID of whatever is wrong with this config file."""
    return f"config_file:{key}"


def write_status(status: Status) -> bytes:
    content = {
        "checked_at": status.checked_at.isoformat(),
        "problems": [asdict(one) for one in status.problems],
        "failing": {food: asdict(mornings) for food, mornings in status.failing.items()},
        "crashed": None if status.crashed is None else asdict(status.crashed),
    }
    return json.dumps(content, ensure_ascii=False, indent=1).encode()


def read_status(body: bytes) -> Status | None:
    """None when it is not one: broken, or written by other code."""
    try:
        content = json.loads(body)
        checked_at = datetime.fromisoformat(content["checked_at"])
        if checked_at.tzinfo is None:
            return None
        crashed = content.get("crashed")  # like `failing`, not there before the check looked up foods
        return Status(
            checked_at,
            tuple(_problem(one) for one in _checked(content["problems"], list)),
            {food: _mornings(found) for food, found in _checked(content.get("failing", {}), dict).items()},
            None if crashed is None else _mornings(crashed),
        )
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


def _mornings(found: dict) -> Mornings:
    count = _checked(found["count"], int)
    if count < 1:
        raise ValueError("no morning")
    return Mornings(count, _day(_checked(found["last"], str)))


def _checked[Kind](value: object, kind: type[Kind]) -> Kind:
    if not isinstance(value, kind):
        raise TypeError("wrong type")
    return value


def _day(value: object) -> str | None:
    """The days are compared and calculated with later, so they have to be some."""
    return None if value is None else date.fromisoformat(_checked(value, str)).isoformat()
