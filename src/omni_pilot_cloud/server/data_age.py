"""How current each kind of data is: the last line of every answer."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from omni_pilot_cloud.server.formats import day


@dataclass(frozen=True)
class DataAge:
    """The last day of each kind of data. None when there is none."""

    workouts: str | None
    nutrition: str | None
    strength: str | None  # the latest Strength Session in any export, linked or not


def data_age(connection: sqlite3.Connection) -> DataAge:
    """The day of the workout that started last, the last day any export covers and its latest Strength Session."""
    workout = connection.execute("SELECT date FROM watch_workouts ORDER BY start_utc DESC, workout_id DESC LIMIT 1")
    [nutrition] = connection.execute("SELECT MAX(date) FROM daily_nutrition_logs").fetchone()
    [strength] = connection.execute("SELECT MAX(date) FROM strength_sessions").fetchone()
    return DataAge(next((row["date"] for row in workout), None), nutrition, strength)


def data_age_line(age: DataAge) -> str:
    """What there is, then what there isn't."""
    kinds = {"workouts": age.workouts, "nutrition": age.nutrition, "strength sessions": age.strength}
    there = [f"{kind} {day(last)}" for kind, last in kinds.items() if last]
    if not there:
        return "No data has arrived yet."
    names = {"nutrition": "nutrition data"}
    missing = [f"no {names.get(kind, kind)} yet" for kind, last in kinds.items() if not last]
    return f"Data has arrived up to: {', '.join(there + missing)}."
