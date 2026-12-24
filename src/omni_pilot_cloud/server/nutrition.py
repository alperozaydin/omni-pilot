"""Finds days of nutrition in the Health Index, for the tools that show them.

Every connection has rows of sqlite3.Row.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from math import fsum


@dataclass(frozen=True)
class DayLog:
    """A Daily Nutrition Log. None is a figure that no export has."""

    date: str
    expenditure_kcal: float | None
    trend_weight_kg: float | None
    weight_kg: float | None
    calories_kcal: float | None
    protein_g: float | None
    fat_g: float | None
    carbs_g: float | None
    target_calories_kcal: float | None
    target_protein_g: float | None
    target_fat_g: float | None
    target_carbs_g: float | None
    steps: float | None
    macros_source: str | None  # where calories and macros come from; None on a day without food
    partly_logged: int
    steps_unfinished: int

    @property
    def with_food(self) -> bool:
        return self.macros_source is not None

    @property
    def fully_logged(self) -> bool:
        """Whether averages of calories, macros and targets count the day."""
        return self.with_food and not self.partly_logged


def days_between(connection: sqlite3.Connection, first: date, last: date) -> dict[date, DayLog]:
    """The days that an export covers, both ends included."""
    rows = connection.execute("SELECT * FROM daily_nutrition_logs WHERE date BETWEEN ? AND ? ORDER BY date",
                              (first.isoformat(), last.isoformat()))
    return {date.fromisoformat(row["date"]): DayLog(**dict(row)) for row in rows}


def first_and_last_day(connection: sqlite3.Connection) -> tuple[date, date] | None:
    """The first and the last day that an export covers. None without any."""
    first, last = connection.execute("SELECT MIN(date), MAX(date) FROM daily_nutrition_logs").fetchone()
    return None if first is None else (date.fromisoformat(first), date.fromisoformat(last))


def nearest_days(connection: sqlite3.Connection, first: date, last: date,
                 with_meals: bool = False) -> tuple[str | None, str | None]:
    """The last day with data (or with meals) before the period, and the first one after it."""
    table = "food_log_days" if with_meals else "daily_nutrition_logs"
    earlier, later = connection.execute(
        f"SELECT MAX(date) FILTER (WHERE date < ?), MIN(date) FILTER (WHERE date > ?) FROM {table}",
        (first.isoformat(), last.isoformat())).fetchone()
    return earlier, later


def meals_between(connection: sqlite3.Connection, first: date, last: date) -> dict[date, list[sqlite3.Row]]:
    """The entries of each day that has any, by time and then in the order of the file. Without a time: at the end."""
    rows = connection.execute(
        "SELECT * FROM food_log_entries WHERE date BETWEEN ? AND ? ORDER BY date, time IS NULL, time, position",
        (first.isoformat(), last.isoformat()))
    found: dict[date, list[sqlite3.Row]] = {}
    for row in rows:
        found.setdefault(date.fromisoformat(row["date"]), []).append(row)
    return found


def last_day_with_meals(connection: sqlite3.Connection) -> date | None:
    [last] = connection.execute("SELECT MAX(date) FROM food_log_days").fetchone()
    return None if last is None else date.fromisoformat(last)


def average(values: Iterable[float | None]) -> float | None:
    """The average of the figures that are there. None when there is none."""
    there = [value for value in values if value is not None]
    return fsum(there) / len(there) if there else None
