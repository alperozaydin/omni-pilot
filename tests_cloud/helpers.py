"""Made-up Watch Workout files, MacroFactor exports and other builders for the cloud tests."""
from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from urllib.parse import quote_plus
from zipfile import ZipFile, ZipInfo

import openpyxl
import yaml
from botocore.exceptions import ClientError

from omni_pilot.enricher import MATCH_VERSION, USDA_NUTRIENT_MAP
from omni_pilot_cloud import (
    FOOD_DB_KEY,
    MAPPINGS_KEY,
    RANGES_KEY,
    RECIPES_KEY,
    SUPPLEMENTS_KEY,
    TRIGGER_PREFIXES,
    health_index,
)
from omni_pilot_cloud.config_files import read_config, replace_config
from omni_pilot_cloud.export_file import read_export_file
from omni_pilot_cloud.export_index import add_export
from omni_pilot_cloud.food_catalog import read_food_files, update_catalog
from omni_pilot_cloud.food_lookup import Lookups
from omni_pilot_cloud.open_problems import Problem
from omni_pilot_cloud.server.index_copy import IndexConnection
from omni_pilot_cloud.workout_file import read_workout
from tests.helpers import FOOD_LOG_HEADERS, MUSCLE_GROUPS, QUICK_EXPORT_HEADERS, WORKOUT_LOG_HEADERS, sheet


def _statistics(n: float) -> dict:
    return {
        "heartRate": {"unit": "count/min", "average": n + 0.1, "min": n + 0.2, "max": n + 0.3},
        "distanceWalkingRunning": {"unit": "m", "sum": n + 0.4},
        "runningPower": {"unit": "W", "average": n + 0.5, "mostRecent": n + 0.6},
    }


def _zones(n: float) -> list[dict]:
    return [{
        "metric": "heartRate", "unit": "count/min", "source": "apple", "configurationSource": "system",
        "zones": [
            {"index": 0, "max": n + 0.1, "seconds": n + 0.2},
            {"index": 1, "min": n + 0.1, "max": n + 0.3, "seconds": n + 0.4},
            {"index": 2, "min": n + 0.3, "seconds": n + 0.5},
        ],
    }]


def _events(n: float) -> list[dict]:
    return [{"type": f"event-{n}", "t": n + 0.1, "durationSeconds": n + 0.2, "metadata": {"key": f"event-note-{n}"}}]


def watch_document() -> dict:
    """A file with every field the watch app can write. Real files leave out what the workout doesn't have."""
    return {
        "schemaVersion": 1,
        "exportedAt": "2026-01-05T09:30:00+01:00",
        "exporter": {"app": "Test Exporter", "version": "9.8"},
        "conventions": {"t": "left out: convention"},
        "workout": {
            "id": "TEST-1", "activityType": "running", "activityTypeRaw": 37,
            "start": "2026-01-05T07:00:00+01:00", "end": "2026-01-05T07:41:00+01:00", "timeZone": "Europe/Berlin",
            "durationSeconds": 2400.5, "elapsedSeconds": 2460.25, "indoor": False,
            "swimmingLocationType": "pool", "lapLengthMeters": 25.5,
            "source": {
                "name": "Test Watch", "bundleId": "test.bundle", "version": "5.4", "productType": "Test1,1",
                "osVersion": "3.2.1",
            },
            "device": {
                "name": "Device N", "manufacturer": "Device M", "model": "Device O",
                "hardwareVersion": "Device H", "softwareVersion": "Device S",
            },
            "statistics": _statistics(1000),
            "weather": {"temperatureCelsius": 4.25, "humidityPercent": 8300, "condition": "cloudy"},
            "elevation": {"ascendedMeters": 31.5, "descendedMeters": 29.5},
            "averageMETs": 7.75, "averageSpeedMetersPerSecond": 2.625, "maximumSpeedMetersPerSecond": 3.875,
            "effort": {"rated": 6, "estimated": 5.5},
            "metadata": {
                "HKWeatherHumidity": {"unit": "%", "value": 8300}, "HKTimeZone": "Europe/Berlin",
                "custom": ["deep", {"flag": True}],
            },
        },
        "athlete": {
            "ageAtWorkout": 91, "biologicalSex": "notSet", "bodyMassKg": 123.5, "heightCm": 211,
            "restingHeartRate": 99, "vo2Max": 11.5, "cyclingFTPWatts": 77.5,
        },
        "zones": _zones(2000),
        "activities": [
            {
                "activityType": "running", "activityTypeRaw": 37, "locationType": "outdoor", "startT": 0,
                "endT": 600.5, "durationSeconds": 590.5, "statistics": _statistics(3000),
                "metadata": {"WOIntervalStepKeyPath": "0.0.0"}, "events": _events(3100), "zones": _zones(3200),
            },
            {
                "activityType": "walking", "activityTypeRaw": 52, "locationType": "indoor",
                "swimmingLocationType": "openWater", "lapLengthMeters": 33.5, "startT": 601.5, "endT": 1200.5,
                "durationSeconds": 580.5, "statistics": _statistics(4000), "metadata": {}, "events": [], "zones": [],
            },
        ],
        "events": _events(5000),
        "splits": {
            "unit": "km", "splitLengthMeters": 1000, "paceUnit": "s/km",
            "items": [{
                "index": 1, "distanceMeters": 1000.5, "durationSeconds": 361.5, "pace": 361.25, "avgHeartRate": 141.5,
                "maxHeartRate": 152.5, "avgRunningPower": 201.5, "avgCyclingPower": 202.5, "avgCadence": 163.5,
                "elevationGainMeters": 6.5, "elevationLossMeters": 7.5,
            }],
        },
        "series": {
            "heartRate": {"unit": "left out: series", "sources": [], "fields": ["left out: field"], "data": [[0, 1]]},
        },
        "routes": [{"fields": ["left out: route"], "units": {}, "data": [[0, 1.5, 2.5]]}],
        "postWorkout": {
            "heartRate": {
                "unit": "count/min", "sources": ["Test Watch"], "fields": ["t", "value"], "data": [[2470.5, 118.5]],
            },
            "heartRateRecoveryOneMinute": 27.5,
        },
        "dataNotes": ["Made-up note"],
    }


