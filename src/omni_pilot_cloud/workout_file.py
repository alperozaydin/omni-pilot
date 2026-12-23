"""Read a Watch Workout file, as `My Workouts` exports it, into rows for the Health Index. No I/O.

Only workout.id, exportedAt and workout.start are required. Anything else may be missing and is
None then, never zero. Error texts name the field, never its value.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime

from omni_pilot_cloud.errors import FieldError, UnreadableFile

# Too big for the index and still in the archived file (`conventions` only describes the format).
_NOT_INDEXED = ("series", "routes", "conventions")

# The ID becomes a file name in the archive.
_SAFE_ID = re.compile(r"[A-Za-z0-9._-]{1,200}")

# How the watch app writes numbers that JSON doesn't have.
_NO_NUMBER = {"NaN", "Infinity", "-Infinity"}

# In the order in which the watch app picks the distance for its file names.
_DISTANCE_KEYS = (
    "distanceWalkingRunning", "distanceCycling", "distanceSwimming", "distanceWheelchair",
    "distanceDownhillSnowSports", "distanceRowing", "distancePaddleSports", "distanceCrossCountrySkiing",
    "distanceSkatingSports",
)


@dataclass(frozen=True)
class Identity:
    workout_id: str
    exported_at: datetime  # in UTC


@dataclass(frozen=True)
class Workout:
    workout_id: str
    exported_at: str  # in UTC, e.g. "2026-01-05T08:30:00Z"
    row: dict[str, object]  # columns of watch_workouts, without archive_key
    zones: list[dict[str, object]]  # columns of watch_workout_zones, without workout_id
    steps: list[dict[str, object]]  # columns of watch_workout_steps, without workout_id


def read_identity(body: bytes) -> Identity:
    """Return which workout the file holds and when it was exported. Raises UnreadableFile."""
    return _identity(_parse(body))


def read_workout(body: bytes) -> Workout:
    """Return everything the Health Index keeps. Raises UnreadableFile or FieldError."""
    try:
        return _read_workout(body)
    except RecursionError:
        raise FieldError("the file is nested too deeply") from None
    except OverflowError:
        raise FieldError("the file has a number that is too big") from None


def _read_workout(body: bytes) -> Workout:
    document = _parse(body)
    identity = _identity(document)
    document = _without_odd_numbers({key: part for key, part in document.items() if key not in _NOT_INDEXED})
    exported_at = _utc_text(identity.exported_at)
    return Workout(
        workout_id=identity.workout_id,
        exported_at=exported_at,
        row={"workout_id": identity.workout_id, "exported_at": exported_at, **_workout_row(document)},
        zones=_zone_rows(document),
        steps=_step_rows(document),
    )


def _parse(body: bytes) -> dict:
    try:
        document = json.loads(body)
    except (ValueError, RecursionError):
        raise UnreadableFile("the file is not JSON") from None
    if not isinstance(document, dict):
        raise UnreadableFile("the file is not a workout export")
    return document


def _identity(document: dict) -> Identity:
    workout = document.get("workout")
    workout_id = workout.get("id") if isinstance(workout, dict) else None
    if not isinstance(workout_id, str) or not _SAFE_ID.fullmatch(workout_id):
        raise UnreadableFile("workout.id is missing or can't be a file name")
    exported_at = _point_in_time(document.get("exportedAt"))
    if exported_at is None:
        raise UnreadableFile("exportedAt is missing or has no UTC offset")
    return Identity(workout_id, exported_at.astimezone(UTC))


def _workout_row(document: dict) -> dict[str, object]:
    workout = _mapping(document, "workout", "") or {}
    statistics = _mapping(workout, "statistics", "workout.") or {}
    heart_rate = _mapping(statistics, "heartRate", "workout.statistics.") or {}
    weather = _mapping(workout, "weather", "workout.") or {}
    elevation = _mapping(workout, "elevation", "workout.") or {}
    effort = _mapping(workout, "effort", "workout.") or {}
    exporter = _mapping(document, "exporter", "") or {}
    athlete = _mapping(document, "athlete", "") or {}
    after = _mapping(document, "postWorkout", "") or {}

    start = _time(workout, "start", "workout.")
    if start is None:
        raise FieldError("workout.start is missing")
    end = _time(workout, "end", "workout.")

    return {
        "date": start.date().isoformat(),  # the local day: the file has the workout's own offset
        "start_time": workout["start"],
        "start_utc": _utc_text(start),
        "end_time": workout["end"] if end else None,
        "end_utc": _utc_text(end) if end else None,
        "time_zone": _text(workout, "timeZone", "workout."),
        "file_schema_version": _number(document, "schemaVersion", ""),
        "exporter_app": _text(exporter, "app", "exporter."),
        "exporter_version": _text(exporter, "version", "exporter."),
        "activity_type": _text(workout, "activityType", "workout."),
        "activity_type_raw": _number(workout, "activityTypeRaw", "workout."),
        "duration_s": _number(workout, "durationSeconds", "workout."),
        "elapsed_s": _number(workout, "elapsedSeconds", "workout."),
        "indoor": _boolean(workout, "indoor", "workout."),
        "swimming_location_type": _text(workout, "swimmingLocationType", "workout."),
        "lap_length_m": _number(workout, "lapLengthMeters", "workout."),
        "distance_m": _distance(statistics),
        "avg_heart_rate": _number(heart_rate, "average", "workout.statistics.heartRate."),
        "min_heart_rate": _number(heart_rate, "min", "workout.statistics.heartRate."),
        "max_heart_rate": _number(heart_rate, "max", "workout.statistics.heartRate."),
        "effort_rated": _number(effort, "rated", "workout.effort."),
        "effort_estimated": _number(effort, "estimated", "workout.effort."),
        "weather_temperature_c": _number(weather, "temperatureCelsius", "workout.weather."),
        "weather_humidity_pct": _humidity(_number(weather, "humidityPercent", "workout.weather.")),
        "weather_condition": _text(weather, "condition", "workout.weather."),
        "elevation_ascended_m": _number(elevation, "ascendedMeters", "workout.elevation."),
        "elevation_descended_m": _number(elevation, "descendedMeters", "workout.elevation."),
        "average_mets": _number(workout, "averageMETs", "workout."),
        "average_speed_mps": _number(workout, "averageSpeedMetersPerSecond", "workout."),
        "maximum_speed_mps": _number(workout, "maximumSpeedMetersPerSecond", "workout."),
        "athlete_age": _number(athlete, "ageAtWorkout", "athlete."),
        "athlete_sex": _text(athlete, "biologicalSex", "athlete."),
        "athlete_body_mass_kg": _number(athlete, "bodyMassKg", "athlete."),
        "athlete_height_cm": _number(athlete, "heightCm", "athlete."),
        "athlete_resting_heart_rate": _number(athlete, "restingHeartRate", "athlete."),
        "athlete_vo2max": _number(athlete, "vo2Max", "athlete."),
        "athlete_cycling_ftp_w": _number(athlete, "cyclingFTPWatts", "athlete."),
        "heart_rate_recovery_1min": _number(after, "heartRateRecoveryOneMinute", "postWorkout."),
        "statistics_json": _json(_mapping(workout, "statistics", "workout.")),
        "splits_json": _json(_mapping(document, "splits", "")),
        "events_json": _json(_items(document, "events", "")),
        "metadata_json": _json(_metadata(workout)),
        "source_json": _json(_mapping(workout, "source", "workout.")),
        "device_json": _json(_mapping(workout, "device", "workout.")),
        "post_workout_heart_rate_json": _json(_mapping(after, "heartRate", "postWorkout.")),
        "data_notes_json": _json(_items(document, "dataNotes", "")),
    }


def _zone_rows(document: dict) -> list[dict[str, object]]:
    return [
        {
            "metric": zone_set["metric"],
            "zone": zone["zone"],
            "min_value": zone.get("min"),
            "max_value": zone.get("max"),
            "seconds": zone.get("seconds"),
            "unit": zone_set.get("unit"),
            "source": zone_set.get("source"),
            "configuration_source": zone_set.get("configurationSource"),
        }
        for zone_set in _zone_sets(document, "") or []
        for zone in zone_set["zones"]
    ]


def _step_rows(document: dict) -> list[dict[str, object]]:
    rows = []
    for position, (step, path) in enumerate(_mappings(document, "activities", "") or [], start=1):
        rows.append({
            "step": position,
            "activity_type": _text(step, "activityType", path),
            "activity_type_raw": _number(step, "activityTypeRaw", path),
            "location_type": _text(step, "locationType", path),
            "swimming_location_type": _text(step, "swimmingLocationType", path),
            "lap_length_m": _number(step, "lapLengthMeters", path),
            "start_s": _number(step, "startT", path),
            "end_s": _number(step, "endT", path),
            "duration_s": _number(step, "durationSeconds", path),
            "statistics_json": _json(_mapping(step, "statistics", path)),
            "zones_json": _json(_zone_sets(step, path)),
            "events_json": _json(_items(step, "events", path)),
            "metadata_json": _json(_mapping(step, "metadata", path)),
        })
    return rows


def _zone_sets(parent: dict, path: str) -> list[dict] | None:
    """Return the zone sets with zones numbered from 1, as in the Fitness app. The file's index starts at 0."""
    zone_sets = _mappings(parent, "zones", path)
    if zone_sets is None:
        return None
    result = []
    for zone_set, set_path in zone_sets:
        for key in ("unit", "source", "configurationSource"):
            _text(zone_set, key, set_path)
        if _text(zone_set, "metric", set_path) is None:
            raise FieldError(f"{set_path}metric is missing")
        zones = []
        for zone, zone_path in _mappings(zone_set, "zones", set_path) or []:
            index = zone.get("index")
            if not isinstance(index, int) or isinstance(index, bool):
                raise FieldError(f"{zone_path}index is missing or not a whole number")
            for key in ("min", "max", "seconds"):
                _number(zone, key, zone_path)
            others = {key: value for key, value in zone.items() if key != "index"}
            zones.append({**others, "zone": index + 1})
        result.append({**zone_set, "zones": zones})
    return result


