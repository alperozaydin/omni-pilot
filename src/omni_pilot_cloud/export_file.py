"""Read a MacroFactor export into what the Health Index keeps of it. No I/O.

The app's reader does the reading, so both agree on every value. Error texts never repeat a cell's value.
"""
from __future__ import annotations

import re
import warnings
from collections import Counter
from dataclasses import dataclass
from typing import Literal

from omni_pilot import macrofactor
from omni_pilot.macrofactor import (
    FoodRow,
    MacroFactorError,
    MacroFactorExport,
    MuscleGroupDay,
    NutritionDay,
    Program,
    StrengthSet,
)
from omni_pilot_cloud.errors import UnreadableFile

# "Workout Log" columns without which sessions can't be told apart, or warm-ups would count as Working Sets.
_KEY_COLUMNS = frozenset({"Date", "Workout Duration", "Exercise", "Set Type"})
# Without one of these, a session is only used when no complete export has it.
_FIGURE_COLUMNS = frozenset({"Workout", "Weight (kg)", "Reps", "RIR"})

# "Test Program (Lower A)". The brackets at the end may hold one more pair, but the program's own stay with it.
_PROGRAM_AND_NAME = re.compile(r"(\S.*?)\s*\(((?:[^()]|\([^()]*\))+)\)", re.DOTALL)


@dataclass(frozen=True)
class Finding:
    """Something in the file that the reader didn't expect."""

    kind: Literal["missing_column", "unknown_column", "unknown_sheet"]
    sheet: str
    name: str  # the column, "" for an unknown sheet


@dataclass(frozen=True)
class Session:
    """A Strength Session."""

    date: str
    duration_s: float | None
    ordinal: int  # 1, 2 … among the sessions of this export with the same date and duration
    position: int  # 1, 2 … among all sessions of the date, in the file's order
    program: str | None
    name: str | None
    sets: list[StrengthSet]  # only rows with an exercise

    @property
    def key(self) -> str:
        """The same in every export that has the session, whatever it is called there."""
        return f"{self.date} {'-' if self.duration_s is None else f'{self.duration_s:g}'} {self.ordinal}"


@dataclass(frozen=True)
class Export:
    key: str  # its name in exports/
    first_date: str  # the earliest date in any sheet
    latest_date: str  # the latest one
    made_at: str | None  # "2026-01-05T12:00:00.000000" in the phone's local time
    days: list[NutritionDay]  # only rows with a date
    foods: dict[str, list[FoodRow]]  # by date, in the file's order; only rows with a date and a food name
    food_log_complete: bool  # no column is missing that the app needs
    last_day: str | None  # the last date in "Quick Export"
    partial_day: str | None  # the last day with food, when it was still being logged
    sessions: list[Session]
    last_session_day: str | None
    workout_log_complete: bool  # no column is missing that a set needs
    muscle_groups: dict[str, list[MuscleGroupDay]]  # by date; only groups with a figure
    program: Program | None
    findings: list[Finding]


def read_export_file(body: bytes) -> Export:
    """Return everything the Health Index keeps. Raises UnreadableFile."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # openpyxl's can quote a cell, and Lambda would log them
            export = macrofactor.read_export(body)
    except MacroFactorError as error:
        raise UnreadableFile(str(error)) from None
    except MemoryError:
        raise  # says nothing about the file
    except Exception:  # noqa: BLE001 - a broken file fails in openpyxl, zipfile or the XML parser
        raise UnreadableFile("the file can't be opened") from None
    key = macrofactor.export_key(body, export)
    if key is None:
        raise UnreadableFile("no sheet has a date")

    days = [day for day in export.days if day["date"]]
    foods: dict[str, list[FoodRow]] = {}
    for row in export.foods:
        if row["date"] and row["food_name"]:
            foods.setdefault(row["date"], []).append(row)
    missing = export.missing_columns.get(macrofactor.FOOD_LOG_SHEET, [])
    not_in_log = set(export.missing_columns.get(macrofactor.WORKOUT_LOG_SHEET, []))
    sessions = [] if not_in_log & _KEY_COLUMNS else _sessions(export)
    dates = [row["date"] for row in (*export.days, *export.foods, *export.sessions, *export.muscle_groups)
             if row["date"]]
    return Export(
        key=key,
        first_date=min(dates),
        latest_date=max(dates),
        made_at=export.made_at,
        days=days,
        foods=foods,
        food_log_complete=not set(missing) & set(macrofactor.NEEDED_FOOD_COLUMNS),
        last_day=max((day["date"] for day in days), default=None),
        partial_day=_partial_day(days, foods, export.made_at),
        sessions=sessions,
        last_session_day=max((session.date for session in sessions), default=None),
        workout_log_complete=not not_in_log & _FIGURE_COLUMNS,
        muscle_groups=_muscle_groups(export),
        program=export.program,
        findings=_findings(export),
    )


def _sessions(export: MacroFactorExport) -> list[Session]:
    sessions = []
    alike, of_day = Counter(), Counter()
    for session in export.sessions:
        date, duration = session["date"], session["duration_s"]
        sets = [row for row in session["sets"] if row["exercise"]]
        if date is None or not sets:
            continue
        alike[date, duration] += 1
        of_day[date] += 1
        program, name = _program_and_name(session["workout"])
        sessions.append(Session(date, duration, alike[date, duration], of_day[date], program, name, sets))
    return sessions


def _program_and_name(workout: str | None) -> tuple[str | None, str | None]:
    """Split "Test Program (Lower A)". Without brackets at the end, the whole text is the session's name."""
    text = (workout or "").strip()
    found = _PROGRAM_AND_NAME.fullmatch(text)
    if found and found[2].strip():
        return found[1], found[2].strip()
    return None, text or None


def _muscle_groups(export: MacroFactorExport) -> dict[str, list[MuscleGroupDay]]:
    by_date: dict[str, list[MuscleGroupDay]] = {}
    for row in export.muscle_groups:
        if row["date"] and (row["sets"] is not None or row["volume_kg"] is not None):
            by_date.setdefault(row["date"], []).append(row)
    return by_date


def _partial_day(days: list[NutritionDay], foods: dict[str, list[FoodRow]], made_at: str | None) -> str | None:
    """The app's rule for a last day that was still being logged, also for an export with a single day.

    Food logged ahead, for a day after the file was made, doesn't make that day the last one.
    """
    with_calories = {day["date"]: day for day in days if day["calories_kcal"] is not None}
    last = max((day for day in (*foods, *with_calories) if made_at is None or day <= made_at[:10]), default=None)
    if last is None:
        return None
    logged = [row["calories_kcal"] for row in foods.get(last, []) if row["calories_kcal"] is not None]
    if not logged and last in with_calories:
        logged = [with_calories[last]["calories_kcal"]]
    figures = [day["expenditure_kcal"] or day["target_calories_kcal"] for day in days if day["date"] == last]
    expenditure = next((figure for figure in figures if figure), None)
    return last if logged and macrofactor.is_partly_logged(sum(logged), expenditure) else None


def _findings(export: MacroFactorExport) -> list[Finding]:
    missing = [Finding("missing_column", *place) for place in _places(export.missing_columns)]
    unknown = [Finding("unknown_column", *place) for place in _places(export.unknown_columns)]
    return missing + unknown + [Finding("unknown_sheet", sheet, "") for sheet in export.unknown_sheets]


def _places(columns: dict[str, list[str]]) -> list[tuple[str, str]]:
    return [(sheet, name) for sheet, names in columns.items() for name in names]
