"""Read MacroFactor's xlsx exports: the only reader, for the app and the cloud backend.

Columns are found by name. An empty cell is None, never zero. Columns that are
missing or that the reader doesn't know are reported by name, and everything else
is still read. This module needs only openpyxl and imports nothing from the app.
"""
from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from io import BytesIO
from typing import BinaryIO, TypedDict
from xml.etree import ElementTree
from zipfile import ZipFile

import openpyxl
from openpyxl.workbook import Workbook

EXPORTS_PREFIX = "exports/"  # where S3 keeps the exports

FOOD_LOG_SHEET = "Food Log"
QUICK_EXPORT_SHEET = "Quick Export"
WORKOUT_LOG_SHEET = "Workout Log"
MUSCLE_SETS_SHEET = "Muscle Groups - Sets"
MUSCLE_VOLUME_SHEET = "Muscle Groups - Volume"
PROGRAM_SHEET = "Active Program"

_KNOWN_SHEETS = {
    FOOD_LOG_SHEET, QUICK_EXPORT_SHEET, WORKOUT_LOG_SHEET, MUSCLE_SETS_SHEET, MUSCLE_VOLUME_SHEET, PROGRAM_SHEET,
}

# Known, so that a change is noticed, but not read (except the Food Log's fiber).
_NUTRIENT_COLUMNS = (
    "Alcohol (g)", "B12, Cobalamin (mcg)", "B1, Thiamine (mg)", "B2, Riboflavin (mg)", "B3, Niacin (mg)",
    "B5, Pantothenic Acid (mg)", "B6, Pyridoxine (mg)", "Caffeine (mg)", "Calcium (mg)", "Cholesterol (mg)",
    "Choline (mg)", "Copper (mg)", "Cysteine (g)", "Monounsaturated Fat (g)", "Polyunsaturated Fat (g)",
    "Saturated Fat (g)", "Trans Fat (g)", "Fiber (g)", "Folate (mcg)", "Histidine (g)", "Iron (mg)",
    "Isoleucine (g)", "Leucine (g)", "Lysine (g)", "Magnesium (mg)", "Manganese (mg)", "Methionine (g)",
    "Omega-3 ALA (g)", "Omega-3 DHA (g)", "Omega-3 EPA (g)", "Omega-3 (g)", "Omega-6 (g)", "Phenylalanine (g)",
    "Phosphorus (mg)", "Potassium (mg)", "Selenium (mcg)", "Sodium (mg)", "Starch (g)", "Sugars (g)",
    "Sugars Added (g)", "Threonine (g)", "Tryptophan (g)", "Tyrosine (g)", "Valine (g)", "Vitamin A (mcg)",
    "Vitamin C (mg)", "Vitamin D (mcg)", "Vitamin E (mg)", "Vitamin K (mcg)", "Water (g)", "Zinc (mg)",
)

# "Food Log" columns the app and the merged Food Log can't do without. Any other missing column counts as empty.
NEEDED_FOOD_COLUMNS = (
    "Date", "Food Name", "Serving Qty", "Serving Weight (g)", "Calories (kcal)", "Fat (g)", "Carbs (g)", "Protein (g)",
)

_MUSCLE_GROUPS = (
    "Chest", "Quads", "Upper Back", "Glutes", "Lats", "Hamstrings", "Biceps", "Triceps", "Front Delts",
    "Side Delts", "Lower Back", "Abs", "Calves", "Upper Traps", "Rear Delts", "Forearms", "Obliques",
    "Abductors", "Adductors", "Neck", "Tibialis", "Serratus",
)

