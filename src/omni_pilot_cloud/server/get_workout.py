"""The tool get_workout: everything the Health Index knows about one Watch Workout, or about those of a day."""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime

from omni_pilot_cloud.server.answer import ReadableError, Section, Table, write
from omni_pilot_cloud.server.data_age import DataAge
from omni_pilot_cloud.server.formats import NOT_RECORDED, clock, day, effort, km, pace, time_of_day, type_name, whole
from omni_pilot_cloud.server.periods import parse_day
from omni_pilot_cloud.server.workouts import (
    STRENGTH,
    Summary,
    age_with_workouts,
    before,
    by_id,
    find_kind,
    kind_of,
    nearest_days,
    newest,
    number,
    on_day,
    zone3_cell,
    zone3_notes,
)
from omni_pilot_cloud.workout_file import DISTANCE_KEYS

_LONGEST_ID = 200  # of an unknown workout, repeated in the error
_POSITION = re.compile(r"[0-9]{1,6}(\.[0-9]{1,6}){0,5}")

_SPLIT_COLUMNS = ("Time", "Pace", "Avg HR", "Max HR", "Power", "Cadence", "Up", "Down")
_STEP_COLUMNS = ("Step", "Start", "Type", "Time", "Distance", "Pace", "Avg HR", "Max HR", "Power")
_EARLIER_COLUMNS = ("Date", "Duration", "Avg HR", "Zone 3+", "Effort", "Steps", "Distance", "Pace", "ID")


def get_workout(connection: sqlite3.Connection, workout_id: str | None = None, date: str | None = None,
                type: str | None = None) -> str:
    """Without parameters: the workout that started last."""
    age = age_with_workouts(connection)
    found = _find(connection, age, workout_id, date, type)
    return write([_section(connection, summary) for summary in found], age)


def _find(connection: sqlite3.Connection, age: DataAge, workout_id: str | None, date: str | None,
          type: str | None) -> list[Summary]:
    if workout_id is not None:
        if date is not None or type is not None:
            raise ReadableError("workout_id has to stand alone, without date or type.")
        summary = by_id(connection, workout_id)
        if summary is None:
            raise ReadableError(f"No workout has the ID {workout_id[:_LONGEST_ID]}. list_workouts shows the IDs.",
                                age=age)
        return [summary]
    kind = None if type is None else find_kind(connection, type)
    if date is None:
        return [newest(connection, kind)]  # there is one: the index isn't empty, and neither is a kind
    asked = parse_day("date", date).isoformat()
    found = on_day(connection, asked, kind)
    if not found:
        what = "workout" if kind is None else f"workout of the type {kind.label}"
        nearest = " and ".join(day(other) for other in nearest_days(connection, asked, kind) if other)
        raise ReadableError(f"No {what} on {day(asked)}. Nearest days with one: {nearest}.", age=age)
    return found


def _section(connection: sqlite3.Connection, summary: Summary) -> Section:
    row = connection.execute(
        "SELECT elevation_ascended_m, weather_temperature_c, weather_humidity_pct, splits_json FROM watch_workouts "
        "WHERE workout_id = ?", (summary.workout_id,)).fetchone()
    parts = [f"{_heading(summary)}\nID: {summary.workout_id}", _figures(summary, row)]
    if kind_of(summary) == STRENGTH:
        parts.append("Sets, reps and load aren't part of these answers yet.")
    parts += _zones(connection, summary)
    parts += _splits(summary, _stored(row["splits_json"]))
    parts += _steps(connection, summary)
    parts += _earlier(connection, summary)
    return Section(summary.workout_id, parts)


def _heading(summary: Summary) -> str:
    heading = f"{summary.title}, {day(summary.date)}, {time_of_day(summary.start_time)}"
    if summary.end_time is None:
        return heading
    heading += f" to {time_of_day(summary.end_time)}"
    end_day = datetime.fromisoformat(summary.end_time).date().isoformat()
    return heading if end_day == summary.date else f"{heading} on {day(end_day)}"


