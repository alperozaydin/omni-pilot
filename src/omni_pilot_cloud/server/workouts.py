"""Finds Watch Workouts in the Health Index, for all tools of the server.

Workouts are always in the order (start_utc, workout_id), so two with the same start keep their places.
Every connection has rows of sqlite3.Row.
"""
from __future__ import annotations

import math
import sqlite3
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal, Protocol

from omni_pilot_cloud.open_problems import Data
from omni_pilot_cloud.server.answer import ReadableError
from omni_pilot_cloud.server.data_age import DataAge, data_age
from omni_pilot_cloud.server.formats import MAX_TYPE_NAME, clock, letters, type_name
from omni_pilot_cloud.workout_links import STRENGTH_TYPES


@dataclass(frozen=True)
class Kind:
    """What `type` asks for, or what "same type" means."""

    label: str  # "Running", "Strength training"
    raw: tuple[str | None, ...]  # activity types in the index


STRENGTH = Kind("Strength training", STRENGTH_TYPES)
_MULTISPORT = "swimBikeRun"
_ENOUGH_ZONES = 0.9  # share of the active time that heart rate zones have to cover


@dataclass(frozen=True)
class Summary:
    """The figures of a workout that lists show. None is a figure the file doesn't have."""

    workout_id: str
    archive_key: str
    date: str
    start_time: str
    end_time: str | None
    start_utc: str
    activity_type: str | None
    duration_s: float | None
    elapsed_s: float | None
    distance_m: float | None
    avg_heart_rate: float | None
    zone3_s: float | None
    zones_s: float | None  # what all heart rate zones cover together
    effort: float | None
    effort_is_estimate: bool
    steps: int

    @property
    def swim(self) -> bool:
        return self.activity_type == "swimming"

    @property
    def multisport(self) -> bool:
        return self.activity_type == _MULTISPORT

    @property
    def title(self) -> str:
        name = type_name(self.activity_type)
        return f"{name} ({self.steps} steps)" if self.steps > 1 else name

    @property
    def zones_cover_little(self) -> bool:
        """Whether Zone 3+ Time may be too low, because much of the workout has no zone. False when nobody can tell."""
        return bool(self.duration_s and self.zones_s) and self.zones_s / self.duration_s < _ENOUGH_ZONES


class HasZones(Protocol):
    """A Watch Workout, or a Workout Entry."""

    @property
    def zone3_s(self) -> float | None: ...

    @property
    def zones_cover_little(self) -> bool: ...


def zone3_cell(one: HasZones) -> str | None:
    """Zone 3+ Time in a list. A `*` marks one that may be too low, and `zone3_notes` explains it."""
    time = clock(one.zone3_s)
    return f"{time}*" if time and one.zones_cover_little else time


def zone3_notes(shown: Sequence[HasZones]) -> list[str]:
    """The line that belongs under a list of these workouts, when a `*` is in it."""
    if not any((zone3_cell(one) or "").endswith("*") for one in shown):
        return []
    return [f"* Heart rate zones cover less than {_ENOUGH_ZONES:.0%} of this workout, "
            "so the real Zone 3+ Time may be longer."]


# Zone 3+ Time is a gap when no zone has any time, or when a zone that counts has no figure: the sum would be too low.
# The index has only the first sport's distance of a multisport workout, and its pace would be over the time of all.
_SUMMARIES = f"""
SELECT workout_id, archive_key, date, start_time, end_time, start_utc, activity_type, duration_s, elapsed_s,
    CASE WHEN activity_type = '{_MULTISPORT}' THEN NULL ELSE distance_m END AS distance_m, avg_heart_rate,
    (SELECT CASE WHEN SUM(seconds) > 0 AND COUNT(*) FILTER (WHERE zone >= 3 AND seconds IS NULL) = 0
            THEN TOTAL(seconds) FILTER (WHERE zone >= 3) END
     FROM watch_workout_zones AS zones
     WHERE zones.workout_id = workouts.workout_id AND metric = 'heartRate') AS zone3_s,
    (SELECT SUM(seconds) FROM watch_workout_zones AS zones
     WHERE zones.workout_id = workouts.workout_id AND metric = 'heartRate') AS zones_s,
    COALESCE(effort_rated, effort_estimated) AS effort,
    effort_rated IS NULL AND effort_estimated IS NOT NULL AS effort_is_estimate,
    (SELECT COUNT(*) FROM watch_workout_steps AS steps WHERE steps.workout_id = workouts.workout_id) AS steps
FROM watch_workouts AS workouts
"""


def data_asked(strength: bool) -> tuple[Data, ...]:
    """What a question about workouts is about: also about sets, when a strength workout is shown or asked for."""
    return ("workouts", "recordings", "strength") if strength else ("workouts", "recordings")


def age_with_workouts(connection: sqlite3.Connection, data: Collection[Data] = ("workouts",)) -> DataAge:
    """How current the data is, for the tools that need a workout, without a word about open problems.

    Raises ReadableError when there is no workout, and names the problems that affect `data` on any day.
    """
    age = data_age(connection)
    if age.workouts is None:
        raise ReadableError("There are no workouts in the Health Index yet.", age=data_age(connection, data))
    return age