def simple_document(
    workout_id: str = "TEST-1",
    exported_at: str = "2026-01-05T09:30:00+01:00",
    start: str = "2026-01-05T07:00:00+01:00",
    **workout: object,
) -> dict:
    """Only what every file must have, plus the given fields of `workout`."""
    return {"exportedAt": exported_at, "workout": {"id": workout_id, "start": start, **workout}}


def heart_rate_zones(*seconds: float, source: str = "apple") -> list[dict]:
    """The `zones` part of a file, with the time in zone 1, zone 2 and so on."""
    limits = [{"max": 120}, {"min": 120, "max": 140}, {"min": 140, "max": 155}, {"min": 155, "max": 170}, {"min": 170}]
    zones = [{"index": index, **limits[index], "seconds": time} for index, time in enumerate(seconds)]
    return [{"metric": "heartRate", "unit": "count/min", "source": source, "zones": zones}]


def dive(workout_id: str = "DIVE", *zone_seconds: float, **workout: object) -> dict:
    """A dive of 45 minutes. Without other zone seconds, only 20 s of it have a heart rate zone."""
    figures = {"durationSeconds": 2700, "statistics": {"heartRate": {"average": 95}}, **workout}
    return {**simple_document(workout_id, activityType="underwaterDiving", **figures),
            "zones": heart_rate_zones(*(zone_seconds or (20, 0, 0, 0, 0)))}


def _sample_step(key_path: str, start: float, seconds: float, meters: float, average: float, highest: float,
                 watts: float) -> dict:
    return {
        "activityType": "running", "startT": start, "endT": start + seconds, "durationSeconds": seconds,
        "statistics": {
            "heartRate": {"unit": "count/min", "average": average, "max": highest},
            "distanceWalkingRunning": {"unit": "m", "sum": meters},
            "runningPower": {"unit": "W", "average": watts},
        },
        "metadata": {"WOIntervalStepKeyPath": key_path},
    }


def sample_run(**changes: object) -> dict:
    """The run TEST-1 from the design's sample answer (§7.1). `changes` replace whole top-level parts of the file."""
    return {
        "exportedAt": "2026-01-05T09:30:00+01:00",
        "workout": {
            "id": "TEST-1", "activityType": "running",
            "start": "2026-01-05T07:00:00+01:00", "end": "2026-01-05T07:41:00+01:00",
            "durationSeconds": 2400, "elapsedSeconds": 2460,
            "statistics": {
                "heartRate": {"unit": "count/min", "average": 149.6, "min": 96, "max": 176},
                "distanceWalkingRunning": {"unit": "m", "sum": 7000},
            },
            "weather": {"temperatureCelsius": 4.25, "humidityPercent": 83},
            "elevation": {"ascendedMeters": 31.5, "descendedMeters": 30},
            "effort": {"rated": 7, "estimated": 5},
        },
        "zones": heart_rate_zones(240, 870, 600, 510, 180),
        "splits": {
            "unit": "km", "splitLengthMeters": 1000, "paceUnit": "s/km",
            "items": [
                {
                    "index": 1, "distanceMeters": 1000, "durationSeconds": 365, "avgHeartRate": 130.7,
                    "maxHeartRate": 142, "avgRunningPower": 214.8, "avgCadence": 160.2, "elevationGainMeters": 6.1,
                    "elevationLossMeters": 3.9,
                },
                {
                    "index": 2, "distanceMeters": 420, "durationSeconds": 147, "avgHeartRate": 148.2,
                    "maxHeartRate": 155, "avgRunningPower": 232.4, "avgCadence": 165.8, "elevationGainMeters": 2.2,
                    "elevationLossMeters": 2.8,
                },
            ],
        },
        "activities": [
            _sample_step("0.0.0", 0, 600, 1600, 130.4, 141, 209.9),
            _sample_step("2.1.0", 660, 60, 250, 164.9, 171, 310.3),
        ],
        **changes,
    }


