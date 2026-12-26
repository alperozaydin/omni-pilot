"""How current each kind of data is, and what is missing from it: the last lines of every answer."""
from __future__ import annotations

import sqlite3
from collections.abc import Collection
from dataclasses import dataclass

from omni_pilot_cloud.days import day
from omni_pilot_cloud.health_index import waiting_foods
from omni_pilot_cloud.open_problems import (
    FOOD_FILE,
    FOOD_KINDS,
    Data,
    Problem,
    config_problem_id,
    food_file_problem_id,
)

_MOST_NAMED = 3  # problems in one line; the rest is counted


@dataclass(frozen=True)
class DataAge:
    """The last day of each kind of data. None when there is none."""

    workouts: str | None
    nutrition: str | None
    strength: str | None  # the latest Strength Session in any export, linked or not
    problem: str | None = None  # the line about open problems that affect the question


def data_age(connection: sqlite3.Connection, data: Collection[Data] = (), first: str | None = None,
             last: str | None = None) -> DataAge:
    """The day of the workout that started last, the last day any export covers and its latest Strength Session.

    `data` and the days from `first` to `last` are what the question is about (None: no limit). An open problem that
    affects them is named, unless the index shows that it is solved by now.
    """
    workout = connection.execute("SELECT date FROM watch_workouts ORDER BY start_utc DESC, workout_id DESC LIMIT 1")
    [nutrition] = connection.execute("SELECT MAX(date) FROM daily_nutrition_logs").fetchone()
    [strength] = connection.execute("SELECT MAX(date) FROM strength_sessions").fetchone()
    return DataAge(next((row["date"] for row in workout), None), nutrition, strength,
                   _problem_line(connection, data, first, last))


def _problem_line(connection: sqlite3.Connection, data: Collection[Data], first: str | None,
                  last: str | None) -> str | None:
    problems = getattr(connection, "problems", ())  # a server's IndexConnection has them
    touching = [one for one in problems if one.note is not None and one.touches(data, first, last)]
    solved = _solved(connection, touching, first, last) if touching else set()
    notes = [one.note for one in touching if one.id not in solved]
    if not notes:
        return None
    named = notes[:_MOST_NAMED]
    if len(notes) > _MOST_NAMED:
        named.append(f"and {len(notes) - _MOST_NAMED} more")
    return f"Open problem{'' if len(notes) == 1 else 's'}: {'; '.join(named)}."


def _solved(connection: sqlite3.Connection, problems: list[Problem], first: str | None, last: str | None) -> set[str]:
    """The IDs of those that a file or a lookup has solved since the last check."""
    solved = {config_problem_id(row["source_key"]) for row in connection.execute(
        "SELECT source_key FROM config_files WHERE state = 'ok'")}
    food = [one for one in problems if one.kind in FOOD_KINDS]
    if food:
        invalid = {food_file_problem_id(row["source_key"]) for row in connection.execute(
            "SELECT source_key FROM food_files WHERE state = 'invalid'")}
        none_missing = not waiting_foods(connection, first, last)
        solved |= {one.id for one in food if (one.id not in invalid if one.kind == FOOD_FILE else none_missing)}
    return solved


def data_age_line(age: DataAge) -> str:
    """What there is, then what there isn't. The line about open problems comes first, when there is one."""
    return "\n".join(filter(None, (age.problem, _last_line(age))))


def _last_line(age: DataAge) -> str:
    kinds = {"workouts": age.workouts, "nutrition": age.nutrition, "strength sessions": age.strength}
    there = [f"{kind} {day(last)}" for kind, last in kinds.items() if last]
    if not there:
        return "No data has arrived yet."
    names = {"nutrition": "nutrition data"}
    missing = [f"no {names.get(kind, kind)} yet" for kind, last in kinds.items() if not last]
    return f"Data has arrived up to: {', '.join(there + missing)}."