# Every column MacroFactor writes in the sheets that are plain tables.
_KNOWN_COLUMNS: dict[str, tuple[str, ...]] = {
    FOOD_LOG_SHEET: (
        "Date", "Time", "Food Name", "Serving Size", "Serving Qty", "Serving Weight (g)",
        "Calories (kcal)", "Fat (g)", "Carbs (g)", "Protein (g)", *_NUTRIENT_COLUMNS,
    ),
    QUICK_EXPORT_SHEET: (
        "Date", "Expenditure", "Trend Weight (kg)", "Weight (kg)", "Calories (kcal)", "Protein (g)", "Fat (g)",
        "Carbs (g)", "Target Calories (kcal)", "Target Protein (g)", "Target Fat (g)", "Target Carbs (g)", "Steps",
        *_NUTRIENT_COLUMNS,
    ),
    WORKOUT_LOG_SHEET: (
        "Date", "Workout Duration", "Workout", "Exercise", "Exercise Base Weight (kg)", "Set Type", "Weight (kg)",
        "Reps", "RIR", "Duration", "Distance short (m)", "Distance long (km)",
    ),
    MUSCLE_SETS_SHEET: ("Date", *(f"{group} (sets)" for group in _MUSCLE_GROUPS)),
    MUSCLE_VOLUME_SHEET: ("Date", *(f"{group} (kg)" for group in _MUSCLE_GROUPS)),
}

# "Active Program" is nested: labels in the first row, then blocks, and in each
# cycle's first row the columns for the rows below it.
_PROGRAM_LABELS = ("Program", "Cycles", "Deload", "Color", "Icon")
_PROGRAM_COLUMNS = ("Exercise", "Skipped", "Notes")
_PROGRAM_SET_PARTS = ("Type", "Rep Range", "RIR", "Rest")
_PROGRAM_SET_COLUMN = re.compile(rf"Set (\d+) ({'|'.join(_PROGRAM_SET_PARTS)})")
_PROGRAM_BLOCK = re.compile(r"Block \d+")
_PROGRAM_CYCLE = re.compile(r"Cycle \d+")

# Meals logged from a photo get a serving weight of 100 g whatever their size,
# while their macros are right for the whole meal. Such an entry gives itself
# away when its protein, fat and carbs weigh more than the entry, which no food
# can; the margin absorbs whole-gram rounding.
PLACEHOLDER_SERVING_G = 100.0
PLACEHOLDER_MACRO_MARGIN = 1.05

# A last day logged under this share of its expenditure is taken as still in progress.
# Full days in the exports so far reached at least 79%; the partly logged last
# days 47% and 52% (a lunch-time export), which a cutoff of half let through.
PARTIAL_DAY_SHARE = 0.7


class MacroFactorError(ValueError):
    """An export can't be used as it is. The message never repeats a cell's value: it may end up in a log."""


class NutritionDay(TypedDict):
    """A day's row in "Quick Export"."""

    date: str | None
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


class FoodRow(TypedDict):
    """A row in "Food Log"."""

    date: str | None
    time: str | None
    food_name: str | None
    serving_size: str | None
    serving_qty: float | None
    serving_weight_g: float | None
    total_weight_g: float | None
    calories_kcal: float | None
    protein_g: float | None
    fat_g: float | None
    carbs_g: float | None
    fiber_g: float | None
    # total_weight_g is a placeholder, not what was eaten (see is_placeholder_weight).
    weight_is_placeholder: bool


class StrengthSet(TypedDict):
    """A row in "Workout Log"."""

    exercise: str | None  # without the superset suffix
    exercise_raw: str | None
    superset: str | None  # "SS1"
    set_type: str | None  # MacroFactor's text, such as "Warm-Up Set"
    weight_kg: float | None
    reps: float | None
    rir: float | None
    base_weight_kg: float | None
    # As the cell has it: the header names no unit, and no export so far has a value.
    duration: str | float | None
    distance_short_m: float | None
    distance_long_km: float | None


class StrengthSession(TypedDict):
    """The rows of "Workout Log" with the same date, workout and duration."""

    date: str | None
    workout: str | None
    duration_s: float | None
    sets: list[StrengthSet]


class MuscleGroupDay(TypedDict):
    """A muscle group's figures on one day, from both "Muscle Groups" sheets."""

    date: str | None
    muscle_group: str
    sets: float | None
    volume_kg: float | None


class ProgramSet(TypedDict):
    """A planned set. Its values are kept as the cells have them, since a program can hold ranges."""

    set_type: str | float | None
    rep_range: str | float | None
    rir: str | float | None
    rest: str | float | None


class ProgramExercise(TypedDict):
    exercise: str | None  # without the superset suffix
    exercise_raw: str | None
    superset: str | None
    skipped: str | None  # "Yes" or "No"
    notes: str | None
    sets: list[ProgramSet]