def triathlon(workout_id: str = "TRI", start: str = "2026-01-05T07:00:00+01:00") -> dict:
    """A swim of 750 m, a ride of 20 km and a run of 5 km, with their distances in the workout's own totals too."""
    parts = [("swimming", "distanceSwimming", 0, 900, 750), ("transition", None, 900, 120, None),
             ("cycling", "distanceCycling", 1020, 2400, 20000), ("running", "distanceWalkingRunning", 3420, 1500, 5000)]
    totals = {key: {"unit": "m", "sum": meters} for _, key, _, _, meters in parts if key}
    document = simple_document(workout_id, start=start, activityType="swimBikeRun", durationSeconds=4920,
                               statistics={"heartRate": {"average": 152}, **totals})
    document["activities"] = [
        {"activityType": kind, "startT": begin, "durationSeconds": seconds,
         "statistics": {"heartRate": {"average": 152}, **({key: {"unit": "m", "sum": meters}} if key else {})}}
        for kind, key, begin, seconds, meters in parts
    ]
    return document


def interval_run() -> dict:
    """A warm-up of 10:00, then twice 1:00 fast and 2:00 easy, with a pause of 47 s in the first fast minute.

    So the second one starts at 13:47, although the steps before it take 13:00. Heart rate is 170 when fast, else 130.
    """
    steps = [("0.0.0", 0, 600, 2.5), ("1.0.0", 600, 60, 4), ("1.0.1", 707, 120, 2), ("1.1.0", 827, 60, 4),
             ("1.1.1", 887, 120, 2)]  # position, start, active seconds, meters per second
    pause = range(630, 677)
    moving = []  # (second, meters per second)
    for _, start, seconds, speed in steps:
        moving += [(t, speed) for t in range(start, 1007) if t not in pause][:seconds]
    run = simple_document(
        "INTERVALS", activityType="running", end="2026-01-05T07:16:47+01:00", durationSeconds=960, elapsedSeconds=1007,
        statistics={"heartRate": {"average": 135}, "distanceWalkingRunning": {"sum": 2460}})
    run["activities"] = [
        {
            "activityType": "running", "startT": start, "durationSeconds": seconds,
            "statistics": {"heartRate": {"average": 170 if speed == 4 else 130},
                           "distanceWalkingRunning": {"sum": seconds * speed}},
            "metadata": {"WOIntervalStepKeyPath": position},
        }
        for position, start, seconds, speed in steps
    ]
    run["events"] = [{"type": "pause", "t": pause.start}, {"type": "resume", "t": pause.stop}]
    distance = [[t, 1, speed] for t, speed in moving]
    run["series"] = {
        "heartRate": {"fields": ["t", "value"], "data": [[t, 170 if speed == 4 else 130] for t, speed in moving]},
        "distanceWalkingRunning": {"fields": ["t", "duration", "value"], "data": distance},
    }
    return run


# (ID, start, active seconds, average heart rate, seconds in zone 3, rating, meters), newest first
_PAST_RUNS = [
    ("TEST-0", "2026-01-03T09:00:00+01:00", 2110, 141, 380, 4, 5800),
    ("PAST-2", "2026-01-01T10:00:00+01:00", 3720, 145, 1500, 6, 10000),
    ("PAST-3", "2025-12-30T07:30:00+01:00", 1800, 128, 0, 2, 4500),
    ("PAST-4", "2025-12-27T08:15:00+01:00", 2700, 152, 1935, 8, 8000),
    ("PAST-5", "2025-12-23T18:00:00+01:00", 2400, 140, 600, 5, 6400),
    ("PAST-6", "2025-12-20T09:00:00+01:00", 1500, 133, 120, 3, 4000),
]


