"""Read a MacroFactor export into what the Health Index keeps of it. No I/O.

The app's reader does the reading, so both agree on every value. Error texts never repeat a cell's value.
"""
from __future__ import annotations

import warnings
from dataclasses import dataclass
from typing import Literal

from omni_pilot import macrofactor
from omni_pilot.macrofactor import FoodRow, MacroFactorError, MacroFactorExport, NutritionDay
from omni_pilot_cloud.errors import UnreadableFile


@dataclass(frozen=True)
class Finding:
    """Something in the file that the reader didn't expect."""

    kind: Literal["missing_column", "unknown_column", "unknown_sheet"]
    sheet: str
    name: str  # the column, "" for an unknown sheet


@dataclass(frozen=True)
class Export:
    key: str  # its name in exports/
    latest_date: str  # the latest date in any sheet
    made_at: str | None  # "2026-01-05T12:00:00.000000" in the phone's local time
    days: list[NutritionDay]  # only rows with a date
    foods: dict[str, list[FoodRow]]  # by date, in the file's order; only rows with a date and a food name
    food_log_complete: bool  # no column is missing that the app needs
    last_day: str | None  # the last date in "Quick Export"
    partial_day: str | None  # the last day with food, when it was still being logged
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
    return Export(
        key=key,
        latest_date=max(
            row["date"] for row in (*export.days, *export.foods, *export.sessions, *export.muscle_groups) if row["date"]
        ),
        made_at=export.made_at,
        days=days,
        foods=foods,
        food_log_complete=not set(missing) & set(macrofactor.NEEDED_FOOD_COLUMNS),
        last_day=max((day["date"] for day in days), default=None),
        partial_day=_partial_day(days, foods, export.made_at),
        findings=_findings(export),
    )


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
