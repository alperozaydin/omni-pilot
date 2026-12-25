"""Shared builders for tests."""
from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from datetime import datetime

import openpyxl

from omni_pilot.enricher import CustomFoodMatch, EnrichmentResult, LowConfidenceMatch
from omni_pilot.matcher import UsdaMacros

# The header rows MacroFactor writes, spelled out here and not imported from
# the reader: a typo in its lists must fail a test.
NUTRIENT_HEADERS = [
    "Alcohol (g)", "B12, Cobalamin (mcg)", "B1, Thiamine (mg)", "B2, Riboflavin (mg)", "B3, Niacin (mg)",
    "B5, Pantothenic Acid (mg)", "B6, Pyridoxine (mg)", "Caffeine (mg)", "Calcium (mg)", "Cholesterol (mg)",
    "Choline (mg)", "Copper (mg)", "Cysteine (g)", "Monounsaturated Fat (g)", "Polyunsaturated Fat (g)",
    "Saturated Fat (g)", "Trans Fat (g)", "Fiber (g)", "Folate (mcg)", "Histidine (g)", "Iron (mg)",
    "Isoleucine (g)", "Leucine (g)", "Lysine (g)", "Magnesium (mg)", "Manganese (mg)", "Methionine (g)",
    "Omega-3 ALA (g)", "Omega-3 DHA (g)", "Omega-3 EPA (g)", "Omega-3 (g)", "Omega-6 (g)", "Phenylalanine (g)",
    "Phosphorus (mg)", "Potassium (mg)", "Selenium (mcg)", "Sodium (mg)", "Starch (g)", "Sugars (g)",
    "Sugars Added (g)", "Threonine (g)", "Tryptophan (g)", "Tyrosine (g)", "Valine (g)", "Vitamin A (mcg)",
    "Vitamin C (mg)", "Vitamin D (mcg)", "Vitamin E (mg)", "Vitamin K (mcg)", "Water (g)", "Zinc (mg)",
]
FOOD_LOG_HEADERS = [
    "Date", "Time", "Food Name", "Serving Size", "Serving Qty", "Serving Weight (g)",
    "Calories (kcal)", "Fat (g)", "Carbs (g)", "Protein (g)", *NUTRIENT_HEADERS,
]
QUICK_EXPORT_HEADERS = [
    "Date", "Expenditure", "Trend Weight (kg)", "Weight (kg)", "Calories (kcal)", "Protein (g)", "Fat (g)",
    "Carbs (g)", "Target Calories (kcal)", "Target Protein (g)", "Target Fat (g)", "Target Carbs (g)", "Steps",
    *NUTRIENT_HEADERS,
]
WORKOUT_LOG_HEADERS = [
    "Date", "Workout Duration", "Workout", "Exercise", "Exercise Base Weight (kg)", "Set Type", "Weight (kg)",
    "Reps", "RIR", "Duration", "Distance short (m)", "Distance long (km)",
]
MUSCLE_GROUPS = [
    "Chest", "Quads", "Upper Back", "Glutes", "Lats", "Hamstrings", "Biceps", "Triceps", "Front Delts",
    "Side Delts", "Lower Back", "Abs", "Calves", "Upper Traps", "Rear Delts", "Forearms", "Obliques",
    "Abductors", "Adductors", "Neck", "Tibialis", "Serratus",
]


def enrichment(
    profiles: dict[str, dict[str, float | None]] | None = None,
    *,
    skipped: Iterable[str] = (),
    not_in_usda: Iterable[str] = (),
    lookup_failed: Iterable[str] = (),
    untranslated: Iterable[str] = (),
    low_confidence: dict[str, LowConfidenceMatch] | None = None,
    custom: dict[str, CustomFoodMatch] | None = None,
    matched_macros: dict[str, UsdaMacros] | None = None,
) -> EnrichmentResult:
    """Build an EnrichmentResult, defaulting the parts a test doesn't care about."""
    return {
        "profiles": dict(profiles or {}),
        "skipped": set(skipped),
        "not_in_usda": set(not_in_usda),
        "lookup_failed": set(lookup_failed),
        "untranslated": set(untranslated),
        "low_confidence": dict(low_confidence or {}),
        "custom": dict(custom or {}),
        "matched_macros": dict(matched_macros or {}),
    }


def food_entry(
    food_name: str,
    total_weight_g: float = 100.0,
    date: str = "2026-08-01",
    *,
    calories_kcal: float = 100.0,
    protein_g: float = 10.0,
    fat_g: float = 5.0,
    carbs_g: float = 15.0,
    weight_is_placeholder: bool = False,
) -> dict:
    """Build a parsed food-log entry with the fields the pipeline reads."""
    return {
        "date": date,
        "food_name": food_name,
        "total_weight_g": total_weight_g,
        "calories_kcal": calories_kcal,
        "protein_g": protein_g,
        "fat_g": fat_g,
        "carbs_g": carbs_g,
        "weight_is_placeholder": weight_is_placeholder,
    }


def sheet(headers: list[str], *rows: dict[str, object]) -> list[list]:
    """A sheet's rows: the headers, then one row per dict of cells by header (None where it has none)."""
    for row in rows:
        for header in row:
            if header not in headers:
                raise KeyError(header)
    return [list(headers), *([row.get(header) for header in headers] for row in rows)]


def write_workbook(path, sheets: dict[str, list[list]]) -> str:
    """Write a workbook with the given sheets, in the given order."""
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for row in rows:
            ws.append(row)
    wb.save(path)
    return str(path)