def sample_past(count: int) -> list[dict]:
    """The newest `count` of six simple runs before `sample_run`. The first is TEST-0 of the sample answer."""
    return [
        {
            **simple_document(
                workout_id, start=start, activityType="running", durationSeconds=seconds, effort={"rated": rating},
                statistics={"heartRate": {"average": heart_rate}, "distanceWalkingRunning": {"sum": meters}},
            ),
            "zones": heart_rate_zones(0, seconds - zone3, zone3),
        }
        for workout_id, start, seconds, heart_rate, zone3, rating, meters in _PAST_RUNS[:count]
    ]


def watch_file(document: dict | None = None) -> bytes:
    return json.dumps(watch_document() if document is None else document, ensure_ascii=False).encode()


_QUICK_CELLS = {
    "expenditure": "Expenditure", "trend": "Trend Weight (kg)", "weight": "Weight (kg)", "protein": "Protein (g)",
    "fat": "Fat (g)", "carbs": "Carbs (g)", "target_kcal": "Target Calories (kcal)",
    "target_protein": "Target Protein (g)", "target_fat": "Target Fat (g)", "target_carbs": "Target Carbs (g)",
    "steps": "Steps",
}
_FOOD_CELLS = {"protein": "Protein (g)", "fat": "Fat (g)", "carbs": "Carbs (g)", "fiber": "Fiber (g)"}


def quick_day(day: str, kcal: object = None, **cells: object) -> dict:
    """A row of "Quick Export", with its cells by short name (see `_QUICK_CELLS`) or by MacroFactor's own."""
    named = {_QUICK_CELLS.get(name, name): value for name, value in cells.items()}
    return {"Date": datetime.fromisoformat(day), "Calories (kcal)": kcal, **named}


def food(day: str | None, name: str | None = "Test Porridge", kcal: object = 300, *, time: str | None = "08:00",
         grams: float | None = 250, **cells: object) -> dict:
    """A row of "Food Log": one serving of `grams`. With 100 g and more macros than that, it is a photo meal."""
    named = {_FOOD_CELLS.get(cell, cell): value for cell, value in cells.items()}
    return {"Date": day, "Time": time, "Food Name": name, "Serving Size": "serving", "Serving Qty": 1,
            "Serving Weight (g)": grams, "Calories (kcal)": kcal, **named}


def strength_set(day: str, exercise: str = "Test Squat", weight: float | None = 50, reps: float | None = 8,
                 rir: float | None = 2, *, workout: str | None = "Test Program (Lower A)",
                 duration: float | None = 3000, kind: str = "Standard Set") -> dict:
    """A row of "Workout Log"."""
    return {"Date": day, "Workout Duration": duration, "Workout": workout, "Exercise": exercise, "Set Type": kind,
            "Weight (kg)": weight, "Reps": reps, "RIR": rir}


def muscle_sheets(*days: tuple[str, dict[str, float]]) -> dict[str, list[list]]:
    """Both "Muscle Groups" sheets, for export_file(sheets=…). Every set counts as a volume of 100 kg."""
    return {
        name: [["Date", *(f"{group} ({unit})" for group in MUSCLE_GROUPS)],
               *([day, *(sets[group] * factor if group in sets else None for group in MUSCLE_GROUPS)]
                 for day, sets in days)]
        for name, unit, factor in (("Muscle Groups - Sets", "sets", 1), ("Muscle Groups - Volume", "kg", 100))
    }


def lift(workout_id: str, start: str = "2026-01-05T09:00:00+01:00", seconds: float = 3000, **workout: object) -> dict:
    """A strength workout as the watch records it, with breaks of 5 minutes in all."""
    end = datetime.fromisoformat(start) + timedelta(seconds=seconds + 300)
    figures = {
        "activityType": "traditionalStrengthTraining", "end": end.isoformat(), "durationSeconds": seconds,
        "elapsedSeconds": seconds + 300, "statistics": {"heartRate": {"average": 128}}, "effort": {"rated": 7},
        **workout,
    }
    return {**simple_document(workout_id, start=start, **figures), "zones": heart_rate_zones(600, 1500, 700, 200, 0)}


def trainings(days: dict[str, list[tuple]], watched: Callable[[str], bool] = lambda day: True) -> list[dict | bytes]:
    """One Strength Session per day with its sets as (exercise, load, reps, RIR), and the workout "ON-<day>" that
    recorded it, unless `watched` says no."""
    rows = [strength_set(day, *one) for day, sets in days.items() for one in sets]
    return [*(lift(f"ON-{day}", f"{day}T09:00:00+01:00") for day in days if watched(day)), export_file(sessions=rows)]


