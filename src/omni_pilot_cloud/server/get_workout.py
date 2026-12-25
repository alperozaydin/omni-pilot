"""The tool get_workout: everything the Health Index knows about one Workout Entry, or about those of a day.

A strength workout has the sets of its Strength Session, or the reason why they are missing. Whatever is missing there,
the figures of the watch are always shown.
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime

from omni_pilot_cloud.days import day
from omni_pilot_cloud.server.answer import GAP, ReadableError, Section, Table, write
from omni_pilot_cloud.server.data_age import data_age
from omni_pilot_cloud.server.entries import Entry, entries, last_times, same_workouts_before
from omni_pilot_cloud.server.formats import (
    NOT_RECORDED,
    clock,
    effort,
    kg,
    km,
    load,
    one_line,
    pace,
    time_of_day,
    type_name,
    whole,
)
from omni_pilot_cloud.server.periods import parse_day
from omni_pilot_cloud.server.strength import (
    Done,
    Session,
    best_set,
    change_since,
    e1rm,
    session_name,
    sets_text,
    unlinked_sessions,
)
from omni_pilot_cloud.server.workouts import (
    STRENGTH,
    Summary,
    age_with_workouts,
    by_id,
    data_asked,
    find_kind,
    kind_of,
    means_strength,
    nearest_days,
    newest,
    number,
    on_day,
    zone3_cell,
    zone3_notes,
)
from omni_pilot_cloud.workout_file import DISTANCE_KEYS
from omni_pilot_cloud.workout_links import Missing

_LONGEST_ID = 200  # of an unknown workout, repeated in the error
_POSITION = re.compile(r"[0-9]{1,6}(\.[0-9]{1,6}){0,5}")

_SPLIT_COLUMNS = ("Time", "Pace", "Avg HR", "Max HR", "Power", "Cadence", "Up", "Down")
_STEP_COLUMNS = ("Step", "Start", "Type", "Time", "Distance", "Pace", "Avg HR", "Max HR", "Power")
_EARLIER_COLUMNS = ("Date", "Duration", "Avg HR", "Zone 3+", "Effort", "Steps", "Distance", "Pace", "ID")
_EXERCISE_COLUMNS = ("Exercise", "Superset", "Working Sets", "e1RM", "Last time", "Change")
_SAME_WORKOUT_COLUMNS = ("Date", "Session", "Duration", "Avg HR", "Zone 3+", "Effort", "Sets", "Reps", "ID")

_SHARE = "Share a new export to add them."
_WHY_MISSING: dict[Missing, str] = {
    "not_logged": "this workout is not logged in MacroFactor.",
    "not_reached": f"MacroFactor's strength data doesn't reach past this day yet. {_SHARE}",
    "no_export": f"no MacroFactor export for this day yet. {_SHARE}",
    "too_far": "not linked, the durations are too far apart.",
    "ambiguous": "not linked, more than one match is possible.",
    "no_duration": "not linked, a duration is missing.",
}


def get_workout(connection: sqlite3.Connection, workout_id: str | None = None, date: str | None = None,
                type: str | None = None) -> str:
    """Without parameters: the workout that started last."""
    age_with_workouts(connection, data_asked(type is not None and means_strength(type)))
    found = entries(connection, _find(connection, workout_id, date, type))
    first = found[0].first.date
    last = first if workout_id is not None or date is not None else None  # a newer workout could be missing
    with_strength = any(kind_of(entry.first) == STRENGTH for entry in found)
    return write([_section(connection, entry) for entry in found],
                 data_age(connection, data_asked(with_strength), first, last))


def _find(connection: sqlite3.Connection, workout_id: str | None, date: str | None, type: str | None) -> list[Summary]:
    if workout_id is not None:
        if date is not None or type is not None:
            raise ReadableError("workout_id has to stand alone, without date or type.")
        summary = by_id(connection, workout_id)
        if summary is None:
            raise ReadableError(f"No workout has the ID {workout_id[:_LONGEST_ID]}. list_workouts shows the IDs.",
                                age=data_age(connection))
        return [summary]
    kind = None if type is None else find_kind(connection, type)
    if date is None:
        return [newest(connection, kind)]  # there is one: the index isn't empty, and neither is a kind
    asked = parse_day("date", date).isoformat()
    found = on_day(connection, asked, kind)
    if not found:
        what = "workout" if kind is None else f"workout of the type {kind.label}"
        nearest = " and ".join(day(other) for other in nearest_days(connection, asked, kind) if other)
        raise ReadableError(f"No {what} on {day(asked)}. Nearest days with one: {nearest}.",
                            age=data_age(connection, data_asked(kind == STRENGTH), asked, asked))
    return found


def _section(connection: sqlite3.Connection, entry: Entry) -> Section:
    if kind_of(entry.first) != STRENGTH:
        parts = [*_figures(connection, entry.first), *_recorded(connection, entry.first)]
    elif len(entry.workouts) == 1:
        parts = [*_figures(connection, entry.first), *_strength(connection, entry),
                 *_recorded(connection, entry.first)]
    else:
        parts = [part for summary in entry.workouts
                 for part in (*_figures(connection, summary), *_recorded(connection, summary))]
        parts += ["Both Watch Workouts recorded this session:", *_strength(connection, entry)]
    return Section(entry.first.workout_id, [*parts, *_earlier(connection, entry)])


def _recorded(connection: sqlite3.Connection, summary: Summary) -> list[str | Table]:
    """The tables with what the watch recorded over the workout."""
    [splits] = connection.execute("SELECT splits_json FROM watch_workouts WHERE workout_id = ?",
                                  (summary.workout_id,)).fetchone()
    return [*_zones(connection, summary), *_splits(summary, _stored(splits)), *_steps(connection, summary)]


def _heading(summary: Summary) -> str:
    heading = f"{summary.title}, {day(summary.date)}, {time_of_day(summary.start_time)}"
    if summary.end_time is None:
        return heading
    heading += f" to {time_of_day(summary.end_time)}"
    end_day = datetime.fromisoformat(summary.end_time).date().isoformat()
    return heading if end_day == summary.date else f"{heading} on {day(end_day)}"


def _figures(connection: sqlite3.Connection, summary: Summary) -> list[str]:
    """The heading with the ID, and the figures of the whole workout."""
    row = connection.execute(
        "SELECT elevation_ascended_m, weather_temperature_c, weather_humidity_pct FROM watch_workouts "
        "WHERE workout_id = ?", (summary.workout_id,)).fetchone()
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
    return [f"{_heading(summary)}\nID: {summary.workout_id}", "\n".join(lines)]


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


def _strength(connection: sqlite3.Connection, entry: Entry) -> list[str | Table]:
    """The sets of the entry's sessions, or why there are none, with the sessions of the day that aren't linked."""
    if entry.sessions:
        before = last_times(connection, entry)
        tables = [_session(session, before) for session in entry.sessions]
        return tables if len(tables) == 1 else ["Heart rate, zones and effort cover both sessions.", *tables]
    text = f"Sets, reps and load are missing: {_WHY_MISSING[entry.missing]}"
    if entry.missing not in ("too_far", "ambiguous", "no_duration"):
        return [text]
    candidates = unlinked_sessions(connection, entry.first.date, entry.first.date)
    listed = "; ".join(f"{session_name(session)}, {clock(session.duration_s) or f'duration {NOT_RECORDED}'}"
                       for session in candidates)
    return [f"{text} This day has: {listed}.", *(_session(session, None) for session in candidates)]


def _session(session: Session, before: dict[str, tuple[str, Done]] | None) -> str | Table:
    """One row per exercise. `before` has the last time of each, None for a session that isn't linked."""
    program = one_line(session.program or "")
    title = f"{session_name(session)} ({program})" if program else session_name(session)
    if before is None:
        title += ", not linked"
    else:
        title += f", {clock(session.duration_s) or f'duration {NOT_RECORDED}'} in MacroFactor."
    if session.warm_ups:
        counted = "1 warm-up set" if session.warm_ups == 1 else f"{session.warm_ups} warm-up sets"
        title += f"{'.' if before is None else ''} {counted} not shown."
    if not session.exercises:
        return f"{title}\nNo Working Sets."
    title += "\nWorking Sets as kg × reps @ RIR."
    columns = _EXERCISE_COLUMNS
    if before is None:
        columns = columns[:4]
    else:
        title += " Change: heaviest load and all reps against the last time."
    with_supersets = any(done.superset for done in session.exercises)
    rows = []
    for done in session.exercises:
        last_day, last = (before or {}).get(done.exercise, (None, None))
        row = (
            one_line(done.exercise) or GAP,
            # An exercise outside of a superset has no gap there.
            one_line(done.superset or "") if with_supersets else None,
            sets_text(done.sets),
            kg(e1rm(done.exercise, best_set(done.exercise, done.sets))),
            None if last is None else f"{day(last_day)}: {sets_text(last.sets)}",
            "first time" if last is None else change_since(done, last) or None,
        )
        rows.append(row[:len(columns)])
    return Table(columns, rows, title, frozenset({"Superset"}))


def _earlier(connection: sqlite3.Connection, entry: Entry) -> list[str | Table]:
    earlier = same_workouts_before(connection, entry)
    if entry.sessions:
        if not earlier:
            return ["No earlier workout with at least half of the same exercises."]
        rows = [
            (
                day(other.first.date), " + ".join(session_name(session) for session in other.sessions),
                clock(other.duration_s), whole(other.avg_heart_rate), zone3_cell(other), other.effort_text,
                str(other.sets), None if other.reps is None else load(other.reps), other.first.workout_id,
            )
            for other in earlier
        ]
        table = Table(_SAME_WORKOUT_COLUMNS, rows, "Last 5 before this one with at least half of the same exercises")
        return [table, *zone3_notes(earlier)]
    if not earlier:
        return ["No earlier workout of this type."]
    rows = [
        (
            day(other.first.date), clock(other.duration_s), whole(other.avg_heart_rate), zone3_cell(other),
            other.effort_text, str(other.first.steps) if other.first.steps > 1 else None, km(other.first.distance_m),
            pace(other.first.duration_s, other.first.distance_m, other.first.swim), other.first.workout_id,
        )
        for other in earlier
    ]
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