class ProgramDay(TypedDict):
    name: str | None
    exercises: list[ProgramExercise]  # none on a rest day


class ProgramCycle(TypedDict):
    name: str
    days: list[ProgramDay]


class ProgramBlock(TypedDict):
    name: str | None
    cycles: list[ProgramCycle]


class Program(TypedDict):
    """The program that was active when the file was exported."""

    name: str | None
    cycle_count: str | None
    deload: str | None
    blocks: list[ProgramBlock]


@dataclass
class MacroFactorExport:
    """All that an export holds. A missing sheet leaves its part empty and is not a problem."""

    days: list[NutritionDay] = field(default_factory=list)
    foods: list[FoodRow] = field(default_factory=list)
    sessions: list[StrengthSession] = field(default_factory=list)  # in the file's order
    muscle_groups: list[MuscleGroupDay] = field(default_factory=list)
    program: Program | None = None
    # By sheet; only sheets with a change are listed. A renamed column is in both.
    missing_columns: dict[str, list[str]] = field(default_factory=dict)
    unknown_columns: dict[str, list[str]] = field(default_factory=dict)
    unknown_sheets: list[str] = field(default_factory=list)
    # When the file was made, as "2026-01-05T12:00:00.000000" in the phone's local time. None when the file doesn't say.
    made_at: str | None = None


def read_export(file_bytes: bytes) -> MacroFactorExport:
    """Read every sheet of an export."""
    export = MacroFactorExport()
    with _open(BytesIO(file_bytes)) as wb:
        export.unknown_sheets = [name for name in wb.sheetnames if name not in _KNOWN_SHEETS]
        tables = {name: _read_table(wb, name) for name in _KNOWN_COLUMNS}
        export.program, missing, unknown = _read_program(wb)
    export.made_at = _made_at(file_bytes)
    changes = {name: (table.missing, table.unknown) for name, table in tables.items()}
    changes[PROGRAM_SHEET] = (missing, unknown)
    export.missing_columns = {name: missing for name, (missing, _) in changes.items() if missing}
    export.unknown_columns = {name: unknown for name, (_, unknown) in changes.items() if unknown}
    export.days = _days(tables[QUICK_EXPORT_SHEET])
    export.foods = _foods(tables[FOOD_LOG_SHEET])
    export.sessions = _sessions(tables[WORKOUT_LOG_SHEET])
    export.muscle_groups = _muscle_groups(tables[MUSCLE_SETS_SHEET], tables[MUSCLE_VOLUME_SHEET])
    return export


def read_food_log(file: str | BinaryIO) -> tuple[dict[int, FoodRow], list[str]]:
    """Read only the logged food, by row number in the "Food Log" sheet, and the known columns the sheet lacks.

    For the app: a row without a food name is left out unread, so an odd cell in it can't stop a run.
    """
    with _open(file) as wb:
        table = _read_table(wb, FOOD_LOG_SHEET)
    return {row.row_number: _food(row) for row in table.rows if row.name("Food Name")}, table.missing


def read_daily_expenditure(file: str | BinaryIO) -> dict[str, float]:
    """Read only each day's expenditure from "Quick Export", or its target calories when it has none.

    For the app: no other column is looked at, so an odd cell there can't stop a run.
    """
    with _open(file) as wb:
        table = _read_table(wb, QUICK_EXPORT_SHEET)
    expenditure: dict[str, float] = {}
    for row in table.rows:
        try:
            day = row.date("Date")
        except MacroFactorError:
            continue  # not a day, such as a row with averages
        kcal = row.number("Expenditure") or row.number("Target Calories (kcal)")
        if day and kcal:
            expenditure[day] = kcal
    return expenditure


def export_key(file_bytes: bytes, export: MacroFactorExport) -> str | None:
    """S3 key for an export: its first and last date and a hash of the file.

    The dates are those of the logged food, or of the other sheets when there is none
    (a strength-only export). The same file always gets the same key, whatever it is
    called locally. None when no sheet has a date.
    """
    dates = [food["date"] for food in export.foods if food["food_name"] and food["date"]]
    if not dates:
        dates = [row["date"] for row in (*export.days, *export.sessions) if row["date"]]
    if not dates:
        return None
    digest = hashlib.sha256(file_bytes).hexdigest()[:8]
    return f"{EXPORTS_PREFIX}{min(dates)}_{max(dates)}_{digest}.xlsx"