def export_file(days=(), foods=(), sessions=(), *, made: str | None = "2026-01-05T12:00:00",
                rename: dict[str, str] | None = None, sheets: dict[str, list[list]] | None = None) -> bytes:
    """A MacroFactor export. The same arguments always give the same bytes.

    A sheet without rows is left out. `rename` changes headers in every sheet, `sheets` adds further ones as
    they are, and made=None gives a file that doesn't say when it was made.
    """
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    tables = {
        "Quick Export": (QUICK_EXPORT_HEADERS, days), "Food Log": (FOOD_LOG_HEADERS, foods),
        "Workout Log": (WORKOUT_LOG_HEADERS, sessions),
    }
    content = {name: sheet(headers, *rows) for name, (headers, rows) in tables.items() if rows}
    for rows in content.values():
        rows[0] = [(rename or {}).get(header, header) for header in rows[0]]
    for name, rows in {**content, **(sheets or {})}.items():
        ws = wb.create_sheet(name)
        for row in rows:
            ws.append(row)
    wb.properties.created = datetime.fromisoformat(made or "2026-01-05T12:00:00")
    saved, file = BytesIO(), BytesIO()
    wb.save(saved)
    with ZipFile(saved) as old, ZipFile(file, "w") as new:
        for name in old.namelist():
            body = old.read(name)
            if name == "docProps/core.xml":
                if made is None:
                    continue
                body = re.sub(rb"<dcterms:modified.*?</dcterms:modified>", b"", body)  # the time of the test
            new.writestr(ZipInfo(name), body)
    return file.getvalue()


_FOOD_FIELDS = {"confidence": "confidence", "distance": "macro_distance", "query": "usda_query",
                "usda_id": "usda_fdc_id"}


def _usda(name: str, nutrients: dict | None, macros: dict | None) -> dict:
    """What a match and an ingredient have in common. Nutrients that aren't given have no value, macros are 0."""
    return {
        "usda_name": name, "usda_dataset": "SR Legacy",
        "per_100g": {**dict.fromkeys(USDA_NUTRIENT_MAP), **(nutrients or {})},
        "usda_macros": {f"{macro}_g": (macros or {}).get(macro, 0) for macro in ("protein", "fat", "carbs", "fiber")},
        "last_updated": "2026-01-05",
    }


def food_files(foods: dict[str, dict], recipes: dict[str, dict] | None = None,
               ingredients: dict[int, dict] | None = None) -> dict[str, bytes]:
    """The three food files by key, as the app writes them.

    A food has a lookup text (`text`) and a match for it (`nutrients` and `macros` per 100 g), both optional, or
    `not_found=True`. What else a match has is given by short name (see `_FOOD_FIELDS`) or by the database's own. A
    recipe is {"foods": [name, …], "ingredients": {USDA ID: amount}}, an ingredient has `nutrients` and `macros`.
    """
    texts = {name: given["text"] for name, given in foods.items() if "text" in given}
    matches = []
    for number, (name, given) in enumerate(foods.items(), start=1):
        extra = {_FOOD_FIELDS.get(field, field): value for field, value in given.items()
                 if field not in ("text", "nutrients", "macros")}
        about = {"original_name": name, "usda_query": given.get("text", name), "match_version": MATCH_VERSION}
        if given.get("not_found"):
            matches.append({**about, "last_updated": "2026-01-05", **extra})
        elif {"nutrients", "macros"} & given.keys():
            found = _usda(f"USDA {name}", given.get("nutrients"), given.get("macros"))
            matches.append({**about, **found, "usda_fdc_id": 1000 + number, "confidence": "good",
                            "macro_distance": 0.05, "matched_by": "per_100g", **extra})
    fetched = [{"fdc_id": fdc_id, **_usda(f"USDA {fdc_id}", given.get("nutrients"), given.get("macros"))}
               for fdc_id, given in (ingredients or {}).items()]
    translations = [{"german": name, "english": text} for name, text in texts.items()]
    tables = {"translations": translations, "_default": matches, "usda_foods": fetched}
    listed = {name: {"foods": recipe["foods"], "ingredients": [
        {"fdc_id": fdc_id, "amount": amount} for fdc_id, amount in recipe["ingredients"].items()]}
        for name, recipe in (recipes or {}).items()}
    return {
        RECIPES_KEY: yaml.safe_dump(listed, sort_keys=False).encode(),
        MAPPINGS_KEY: yaml.safe_dump({"mappings": texts}).encode(),
        FOOD_DB_KEY: json.dumps({table: {str(row): entry for row, entry in enumerate(entries, start=1)}
                                 for table, entries in tables.items()}).encode(),
    }