def _distance(statistics: dict) -> float | None:
    for key in _DISTANCE_KEYS:
        statistic = _mapping(statistics, key, "workout.statistics.") or {}
        total = _number(statistic, "sum", f"workout.statistics.{key}.")
        if total is not None and total > 0:
            return total
    return None


def _humidity(percent: float | None) -> float | None:
    """The watch app wrote humidity 100 times too high (BAR-139)."""
    return percent / 100 if percent is not None and percent > 100 else percent


def _metadata(workout: dict) -> dict | None:
    metadata = _mapping(workout, "metadata", "workout.")
    humidity = (metadata or {}).get("HKWeatherHumidity")
    if isinstance(humidity, dict):
        percent = _number(humidity, "value", "workout.metadata.HKWeatherHumidity.")
        metadata = {**metadata, "HKWeatherHumidity": {**humidity, "value": _humidity(percent)}}
    return metadata


# --- Typed access. `path` is the parent's place in the file, e.g. "workout." ---


def _mapping(parent: dict, key: str, path: str) -> dict | None:
    return _typed(parent, key, path, dict, "an object")


def _items(parent: dict, key: str, path: str) -> list | None:
    return _typed(parent, key, path, list, "a list")


def _text(parent: dict, key: str, path: str) -> str | None:
    return _typed(parent, key, path, str, "a text")


