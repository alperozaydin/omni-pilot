"""What the app needs from a MacroFactor xlsx export, on top of the shared reader (macrofactor.py)."""
from __future__ import annotations

import logging
import os
from collections import defaultdict
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import TypedDict

import openpyxl
import yaml

from omni_pilot.macrofactor import FOOD_LOG_SHEET, MacroFactorError, read_food_log, read_quick_export
from omni_pilot.macrofactor import is_placeholder_weight as is_placeholder_weight

logger = logging.getLogger(__name__)


class FoodEntry(TypedDict):
    date: str
    time: str
    food_name: str
    serving_size: str
    serving_qty: float
    serving_weight_g: float
    total_weight_g: float
    calories_kcal: float
    protein_g: float
    fat_g: float
    carbs_g: float
    # MacroFactor's own fiber figure for this entry; None when the cell is empty.
    fiber_g: float | None
    # total_weight_g is a placeholder, not what was eaten (see is_placeholder_weight).
    weight_is_placeholder: bool


class LastDayCheck(TypedDict):
    date: str
    logged_kcal: float
    # The day's MacroFactor expenditure (TDEE); None when the export has none for it.
    expenditure_kcal: float | None
    # Logged under PARTIAL_DAY_SHARE of the expenditure: the day was still being logged.
    partial: bool


# A last day logged under this share of its expenditure is taken as still in progress.
# Full days in the exports so far reached at least 79%; the partly logged last
# days 47% and 52% (a lunch-time export), which a cutoff of half let through.
PARTIAL_DAY_SHARE = 0.7

# "Food Log" columns the analysis can't do without. Any other missing column counts as empty.
_NEEDED_COLUMNS = (
    "Date", "Food Name", "Serving Qty", "Serving Weight (g)", "Calories (kcal)", "Fat (g)", "Carbs (g)", "Protein (g)",
)


@contextmanager
def _naming(xlsx_path: str) -> Iterator[None]:
    """Put the export's path in front of the reader's error message."""
    try:
        yield
    except MacroFactorError as e:
        raise MacroFactorError(f"{xlsx_path}: {e}") from e


def has_food_log(xlsx_path: str) -> bool:
    """Whether a MacroFactor export has a "Food Log" sheet; a strength-only export has none."""
    wb = openpyxl.load_workbook(xlsx_path, read_only=True)
    try:
        return FOOD_LOG_SHEET in wb.sheetnames
    finally:
        wb.close()


def parse_food_log(xlsx_path: str) -> list[FoodEntry]:
    """Parse the 'Food Log' sheet from a MacroFactor export.

    Returns a list of FoodEntry dicts. Skips rows with no food name.
    An export without the sheet (strength data only) gives an empty list.
    Raises MacroFactorError when a column the analysis needs is missing.
    """
    with _naming(xlsx_path):
        rows, missing = read_food_log(xlsx_path)
        needed = [f'"{column}"' for column in missing if column in _NEEDED_COLUMNS]
        if needed:
            columns = "column" if len(needed) == 1 else "columns"
            raise MacroFactorError(
                f"the {FOOD_LOG_SHEET} sheet has no {columns} {', '.join(needed)} (renamed by MacroFactor?)"
            )

    entries: list[FoodEntry] = []
    for row_number, row in enumerate(rows, start=2):
        if not row["food_name"]:
            continue
        if row["food_name"] == "Quick Add":
            logger.warning(
                "Row %d: 'Quick Add' entry skipped for micro analysis "
                "(no food name to look up).",
                row_number,
            )
        entries.append(FoodEntry(
            date=row["date"] or "",
            time=row["time"] or "",
            food_name=row["food_name"],
            serving_size=row["serving_size"] or "",
            serving_qty=row["serving_qty"] or 0.0,
            serving_weight_g=row["serving_weight_g"] or 0.0,
            total_weight_g=row["total_weight_g"] or 0.0,
            calories_kcal=row["calories_kcal"] or 0.0,
            protein_g=row["protein_g"] or 0.0,
            fat_g=row["fat_g"] or 0.0,
            carbs_g=row["carbs_g"] or 0.0,
            fiber_g=row["fiber_g"],
            weight_is_placeholder=row["weight_is_placeholder"],
        ))
    return entries


