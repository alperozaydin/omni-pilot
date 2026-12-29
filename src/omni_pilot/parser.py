"""What the app needs from a MacroFactor xlsx export, on top of the shared reader (macrofactor.py)."""
from __future__ import annotations

import logging
import os
import sys
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import TypedDict

import yaml

from omni_pilot.macrofactor import (
    FOOD_LOG_SHEET,
    NEEDED_FOOD_COLUMNS,
    MacroFactorError,
    read_food_log,
)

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
    # total_weight_g is a placeholder, not what was eaten (see macrofactor.is_placeholder_weight).
    weight_is_placeholder: bool


class MissingColumnsError(MacroFactorError):
    """The Food Log lacks a column the analysis needs, most likely because MacroFactor renamed it."""


@contextmanager
def _naming(xlsx_path: str) -> Iterator[None]:
    """Put the export's path in front of the reader's error message."""
    try:
        yield
    except MacroFactorError as e:
        raise type(e)(f"{xlsx_path}: {e}") from e


def parse_food_log(xlsx_path: str) -> list[FoodEntry]:
    """Parse the 'Food Log' sheet from a MacroFactor export.

    Returns a list of FoodEntry dicts. Skips rows with no food name.
    An export without the sheet (strength data only) gives an empty list.
    Raises MissingColumnsError when a column the analysis needs is missing.
    """
    with _naming(xlsx_path):
        rows, missing = read_food_log(xlsx_path)
        needed = [f'"{column}"' for column in missing if column in NEEDED_FOOD_COLUMNS]
        if needed:
            columns = "column" if len(needed) == 1 else "columns"
            raise MissingColumnsError(
                f"the {FOOD_LOG_SHEET} sheet has no {columns} {', '.join(needed)} (renamed by MacroFactor?)"
            )

    entries: list[FoodEntry] = []
    for row in rows:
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


def parse_food_logs(paths: Iterable[str]) -> list[list[FoodEntry]]:
    """Parse several exports, one list of entries per export.

    An export that lacks a needed column is skipped and named on stderr: a file from the
    phone must not stop everything that reads all of them.
    """
    logs = []
    for path in paths:
        try:
            logs.append(parse_food_log(path))
        except MissingColumnsError as e:
            print(f"Skipped {e}", file=sys.stderr)
    return logs


def food_names_in_exports(paths: Iterable[str]) -> set[str]:
    """The unique food names logged in any of the given MacroFactor exports."""
    return {entry["food_name"] for log in parse_food_logs(paths) for entry in log}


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
        except (OSError, ValueError, yaml.YAMLError) as e:  # ValueError: no UTF-8, or a date that doesn't exist
            existing_file_data = None
            # Only the kind of error, because its text can quote the file
            logger.warning("%s can't be read (%s) and is written again.",
                           os.path.basename(output_path), type(e).__name__)
        if isinstance(existing_file_data, dict) and existing_file_data.get("mappings") == merged:
            return False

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