_TARGETS = {"target_kcal": 2200, "target_protein": 140, "target_fat": 75, "target_carbs": 241}
# (day, calories, protein, fat, carbs, expenditure, weight, trend weight, steps)
_SAMPLE_DAYS = [
    ("2025-12-30", 2050, 128, 70, 227, 2410, 80.4, 80.6, 8120),
    ("2025-12-31", 2310, 141, 82, 252, 2408, None, 80.6, 10450),
    ("2026-01-01", None, None, None, None, 2405, None, 80.5, 6200),
    ("2026-01-02", 2120, 133, 74, 236, 2407, 80.5, 80.5, 9030),
    ("2026-01-03", 2240, 138, 78, 241, 2404, 80.2, 80.4, 7500),
    ("2026-01-04", 900, 55, 30, 102, 2402, 80.1, 80.4, 2100),
]


def sample_week() -> bytes:
    """The export behind the design's sample answers (§7.1 and §7.2), made during its last day."""
    days = [
        quick_day(day, kcal, protein=protein, fat=fat, carbs=carbs, expenditure=expenditure, weight=weight, trend=trend,
                  steps=steps, **(_TARGETS if kcal is not None else {}))
        for day, kcal, protein, fat, carbs, expenditure, weight, trend, steps in _SAMPLE_DAYS
    ]
    foods = [
        food("2026-01-04", "Test Porridge", 310, time="08:10", grams=250, protein=12, fat=6, carbs=50),
        food("2026-01-04", "Test Lasagne", 590, time="12:45", grams=100, protein=43, fat=24, carbs=52),  # a photo meal
    ]
    return export_file(days, foods, made="2026-01-04T14:00:00")


def deletion_notice(workout_id: str) -> tuple[str, bytes]:
    """Key and body of the Deletion Notice that the phone uploads."""
    notice = {"schemaVersion": 1, "workoutId": workout_id, "deletedAt": "2026-01-06T08:00:00+01:00"}
    return f"deleted/{workout_id}.json", json.dumps(notice).encode()


def upload(store, key: str, body: bytes) -> str:
    """Put a file into the bucket like the phone does. Returns the version ID that S3 names in its event."""
    return store._client.put_object(Bucket=store._bucket, Key=key, Body=body)["VersionId"]


def versions(store, key: str) -> int:
    """How often the object was written."""
    listing = store._client.list_object_versions(Bucket=store._bucket, Prefix=key)
    return len([version for version in listing.get("Versions", []) if version["Key"] == key])


def uploaded(store, monkeypatch, times: dict[str, datetime]) -> None:
    """Let `store` say that these files were uploaded at another time than now, which moto always uses."""
    list_files, list_versions = store.list_files, store.list_versions

    def moved(found):
        if found.key not in times:
            return found
        shift = times[found.key] - found.uploaded_at
        replaced_at = getattr(found, "replaced_at", None)
        changes = {"replaced_at": replaced_at + shift} if replaced_at else {}
        return found._replace(uploaded_at=times[found.key], **changes)

    monkeypatch.setattr(store, "list_files", lambda prefix: [moved(found) for found in list_files(prefix)])
    monkeypatch.setattr(store, "list_versions", lambda prefix: [moved(found) for found in list_versions(prefix)])


def refuse_puts(store, monkeypatch, *prefixes: str, code: str = "SlowDown") -> None:
    """Let every write below these prefixes fail."""
    real_put = store.put

    def put(key, body, **options):
        if key.startswith(prefixes):
            raise s3_error(code)
        real_put(key, body, **options)

    monkeypatch.setattr(store, "put", put)


class FakeSns:
    """The two calls of SNS that the Ingest Check uses. moto never counts a confirmed subscription."""

    def __init__(self):
        self.confirmed = 1
        self.error: Exception | None = None  # raised by `publish`
        self.sent: list[dict] = []

    def get_topic_attributes(self, *, TopicArn: str) -> dict:
        return {"Attributes": {"TopicArn": TopicArn, "SubscriptionsConfirmed": str(self.confirmed)}}

    def publish(self, **message: str) -> dict:
        if self.error is not None:
            raise self.error
        self.sent.append(message)
        return {"MessageId": "made-up"}


def before_put(store, monkeypatch, action, times: int = 1) -> list[str]:
    """Run `action()` right before each of the next `times` writes, as if something else wrote in between.

    Returns a list that fills with the key of every write that `store` tries.
    """
    real_put = store.put
    tried: list[str] = []

    def put(key, body, **options):
        tried.append(key)
        if len(tried) <= times:
            monkeypatch.setattr(store, "put", real_put)
            action()
            monkeypatch.setattr(store, "put", put)
        real_put(key, body, **options)

    monkeypatch.setattr(store, "put", put)
    return tried