def _figures(summary: Summary, row: sqlite3.Row) -> str:
    lines = [
        _line("Average heart rate", _amount(summary.avg_heart_rate, " bpm")),
        _line("Zone 3+ Time", clock(summary.zone3_s)),
        _line("Duration", _duration(summary)),
        _line("Effort", _effort(summary)),
    ]
    if summary.multisport:
        lines.append(_line("Distance", "one per sport, see the steps" if summary.steps > 1 else "one per sport"))
    elif summary.distance_m is not None or _is_run(summary):
        lines.append(_line("Distance", _distance(summary)))
    if row["elevation_ascended_m"] is not None:
        lines.append(_line("Elevation gain", _amount(row["elevation_ascended_m"], " m")))
    weather = [_amount(row["weather_temperature_c"], " °C"), _amount(row["weather_humidity_pct"], "% humidity")]
    if any(weather):
        lines.append(_line("Weather", ", ".join(filter(None, weather))))
    return "\n".join(lines)


def _duration(summary: Summary) -> str | None:
    if summary.elapsed_s is None:
        return None if summary.duration_s is None else f"{clock(summary.duration_s)} active"
    active = f"active time {NOT_RECORDED}" if summary.duration_s is None else f"{clock(summary.duration_s)} active"
    return f"{active}, {clock(summary.elapsed_s)} from start to end"


def _effort(summary: Summary) -> str | None:
    if summary.effort is None:
        return None
    source = "Apple's estimate" if summary.effort_is_estimate else "your rating"
    return f"{effort(summary.effort)} of 10, {source}"


def _distance(summary: Summary) -> str | None:
    average = pace(summary.duration_s, summary.distance_m, summary.swim)
    return km(summary.distance_m) if average is None else f"{km(summary.distance_m)}, average pace {average}"


def _zones(connection: sqlite3.Connection, summary: Summary) -> list[str | Table]:
    zones = connection.execute(
        "SELECT zone, min_value, max_value, seconds, source FROM watch_workout_zones "
        "WHERE workout_id = ? AND metric = 'heartRate' ORDER BY zone", (summary.workout_id,)).fetchall()
    if not summary.zones_s:
        return [_line("Heart rate zones", None)]
    parts: list[str | Table] = []
    if summary.zones_cover_little:
        share = whole(100 * summary.zones_s / summary.duration_s)
        parts.append(f"Heart rate zones cover {share}% of this workout.")
    calculated = zones[0]["source"] == "computed"
    source = "calculated by My Workouts with today's limits" if calculated else "limits Apple used"
    rows = [(str(zone["zone"]), _limits(zone["min_value"], zone["max_value"]), clock(zone["seconds"]))
            for zone in zones]
    return [*parts, Table(("Zone", "bpm", "Time"), rows, f"Heart rate zones ({source})")]


def _limits(low: float | None, high: float | None) -> str | None:
    if low is None:
        return None if high is None else f"under {whole(high)}"
    return f"{whole(low)} and up" if high is None else f"{whole(low)} to under {whole(high)}"


def _splits(summary: Summary, splits: object) -> list[str | Table]:
    items = splits.get("items") if isinstance(splits, dict) else None
    if not isinstance(items, list) or not items:
        return [_line("Splits", None)] if _is_run(summary) else []
    length = number(splits, "splitLengthMeters") or (100 if summary.swim else 1000)
    rows = []
    for position, item in enumerate(items, start=1):
        meters, seconds = number(item, "distanceMeters"), number(item, "durationSeconds")
        name, speed = whole(number(item, "index")) or str(position), pace(seconds, meters, summary.swim)
        if position == len(items) and meters is not None and meters < length:
            if meters < 10:  # what is left of the last kilometer: too short for km and for a pace
                name, speed = _amount(meters, " m"), None
            else:
                name = km(meters) if length >= 1000 else _amount(meters, " m")
        rows.append((
            name, clock(seconds), speed,
            whole(number(item, "avgHeartRate")), whole(number(item, "maxHeartRate")),
            _power(number(item, "avgRunningPower"), number(item, "avgCyclingPower")),
            whole(number(item, "avgCadence")),
            _amount(number(item, "elevationGainMeters"), " m"), _amount(number(item, "elevationLossMeters"), " m"),
        ))
    unit = "km" if length == 1000 else _amount(length, " m")
    return [Table((unit, *_SPLIT_COLUMNS), rows, "Splits", frozenset({"Max HR", "Power", "Cadence", "Up", "Down"}))]