def is_placeholder_weight(
    serving_weight_g: float, total_weight_g: float, protein_g: float, fat_g: float, carbs_g: float,
) -> bool:
    """Whether an entry's weight is MacroFactor's 100 g placeholder for a photo-logged meal."""
    return (
        serving_weight_g == PLACEHOLDER_SERVING_G
        and protein_g + fat_g + carbs_g > PLACEHOLDER_MACRO_MARGIN * total_weight_g
    )


def is_partly_logged(logged_kcal: float, expenditure_kcal: float | None) -> bool:
    """Whether a last day was still being logged. Without an expenditure it counts as a full day."""
    return expenditure_kcal is not None and logged_kcal < PARTIAL_DAY_SHARE * expenditure_kcal


def split_superset(raw: str) -> tuple[str, str | None]:
    """Split "Test Row ∈ SS1" into the exercise and its superset; without a suffix the superset is None."""
    name, _, superset = (part.strip() for part in raw.rpartition("∈"))
    return (name, superset) if name and superset else (raw.strip(), None)


@contextmanager
def _open(file: str | BinaryIO) -> Iterator[Workbook]:
    wb = openpyxl.load_workbook(file, read_only=True)
    try:
        yield wb
    finally:
        wb.close()


def _made_at(file_bytes: bytes) -> str | None:
    """Read from the file itself: openpyxl gives the current time when the file has none."""
    with ZipFile(BytesIO(file_bytes)) as parts:
        if "docProps/core.xml" not in parts.namelist():
            return None
        properties = ElementTree.fromstring(parts.read("docProps/core.xml"))
    text = properties.findtext("{http://purl.org/dc/terms/}created", "")
    try:
        # A zone, if there is one, is dropped: the time counts as it reads.
        return datetime.fromisoformat(text.strip()).replace(tzinfo=None).isoformat(timespec="microseconds")
    except ValueError:
        return None


def _is_blank(cell: object) -> bool:
    return cell is None or (isinstance(cell, str) and not cell.strip())


def _any_value(rows: Iterable[tuple[object, ...]]) -> bool:
    return any(not _is_blank(cell) for row in rows for cell in row)


def _text(cell: object) -> str | None:
    return None if _is_blank(cell) else str(cell)


def _number_or_text(cell: object) -> str | float | None:
    if _is_blank(cell):
        return None
    return float(cell) if isinstance(cell, (int, float)) else str(cell)


@dataclass
class _Row:
    """A row that holds at least one value, with its cells by column name."""

    sheet: str
    row_number: int
    cells: dict[str, object]

    def text(self, column: str) -> str | None:
        return _text(self.cells.get(column))

    def name(self, column: str) -> str | None:
        text = self.text(column)
        return text.strip() if text is not None else None

    def number(self, column: str) -> float | None:
        cell = self.cells.get(column)
        if _is_blank(cell):
            return None
        try:
            number = float(cell)
        except (TypeError, ValueError):
            raise self._error(column, "a number") from None
        if not math.isfinite(number):  # float() also takes the texts "NaN" and "inf"
            raise self._error(column, "a number")
        return number

    def number_or_text(self, column: str) -> str | float | None:
        return _number_or_text(self.cells.get(column))

    def date(self, column: str) -> str | None:
        cell = self.cells.get(column)
        if _is_blank(cell):
            return None
        # A date cell's text starts with its ISO date too.
        try:
            return date.fromisoformat(str(cell).strip()[:10]).isoformat()
        except ValueError:
            raise self._error(column, "a date") from None

    def _error(self, column: str, expected: str) -> MacroFactorError:
        return MacroFactorError(f'{self.sheet}, row {self.row_number}: "{column}" is not {expected}')


@dataclass
class _Table:
    columns: list[str] = field(default_factory=list)
    rows: list[_Row] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)