def parse_daily_expenditure(xlsx_path: str) -> dict[str, float]:
    """Read each day's calorie expenditure from the "Quick Export" sheet, keyed by ISO date.

    Uses Expenditure (MacroFactor's TDEE estimate), falling back to Target Calories;
    a day with neither is left out. An export without the sheet gives an empty dict.
    """
    with _naming(xlsx_path):
        days = read_quick_export(xlsx_path)
    expenditure: dict[str, float] = {}
    for day in days:
        kcal = day["expenditure_kcal"] or day["target_calories_kcal"]
        if day["date"] and kcal:
            expenditure[day["date"]] = kcal
    return expenditure


def check_last_day(entries: list[FoodEntry], daily_expenditure: dict[str, float]) -> LastDayCheck | None:
    """Check whether the export's last day was logged only in part (BAR-87).

    An export taken mid-day holds a half-logged last day that would pull every
    average down. That day is partial when its logged calories (every entry,
    Quick Add included) stay under PARTIAL_DAY_SHARE of its expenditure. Without
    an expenditure figure the day counts. Returns None when there are fewer than
    two days, since leaving out the only day would leave nothing to analyse.
    """
    logged_kcal: dict[str, float] = defaultdict(float)
    for entry in entries:
        logged_kcal[entry["date"]] += entry["calories_kcal"]
    if len(logged_kcal) < 2:
        return None

    last_day = max(logged_kcal)
    expenditure = daily_expenditure.get(last_day)
    return LastDayCheck(
        date=last_day,
        logged_kcal=logged_kcal[last_day],
        expenditure_kcal=expenditure,
        partial=expenditure is not None and logged_kcal[last_day] < PARTIAL_DAY_SHARE * expenditure,
    )


def extract_unique_foods(entries: list[FoodEntry]) -> list[str]:
    """Extract sorted list of unique food names from parsed entries."""
    return sorted({e["food_name"] for e in entries})


def food_names_in_exports(paths: Iterable[str]) -> set[str]:
    """The unique food names logged in any of the given MacroFactor exports."""
    names: set[str] = set()
    logging.disable(logging.WARNING)  # the parser warns about every "Quick Add" row
    try:
        for path in paths:
            names.update(extract_unique_foods(parse_food_log(path)))
    finally:
        logging.disable(logging.NOTSET)
    return names


def generate_food_mappings(
    foods: list[str],
    existing_mappings: dict[str, str],
    output_path: str,
) -> bool:
    """Generate or merge food_mappings.yaml.

    Only foods with valid non-empty mappings are saved.
    Returns True if the file was created or updated, False if it was already up to date.
    """
    merged: dict[str, str] = {}
    for food in sorted(foods):
        if food in existing_mappings and existing_mappings[food] and str(existing_mappings[food]).strip():
            merged[food] = str(existing_mappings[food]).strip()

    # Also preserve any existing non-empty mappings not in the current food list
    for food, mapping in existing_mappings.items():
        if food not in merged and mapping and str(mapping).strip():
            merged[food] = str(mapping).strip()

    if os.path.exists(output_path):
        try:
            with open(output_path) as f:
                existing_file_data = yaml.safe_load(f)
            if isinstance(existing_file_data, dict) and existing_file_data.get("mappings") == merged:
                return False
        except Exception:
            pass

    data = {
        "mappings": merged,
    }

    header = (
        "# Written by Omni Pilot: hand edits are overwritten on the next run.\n"
        "# To change a food's USDA lookup text: make update-mapping FOOD=\"...\" QUERY=\"...\"\n"
        "# (without make: python -m omni_pilot.cli update-mapping \"FOOD\" \"QUERY\").\n"
        "# QUERY=skip leaves a food out of the micronutrient analysis.\n\n"
    )

    parent = os.path.dirname(output_path)
    if parent:
        os.makedirs(parent, exist_ok=True)

    with open(output_path, "w") as f:
        f.write(header)
        yaml.dump(data, f, default_flow_style=False, allow_unicode=True, sort_keys=False)

    return True