def means_strength(text: str) -> bool:
    return letters(text) in ("strength", letters(STRENGTH.label))


def find_kind(connection: sqlite3.Connection, text: str) -> Kind:
    """The types in the index that `text` names. There is at least one workout of the kind it returns."""
    in_index = [row["activity_type"] for row in connection.execute(
        "SELECT DISTINCT activity_type FROM watch_workouts ORDER BY activity_type")]
    wanted = letters(text)
    if means_strength(text) and not set(STRENGTH.raw).isdisjoint(in_index):
        return STRENGTH
    raw = tuple(name for name in in_index if letters(type_name(name)) == wanted)
    if raw:
        return Kind(type_name(raw[0]), raw)
    names = ", ".join(sorted({type_name(name) for name in in_index}))
    raise ReadableError(f"No workout has the type {text[:MAX_TYPE_NAME]}. Types in the Health Index: {names}.",
                        age=data_age(connection, data_asked(means_strength(text))))


def kind_of(summary: Summary) -> Kind:
    """What counts as the same type. Both strength types are one kind."""
    if summary.activity_type in STRENGTH.raw:
        return STRENGTH
    return Kind(type_name(summary.activity_type), (summary.activity_type,))


def by_id(connection: sqlite3.Connection, workout_id: str) -> Summary | None:
    return _first(_summaries(connection, "workout_id = ?", (workout_id,)))


def newest(connection: sqlite3.Connection, kind: Kind | None) -> Summary | None:
    condition, values = _of_kind(kind)
    return _first(_summaries(connection, condition, values, "DESC", limit=1))


def on_day(connection: sqlite3.Connection, day: str, kind: Kind | None) -> list[Summary]:
    """The workouts that started on this local day, in order of start."""
    condition, values = _of_kind(kind)
    return _summaries(connection, f"date = ? AND {condition}", (day, *values))


def in_period(connection: sqlite3.Connection, start: str, end: str, kind: Kind | None) -> list[Summary]:
    """The workouts that started on a local day from `start` to `end`, both included, newest first."""
    condition, values = _of_kind(kind)
    return _summaries(connection, f"date BETWEEN ? AND ? AND {condition}", (start, end, *values), "DESC")


def before(connection: sqlite3.Connection, summary: Summary, limit: int) -> list[Summary]:
    """The workouts of the same kind that started before this one, newest first. A limit of -1 is none."""
    condition, values = _of_kind(kind_of(summary))
    return _summaries(connection, f"(start_utc, workout_id) < (?, ?) AND {condition}",
                      (summary.start_utc, summary.workout_id, *values), "DESC", limit)


def nearest_days(connection: sqlite3.Connection, day: str, kind: Kind | None) -> tuple[str | None, str | None]:
    """The last day with a workout before `day`, and the first one after it."""
    condition, values = _of_kind(kind)
    earlier, later = connection.execute(
        "SELECT MAX(date) FILTER (WHERE date < ?), MIN(date) FILTER (WHERE date > ?) "
        f"FROM watch_workouts WHERE {condition}", (day, day, *values)).fetchone()
    return earlier, later


def first_and_last_day(connection: sqlite3.Connection) -> tuple[date, date]:
    """The local days of the workouts. There has to be one."""
    first, last = connection.execute("SELECT MIN(date), MAX(date) FROM watch_workouts").fetchone()
    return date.fromisoformat(first), date.fromisoformat(last)


def athlete_values(connection: sqlite3.Connection, column: Literal["athlete_vo2max", "athlete_resting_heart_rate"],
                   first: date, last: date) -> dict[date, float]:
    """By local day, the value of the workout that started last and has one."""
    rows = connection.execute(
        f"SELECT date, {column} AS value FROM watch_workouts WHERE {column} IS NOT NULL AND date BETWEEN ? AND ? "
        "ORDER BY start_utc, workout_id", (first.isoformat(), last.isoformat()))
    return {date.fromisoformat(row["date"]): row["value"] for row in rows}


def _of_kind(kind: Kind | None) -> tuple[str, tuple[str | None, ...]]:
    """An SQL condition and its values. `IS` also finds workouts without a type."""
    if kind is None:
        return "TRUE", ()
    return f"({' OR '.join(['activity_type IS ?'] * len(kind.raw))})", kind.raw


def _summaries(connection: sqlite3.Connection, condition: str, values: tuple[str | None, ...],
               direction: str = "ASC", limit: int = -1) -> list[Summary]:
    rows = connection.execute(
        f"{_SUMMARIES} WHERE {condition} ORDER BY start_utc {direction}, workout_id {direction} LIMIT ?",
        (*values, limit))
    return [Summary(**{**dict(row), "effort_is_estimate": bool(row["effort_is_estimate"])}) for row in rows]


def _first(summaries: list[Summary]) -> Summary | None:
    return summaries[0] if summaries else None


def number(parent: object, *keys: str) -> float | None:
    """A number inside stored JSON, found key by key. None for anything else: nobody checked what is in there."""
    value = parent
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        value = float(value)
    except OverflowError:
        return None
    return value if math.isfinite(value) else None