def _read_table(wb: Workbook, sheet: str) -> _Table:
    """A sheet with one header row. Without the sheet, or when it is empty, there is no data and nothing to report."""
    if sheet not in wb.sheetnames:
        return _Table()
    rows = wb[sheet].iter_rows(values_only=True)
    columns: dict[str, int] = {}
    for index, cell in enumerate(next(rows, ())):
        if not _is_blank(cell):
            columns.setdefault(str(cell).strip(), index)
    known = _KNOWN_COLUMNS[sheet]
    if not columns:
        return _Table(missing=list(known) if _any_value(rows) else [])
    return _Table(
        columns=list(columns),
        rows=[
            _Row(sheet, number, {name: row[index] for name, index in columns.items() if index < len(row)})
            for number, row in enumerate(rows, start=2)
            if not all(_is_blank(cell) for cell in row)
        ],
        missing=[name for name in known if name not in columns],
        unknown=[name for name in columns if name not in known],
    )


def _days(table: _Table) -> list[NutritionDay]:
    return [
        NutritionDay(
            date=row.date("Date"),
            expenditure_kcal=row.number("Expenditure"),
            trend_weight_kg=row.number("Trend Weight (kg)"),
            weight_kg=row.number("Weight (kg)"),
            calories_kcal=row.number("Calories (kcal)"),
            protein_g=row.number("Protein (g)"),
            fat_g=row.number("Fat (g)"),
            carbs_g=row.number("Carbs (g)"),
            target_calories_kcal=row.number("Target Calories (kcal)"),
            target_protein_g=row.number("Target Protein (g)"),
            target_fat_g=row.number("Target Fat (g)"),
            target_carbs_g=row.number("Target Carbs (g)"),
            steps=row.number("Steps"),
        )
        for row in table.rows
    ]


def _foods(table: _Table) -> list[FoodRow]:
    return [_food(row) for row in table.rows]


def _food(row: _Row) -> FoodRow:
    serving_qty = row.number("Serving Qty")
    serving_weight_g = row.number("Serving Weight (g)")
    total_weight_g = None if serving_qty is None or serving_weight_g is None else serving_qty * serving_weight_g
    protein_g, fat_g, carbs_g = row.number("Protein (g)"), row.number("Fat (g)"), row.number("Carbs (g)")
    return FoodRow(
        date=row.date("Date"),
        time=row.text("Time"),
        food_name=row.name("Food Name"),
        serving_size=row.text("Serving Size"),
        serving_qty=serving_qty,
        serving_weight_g=serving_weight_g,
        total_weight_g=total_weight_g,
        calories_kcal=row.number("Calories (kcal)"),
        protein_g=protein_g,
        fat_g=fat_g,
        carbs_g=carbs_g,
        fiber_g=row.number("Fiber (g)"),
        weight_is_placeholder=is_placeholder_weight(
            serving_weight_g or 0.0, total_weight_g or 0.0, protein_g or 0.0, fat_g or 0.0, carbs_g or 0.0,
        ),
    )


def _sessions(table: _Table) -> list[StrengthSession]:
    sessions: dict[tuple, StrengthSession] = {}
    for row in table.rows:
        key = (row.date("Date"), row.text("Workout"), row.number("Workout Duration"))
        if key not in sessions:
            sessions[key] = StrengthSession(date=key[0], workout=key[1], duration_s=key[2], sets=[])
        sessions[key]["sets"].append(_strength_set(row))
    return list(sessions.values())


def _strength_set(row: _Row) -> StrengthSet:
    raw = row.text("Exercise")
    exercise, superset = split_superset(raw) if raw is not None else (None, None)
    return StrengthSet(
        exercise=exercise,
        exercise_raw=raw,
        superset=superset,
        set_type=row.text("Set Type"),
        weight_kg=row.number("Weight (kg)"),
        reps=row.number("Reps"),
        rir=row.number("RIR"),
        base_weight_kg=row.number("Exercise Base Weight (kg)"),
        duration=row.number_or_text("Duration"),
        distance_short_m=row.number("Distance short (m)"),
        distance_long_km=row.number("Distance long (km)"),
    )