def _boolean(parent: dict, key: str, path: str) -> bool | None:
    return _typed(parent, key, path, bool, "true or false")


def _number(parent: dict, key: str, path: str) -> float | None:
    if isinstance(parent.get(key), bool):  # Python counts True as a number
        raise FieldError(f"{path}{key} is not a number")
    return _typed(parent, key, path, (int, float), "a number")


def _typed(parent: dict, key: str, path: str, kind, name: str):
    value = parent.get(key)
    if value is not None and not isinstance(value, kind):
        raise FieldError(f"{path}{key} is not {name}")
    return value


def _mappings(parent: dict, key: str, path: str) -> list[tuple[dict, str]] | None:
    """Return a list's objects, each with its own path."""
    items = _items(parent, key, path)
    if items is None:
        return None
    for position, item in enumerate(items):
        if not isinstance(item, dict):
            raise FieldError(f"{path}{key}[{position}] is not an object")
    return [(item, f"{path}{key}[{position}].") for position, item in enumerate(items)]


def _time(parent: dict, key: str, path: str) -> datetime | None:
    if parent.get(key) is None:
        return None
    moment = _point_in_time(parent[key])
    if moment is None:
        raise FieldError(f"{path}{key} is not a time with a UTC offset")
    return moment


def _point_in_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
        moment.astimezone(UTC)  # fails at the edges of the calendar
    except (ValueError, OverflowError):
        return None
    return moment if moment.tzinfo else None


def _utc_text(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _without_odd_numbers(value):
    """Replace NaN and Infinity, as text or as a number, by None in everything below `value`."""
    if isinstance(value, dict):
        return {key: _without_odd_numbers(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_without_odd_numbers(item) for item in value]
    if isinstance(value, str):
        return None if value in _NO_NUMBER else value
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _json(value: object) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