def _steps(connection: sqlite3.Connection, summary: Summary) -> list[Table]:
    if summary.steps < 2:
        return []
    steps = connection.execute(
        "SELECT step, activity_type, start_s, duration_s, statistics_json, metadata_json FROM watch_workout_steps "
        "WHERE workout_id = ? ORDER BY step", (summary.workout_id,)).fetchall()
    types_differ = len({step["activity_type"] for step in steps}) > 1
    positions = [_position(_stored(step["metadata_json"])) for step in steps]
    rows = []
    for step, position in zip(steps, positions, strict=True):
        statistics = _stored(step["statistics_json"])
        meters = _step_distance(statistics)
        swim = (step["activity_type"] or summary.activity_type) == "swimming"
        rows.append((
            position or str(step["step"]), clock(step["start_s"]),
            type_name(step["activity_type"]) if types_differ else None,
            clock(step["duration_s"]), km(meters), pace(step["duration_s"], meters, swim),
            whole(number(statistics, "heartRate", "average")), whole(number(statistics, "heartRate", "max")),
            _power(number(statistics, "runningPower", "average"), number(statistics, "cyclingPower", "average")),
        ))
    hints = []
    if any(positions):
        hints.append("3.2.1 = block 3, repeat 2, step 1; the file doesn't name warm-ups or recoveries")
    if any(step["start_s"] is not None for step in steps):
        hints.append("Start counts pauses, Time doesn't")
    title = f"Steps ({'; '.join(hints)})" if hints else "Steps"
    return [Table(_STEP_COLUMNS, rows, title, frozenset({"Start", "Type", "Distance", "Pace", "Max HR", "Power"}))]


def _position(metadata: object) -> str | None:
    """The step's place in the planned workout, counted from 1 like everything else in the answer."""
    path = metadata.get("WOIntervalStepKeyPath") if isinstance(metadata, dict) else None
    if not isinstance(path, str) or not _POSITION.fullmatch(path):
        return None
    return ".".join(str(int(part) + 1) for part in path.split("."))


def _step_distance(statistics: object) -> float | None:
    """The first distance above zero, as for the whole workout. Standing still is a real zero."""
    distances = [number(statistics, key, "sum") for key in DISTANCE_KEYS]
    recorded = [meters for meters in distances if meters is not None]
    return next((meters for meters in recorded if meters > 0), 0 if recorded else None)


def _earlier(connection: sqlite3.Connection, summary: Summary) -> list[str | Table]:
    earlier = before(connection, summary)
    rows = [
        (
            day(other.date), clock(other.duration_s), whole(other.avg_heart_rate), zone3_cell(other),
            effort(other.effort, other.effort_is_estimate), str(other.steps) if other.steps > 1 else None,
            km(other.distance_m), pace(other.duration_s, other.distance_m, other.swim), other.workout_id,
        )
        for other in earlier
    ]
    if not rows:
        return ["No earlier workout of this type."]
    optional = frozenset({"Steps", "Distance", "Pace"})
    return [Table(_EARLIER_COLUMNS, rows, "Last 5 before this one, same type", optional), *zone3_notes(earlier)]


def _is_run(summary: Summary) -> bool:
    """Every run should have a distance and splits, so a run without them has a gap."""
    return summary.activity_type == "running"


def _line(name: str, text: str | None) -> str:
    return f"{name}: {NOT_RECORDED if text is None else text}"


def _amount(value: float | None, unit: str) -> str | None:
    return None if value is None else f"{whole(value)}{unit}"


def _power(running: float | None, cycling: float | None) -> str | None:
    return _amount(cycling if running is None else running, " W")


def _stored(text: str | None) -> object:
    return None if text is None else json.loads(text)