def _muscle_groups(sets: _Table, volume: _Table) -> list[MuscleGroupDay]:
    sets_by_day = {row.date("Date"): row for row in sets.rows}
    volume_by_day = {row.date("Date"): row for row in volume.rows}
    groups = [g for g in _MUSCLE_GROUPS if f"{g} (sets)" in sets.columns or f"{g} (kg)" in volume.columns]

    def figure(row: _Row | None, column: str) -> float | None:
        return row.number(column) if row is not None else None

    return [
        MuscleGroupDay(
            date=day,
            muscle_group=group,
            sets=figure(sets_by_day.get(day), f"{group} (sets)"),
            volume_kg=figure(volume_by_day.get(day), f"{group} (kg)"),
        )
        for day in sets_by_day | volume_by_day
        for group in groups
    ]


def _read_program(wb: Workbook) -> tuple[Program | None, list[str], list[str]]:
    """The program with the missing and unknown labels and columns. No cell here is an error."""
    if PROGRAM_SHEET not in wb.sheetnames:
        return None, [], []
    rows = wb[PROGRAM_SHEET].iter_rows(values_only=True)
    labels: dict[str, str | None] = {}
    for cell in next(rows, ()):
        if not _is_blank(cell):
            label, _, value = str(cell).partition(":")
            labels.setdefault(label.strip(), value.strip() or None)
    if not labels:
        return None, list(_PROGRAM_LABELS) if _any_value(rows) else [], []
    # Dicts as ordered sets: every cycle repeats its columns, and each name is reported once.
    missing = dict.fromkeys(label for label in _PROGRAM_LABELS if label not in labels)
    unknown = dict.fromkeys(label for label in labels if label not in _PROGRAM_LABELS)

    blocks: list[ProgramBlock] = []
    cycle: ProgramCycle | None = None
    columns: dict[str, int] = {}
    for row in rows:
        first = (_text(row[0]) or "").strip() if row else ""
        if _PROGRAM_BLOCK.fullmatch(first):
            blocks.append(ProgramBlock(name=first, cycles=[]))
            cycle = None
        elif _PROGRAM_CYCLE.fullmatch(first):
            cycle = ProgramCycle(name=first, days=[])
            if not blocks:
                blocks.append(ProgramBlock(name=None, cycles=[]))
            blocks[-1]["cycles"].append(cycle)
            columns = {}
            for index, cell in enumerate(row[1:], start=1):
                if not _is_blank(cell):
                    columns.setdefault(str(cell).strip(), index)
            set_columns = [f"Set {n} {part}" for n in _set_numbers(columns) for part in _PROGRAM_SET_PARTS]
            known = [*_PROGRAM_COLUMNS, *set_columns]
            missing |= dict.fromkeys(name for name in known if name not in columns)
            unknown |= dict.fromkeys(name for name in columns if name not in known)
        elif cycle is not None:
            if first:
                cycle["days"].append(ProgramDay(name=first, exercises=[]))
            if not all(_is_blank(cell) for cell in row[1:]):
                if not cycle["days"]:
                    cycle["days"].append(ProgramDay(name=None, exercises=[]))
                cells = {name: row[index] for name, index in columns.items() if index < len(row)}
                cycle["days"][-1]["exercises"].append(_program_exercise(cells))

    program = Program(
        name=labels.get("Program"), cycle_count=labels.get("Cycles"), deload=labels.get("Deload"), blocks=blocks,
    )
    return program if program["name"] or blocks else None, list(missing), list(unknown)


def _set_numbers(columns: Iterable[str]) -> list[int]:
    """The sets a program's columns name. How many there are depends on the program."""
    return sorted({int(match[1]) for name in columns if (match := _PROGRAM_SET_COLUMN.fullmatch(name))})


def _program_exercise(cells: dict[str, object]) -> ProgramExercise:
    raw = _text(cells.get("Exercise"))
    exercise, superset = split_superset(raw) if raw is not None else (None, None)
    sets = [
        ProgramSet(
            set_type=_number_or_text(cells.get(f"Set {n} Type")),
            rep_range=_number_or_text(cells.get(f"Set {n} Rep Range")),
            rir=_number_or_text(cells.get(f"Set {n} RIR")),
            rest=_number_or_text(cells.get(f"Set {n} Rest")),
        )
        for n in _set_numbers(cells)
    ]
    return ProgramExercise(
        exercise=exercise,
        exercise_raw=raw,
        superset=superset,
        skipped=_text(cells.get("Skipped")),
        notes=_text(cells.get("Notes")),
        sets=[planned for planned in sets if any(value is not None for value in planned.values())],
    )