def archive(store, *documents: dict) -> None:
    """Put files into the Raw Archive directly, as the Archiver would."""
    for document in documents:
        store.put(f"archive/workouts/{document['workout']['id']}.json", watch_file(document))


def store_exports(store, *bodies: bytes) -> list[str]:
    """Put exports into the Raw Archive directly, as the Archiver or the app would. Returns their keys."""
    keys = [read_export_file(body).key for body in bodies]
    for key, body in zip(keys, bodies):
        store.put(key, body)
    return keys


VALID_CONFIG = {
    SUPPLEMENTS_KEY: b"iron_mg: 5\n",
    RANGES_KEY: (Path(__file__).parents[1] / "config" / "reference_ranges.example.yaml").read_bytes(),
}


def store_config(store) -> None:
    """Put both files that the user edits with `make edit-config`, without a mistake in them."""
    for key, body in VALID_CONFIG.items():
        store.put(key, body)


def index_rows(store) -> dict[str, list[dict]]:
    """Every row of every table in the stored Health Index, in a fixed order."""
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.deserialize(store.get("index/health.sqlite").body)
        connection.row_factory = sqlite3.Row
        tables = [row["name"] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        return {
            table: sorted((dict(row) for row in connection.execute(f"SELECT * FROM {table}")), key=str)
            for table in sorted(tables)
        }


def s3_event(*objects: tuple[str, str | None]) -> dict:
    """The event S3 sends for new objects, given as (key, version ID)."""
    return {
        "Records": [
            {
                "eventSource": "aws:s3", "eventName": "ObjectCreated:Put",
                "s3": {
                    "bucket": {"name": "omni-pilot-data"},
                    "object": {"key": quote_plus(key, safe="/"), "versionId": version_id},
                },
            }
            for key, version_id in objects
        ]
    }


def deliver(store, lookups: Lookups | None = None) -> None:
    """Run the function for every object that is new since the last call, and for those it writes itself.

    New foods are looked up only with `lookups`, as with the switch on.
    """
    from omni_pilot_cloud.handler import run

    delivered = store.__dict__.setdefault("delivered_in_test", set())
    while True:
        listing = store._client.list_object_versions(Bucket=store._bucket).get("Versions", [])
        new = [
            (version["Key"], version["VersionId"])
            for version in listing
            if version["Key"].startswith(TRIGGER_PREFIXES) and version["VersionId"] not in delivered
        ]
        if not new:
            return
        for key, version_id in new:
            delivered.add(version_id)
            run(s3_event((key, version_id)), store, lookups=lookups)


def _build_index(tmp_path: Path, documents: tuple[dict | bytes, ...], food: dict[str, bytes] | None) -> Path:
    path = tmp_path / "built-index" / "health.sqlite"
    path.parent.mkdir(exist_ok=True)
    with closing(health_index.create(path)) as connection:
        for key, body in VALID_CONFIG.items():
            replace_config(connection, key, read_config(key, body), '"e"')
        for document in documents:
            if isinstance(document, bytes):
                export = read_export_file(document)
                add_export(connection, export, export.key, '"e"', datetime(2026, 1, 10, tzinfo=UTC))
                continue
            workout = read_workout(watch_file(document))
            health_index.add_workout(connection, workout, f"archive/workouts/{workout.workout_id}.json", '"e"')
        if food is not None:
            update_catalog(connection, read_food_files(food), dict.fromkeys(food, '"e"'))
    return path


def index_file_of(tmp_path: Path, *documents: dict | bytes, food: dict[str, bytes] | None = None) -> bytes:
    """A Health Index with these files and VALID_CONFIG in it (exports are bytes), as S3 would hold it. `food` are the
    food files by key (see `food_files`).

    Built in a folder of its own below `tmp_path`.
    """
    return _build_index(tmp_path, documents, food).read_bytes()


def connect(tmp_path: Path, *documents: dict | bytes, problems: tuple[Problem, ...] = (),
            food: dict[str, bytes] | None = None) -> IndexConnection:
    """The same index as the server's tools get it: with rows as sqlite3.Row, and with these open problems."""
    connection = sqlite3.connect(_build_index(tmp_path, documents, food), factory=IndexConnection)
    connection.problems = problems
    connection.row_factory = sqlite3.Row
    return connection


def s3_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": "made up"}}, "GetObject")


def gateway_event(body: object, *, token: str | None, version: str, host: str = "mcp.example.com",
                  method: str = "POST", path: str = "/mcp") -> dict:
    """A request as API Gateway sends it (payload format 2.0). `body` is a JSON-RPC message, or any text."""
    headers = {
        "accept": "application/json, text/event-stream", "content-type": "application/json", "host": host,
        "mcp-protocol-version": version, "user-agent": "test-client/1.0", "x-forwarded-proto": "https",
    }
    if token is not None:
        headers["authorization"] = f"Bearer {token}"
    if isinstance(body, dict) and version == "2026-07-28":
        meta = {
            "io.modelcontextprotocol/protocolVersion": version, "io.modelcontextprotocol/clientCapabilities": {},
        }
        body = {**body, "params": {**body.get("params", {}), "_meta": meta}}
        headers["mcp-method"] = body["method"]
        if "name" in body["params"]:
            headers["mcp-name"] = body["params"]["name"]
    route_key = f"ANY {path}" if path == "/mcp" else f"{method} {path}"
    event = {
        "version": "2.0", "routeKey": route_key, "rawPath": path, "rawQueryString": "", "headers": headers,
        "requestContext": {
            "apiId": "made-up", "domainName": host, "domainPrefix": host.partition(".")[0],
            "http": {
                "method": method, "path": path, "protocol": "HTTP/1.1", "sourceIp": "192.0.2.1",
                "userAgent": "test-client/1.0",
            },
            "requestId": "made-up=", "routeKey": route_key, "stage": "$default",
            "time": "05/Jan/2026:12:00:00 +0000", "timeEpoch": 1767614400000,
        },
        "isBase64Encoded": False,
    }
    if body is not None:
        event["body"] = json.dumps(body) if isinstance(body, dict) else body
    return event


def call(handle, tool: str, arguments: dict, *, token: str, version: str) -> tuple[int, dict]:
    """Call a tool over HTTP. Returns the status and the JSON of the answer."""
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
    answer = handle(gateway_event(message, token=token, version=version), None)
    return answer["statusCode"], json.loads(answer["body"])


class TestOAuth:
    """In-memory RSA keypair, JWKS and JWT minting for OAuth server tests."""

    __test__ = False
    ISSUER = "https://tenant.eu.auth0.com/"
    AUDIENCE = "https://mcp.example.com/mcp"
    SUBJECT = "auth0|test-owner"
    CLIENT_ID = "test-client-1"

    def __init__(self, *, issuer: str = ISSUER, audience: str = AUDIENCE, subject: str = SUBJECT,
                 kid: str = "key-1"):
        self.issuer = issuer
        self.audience = audience
        self.subject = subject
        self.kid = kid
        self._keys: dict[str, object] = {}
        self.add_key(kid)

    def add_key(self, kid: str) -> None:
        from cryptography.hazmat.primitives.asymmetric import rsa

        self._keys[kid] = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def remove_key(self, kid: str) -> None:
        self._keys.pop(kid, None)

    def jwks(self, *, include_use: bool = True) -> dict:
        import jwt as pyjwt

        keys = []
        for kid, private in self._keys.items():
            jwk = json.loads(pyjwt.algorithms.RSAAlgorithm.to_jwk(private.public_key()))
            jwk["kid"] = kid
            jwk["alg"] = "RS256"
            if include_use:
                jwk["use"] = "sig"
            keys.append(jwk)
        return {"keys": keys}

    def token(self, *, kid: str | None = None, now: float | None = None, exp_offset: int = 3600,
              iat_offset: int = 0, iss: object = ..., aud: object = ..., sub: object = ...,
              scope: object = "mcp:read", azp: object = ..., extra: dict | None = None,
              drop: tuple[str, ...] = ()) -> str:
        import time as time_mod

        import jwt as pyjwt

        chosen_kid = self.kid if kid is None else kid
        issued = int(time_mod.time() if now is None else now)
        claims: dict[str, object] = {
            "iss": self.issuer if iss is ... else iss,
            "aud": self.audience if aud is ... else aud,
            "sub": self.subject if sub is ... else sub,
            "iat": issued + iat_offset,
            "exp": issued + exp_offset,
            "scope": scope,
            "azp": self.CLIENT_ID if azp is ... else azp,
        }
        if extra:
            claims.update(extra)
        for key in drop:
            claims.pop(key, None)
        headers = {"kid": chosen_kid} if chosen_kid else {}
        return pyjwt.encode(claims, self._keys[chosen_kid], algorithm="RS256", headers=headers)

    def verifier(self, *, fetch=None, now=None):
        from omni_pilot_cloud.server.login import OAuthVerifier

        return OAuthVerifier(
            self.issuer,
            self.audience,
            self.subject,
            fetch=fetch or (lambda _url: self.jwks()),
            now=now,
        )