def write_food_log(path, rows: list[list], headers: list[str] = FOOD_LOG_HEADERS) -> str:
    """Write a "Food Log" sheet in MacroFactor's column layout, one list per food row."""
    return write_workbook(path, {"Food Log": [headers, *rows]})


def write_strength_export(path) -> str:
    """Write a MacroFactor export with strength data only: no "Food Log" and no "Quick Export" sheet."""
    return write_workbook(path, {"Workout Log": sheet(WORKOUT_LOG_HEADERS, {
        "Date": "2026-10-04", "Workout Duration": 3000.0, "Workout": "Test Workout", "Exercise": "Test Squat",
        "Set Type": "Standard Set", "Weight (kg)": 50, "Reps": 8, "RIR": 2.0,
    })})


def write_example_export(path) -> str:
    """Write a small export of two fully logged days: four food entries, three foods."""
    return write_workbook(path, {
        "Quick Export": sheet(
            QUICK_EXPORT_HEADERS,
            {"Date": datetime(2026, 8, 1), "Expenditure": 500.0},
            {"Date": datetime(2026, 8, 2), "Expenditure": 500.0},
        ),
        "Food Log": [
            FOOD_LOG_HEADERS,
            ["2026-08-01", "08:00", "Boiled Eggs", "egg", 3, 56, 260.0, 17.8, 1.8, 21.2],
            ["2026-08-01", "13:00", "Rice, Cooked", "g", 200, 1, 260.0, 0.6, 56.0, 5.4],
            ["2026-08-02", "08:00", "Boiled Eggs", "egg", 2, 56, 174.0, 11.9, 1.2, 14.1],
            ["2026-08-02", "20:00", "Quick Add", "serving", 1, 0, 300.0, 10.0, 40.0, 12.0],
        ],
    })


def food_row(
    food_name: str | None, fiber: float | None = None, columns: int = 61, date: str = "2026-10-04"
) -> list:
    """A food row as wide as a real export, with the fiber cell set (None leaves it empty)."""
    row = [date, "12:00", food_name, "g", 100, 1, 50.0, 1.0, 10.0, 2.0] + [None] * (columns - 10)
    if fiber is not None:
        row[27] = fiber
    return row


def food_db(
    foods: dict[str, dict | None] | None = None,
    texts: dict[str, str] | None = None,
    ingredients: dict[int, dict] | None = None,
) -> bytes:
    """A database file: matches by food (None leaves one out), lookup texts by food, ingredients by FDC ID."""

    def rows(entries: Iterable[dict]) -> dict[str, dict]:
        return {str(i): entry for i, entry in enumerate(entries, start=1)}

    matches = {food: match for food, match in (foods or {}).items() if match is not None}
    return json.dumps({
        "translations": rows({"german": food, "english": text} for food, text in (texts or {}).items()),
        "_default": rows({"original_name": food, **match} for food, match in matches.items()),
        "usda_foods": rows({"fdc_id": fdc_id, **entry} for fdc_id, entry in (ingredients or {}).items()),
    }).encode()


def entries_by_key(body: bytes, table: str, key: str) -> dict:
    """A database table's entries by the value of `key`, without that field."""
    entries = json.loads(body).get(table, {}).values()
    return {entry[key]: {k: v for k, v in entry.items() if k != key} for entry in entries}


def foods_of(body: bytes) -> dict[str, dict]:
    return entries_by_key(body, "_default", "original_name")


def texts_of(body: bytes) -> dict[str, str]:
    return {food: entry["english"] for food, entry in entries_by_key(body, "translations", "german").items()}


class FakeS3Client:
    """In-memory stand-in for `omni_pilot.s3.S3Client`, mirroring its interface.

    `objects` maps key -> (body, etag). Every call is recorded in `calls` as
    `(operation, key)`; puts also land in `puts` with their conditions. Set
    `fail_get_on` to a key to make that `get` raise `S3Error("network")`, and
    `on_put` to a function that gets the key of each `put` before its conditions
    are checked, as if another device wrote to S3 just then.
    """

    def __init__(self, objects: dict[str, tuple[bytes, str]] | None = None, bucket: str = "test-bucket"):
        from types import SimpleNamespace

        self.config = SimpleNamespace(bucket=bucket)
        self.objects: dict[str, tuple[bytes, str]] = dict(objects or {})
        self.calls: list[tuple[str, str]] = []
        self.puts: list[dict] = []
        self.fail_get_on: str | None = None
        self.on_put: Callable[[str], None] | None = None
        self._counter = 0

    def get(self, key: str) -> tuple[bytes, str] | None:
        from omni_pilot.s3 import S3Error

        self.calls.append(("get", key))
        if key == self.fail_get_on:
            raise S3Error("network", "S3 not reachable")
        return self.objects.get(key)

    def put(
        self, key: str, body: bytes, *, if_match: str | None = None, if_none_match: bool = False
    ) -> str:
        from omni_pilot.s3 import S3Error

        self.calls.append(("put", key))
        self.puts.append({"key": key, "body": body, "if_match": if_match, "if_none_match": if_none_match})
        if self.on_put is not None:
            self.on_put(key)
        stored = self.objects.get(key)
        if if_none_match and stored is not None:
            raise S3Error("conflict", f"{key} exists")
        if if_match is not None and (stored is None or stored[1] != if_match):
            raise S3Error("conflict", f"{key} changed")
        self._counter += 1
        etag = f'"put-{self._counter}"'
        self.objects[key] = (body, etag)
        return etag

    def list(self, prefix: str) -> list[str]:
        self.calls.append(("list", prefix))
        return sorted(k for k in self.objects if k.startswith(prefix))
