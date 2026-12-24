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


def data_age(connection: sqlite3.Connection) -> DataAge:
    """The day of the workout that started last, and the last day any export covers."""
    workout = connection.execute("SELECT date FROM watch_workouts ORDER BY start_utc DESC, workout_id DESC LIMIT 1")
    [nutrition] = connection.execute("SELECT MAX(date) FROM daily_nutrition_logs").fetchone()
    return DataAge(next((row["date"] for row in workout), None), nutrition)


def data_age_line(age: DataAge) -> str:
    if age.workouts and age.nutrition:
        return f"Data has arrived up to: workouts {day(age.workouts)}, nutrition {day(age.nutrition)}."
    if age.workouts:
        return f"Data has arrived up to: workouts {day(age.workouts)}, no nutrition data yet."
    if age.nutrition:
        return f"Data has arrived up to: nutrition {day(age.nutrition)}, no workouts yet."
    return "No data has arrived yet."
