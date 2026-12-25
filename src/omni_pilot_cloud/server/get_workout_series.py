"""The tool get_workout_series: heart rate, pace, power and cadence over one Watch Workout, from its archived file."""
from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, get_args

from omni_pilot_cloud.days import day
from omni_pilot_cloud.errors import FieldError, UnreadableFile
from omni_pilot_cloud.server import curves
from omni_pilot_cloud.server.answer import ReadableError, Section, Table, write
from omni_pilot_cloud.server.curves import Sample, Span
from omni_pilot_cloud.server.data_age import data_age
from omni_pilot_cloud.server.formats import NOT_RECORDED, clock, pace, time_of_day, type_name, whole
from omni_pilot_cloud.server.index_copy import read_object
from omni_pilot_cloud.server.workouts import age_with_workouts, by_id, number
from omni_pilot_cloud.store import Store
from omni_pilot_cloud.workout_file import DISTANCE_KEYS, read_workout

Metric = Literal["heart_rate", "pace", "power", "cadence"]
_METRICS: tuple[str, ...] = get_args(Metric)  # also the order of the columns
_NAMES = {"heart_rate": "Heart rate", "pace": "Pace", "power": "Power", "cadence": "Cadence"}
_COLUMNS = {"heart_rate": "Avg HR", "pace": "Pace", "power": "Power", "cadence": "Cadence"}
_LONGEST_ID = 200  # of an unknown workout, repeated in the error


@dataclass(frozen=True)
class _Curve:
    samples: list[Sample]
    per_row: Callable[[list[Sample], list[Span], list[Span]], list[float | None]]  # samples, rows, pauses
    cell: Callable[[float | None, float], str | None]  # a row's figure and its active seconds
    amount_of: str | None = None  # `Distance was`, `Steps were`: what the samples are amounts of


def get_workout_series(connection: sqlite3.Connection, store: Store, workout_id: str,
                       metrics: list[Metric] | None = None, start_minute: float | None = None,
                       end_minute: float | None = None) -> str:
    """The curves of the workout, averaged per row, for all of it or the part between two minutes."""
    age = age_with_workouts(connection)
    summary = by_id(connection, workout_id)
    if summary is None:
        raise ReadableError(f"No workout has the ID {workout_id[:_LONGEST_ID]}. list_workouts shows the IDs.",
                            age=age)
    age = data_age(connection, ("workouts",), summary.date, summary.date)
    unknown = [metric for metric in metrics or [] if metric not in _METRICS]
    if unknown:
        raise ReadableError(f"Unknown metric {unknown[0]!r}. The metrics are: {', '.join(_METRICS)}.")
    stored = read_object(store, summary.archive_key)
    if stored is None:
        raise ReadableError("The archived file of this workout is missing, so there is no curve to show.",
                            age=age)
    workout = _read(stored.body)
    if workout is None:
        raise ReadableError("The archived file of this workout can't be read, so there is no curve to show.",
                            age=age)
    row = workout.row
    document = json.loads(stored.body)
    available = _curves(document.get("series"), _stored(row["statistics_json"]), row["activity_type"] == "swimming")

    wanted = set(metrics or _METRICS)
    shown = [metric for metric in _METRICS if metric in wanted and metric in available]
    if not shown:
        names = ", ".join(_NAMES[metric].lower() for metric in _METRICS if metric in wanted)
        raise ReadableError(f"This workout has none of the curves asked for ({names}).", age=age)
    gone = [metric for metric in _METRICS if metrics and metric in wanted and metric not in available]

    workout_end = _workout_end(row, list(available.values()))
    start, end = _part(start_minute, end_minute, workout_end)
    length = curves.row_length(round(end - start, 3))
    spans = curves.rows(start, end, length)
    paused = curves.pauses(_stored(row["events_json"]) or [], workout_end)
    active = [curves.active_seconds(span, paused) for span in spans]
    figures = {metric: available[metric].per_row(available[metric].samples, spans, paused) for metric in shown}
    table_rows = [
        (clock(span[0]), *(available[metric].cell(figures[metric][position], seconds) for metric in shown))
        for position, (span, seconds) in enumerate(zip(spans, active, strict=True)) if seconds >= 1
    ]  # figures over a fraction of a second would be nonsense

    heading = (f"{type_name(row['activity_type'])}, {day(row['date'])}, {time_of_day(row['start_time'])}, "
               f"ID {workout_id}")
    title = f"{heading}\n{_part_line(start, end, workout_end, length, paused)}"
    notes = [f"{_NAMES[metric]}: {NOT_RECORDED}" for metric in gone]
    parts: list[str | Table]
    if table_rows:
        parts = [Table(("From", *(_COLUMNS[metric] for metric in shown)), table_rows, title)]
        notes += _stretch_notes({metric: available[metric] for metric in shown}, start, end, length)
    else:
        why = "this part is shorter than a second" if end - start < 1 else "the workout was paused during this part"
        parts = [title, f"Nothing to show: {why}."]
    if notes:
        parts.append("\n".join(notes))
    return write([Section(workout_id, parts)], age)


def _read(body: bytes):
    """The file as the index reads it; None when it can't be."""
    try:
        return read_workout(body)
    except (FieldError, UnreadableFile):
        pass
    return None


def _stored(text: str | None) -> object:
    return None if text is None else json.loads(text)


def _curves(series: object, statistics: object, swim: bool) -> dict[str, _Curve]:
    """The curves this workout has, by metric."""
    found: dict[str, _Curve] = {}
    if not isinstance(series, dict):
        return found

    def samples_of(key: str) -> list[Sample]:
        part = series.get(key)
        return curves.samples(part) if isinstance(part, dict) else []

    def counted(key: str) -> bool:
        return (number(statistics, key, "sum") or 0) > 0

    if heart := samples_of("heartRate"):
        found["heart_rate"] = _Curve(heart, _means, lambda value, _: whole(value))
    power = samples_of("runningPower") or samples_of("cyclingPower")
    if power:
        found["power"] = _Curve(power, _means, lambda value, _: None if value is None else f"{whole(value)} W")
    key = next((key for key in DISTANCE_KEYS if counted(key)), None)
    if key and (distance := samples_of(key)):
        found["pace"] = _Curve(distance, curves.amounts, lambda meters, active: pace(active, meters, swim),
                               "Distance was")
    if cycling := samples_of("cyclingCadence"):  # first, because the watch may count a few steps on a ride too
        found["cadence"] = _Curve(cycling, _means, lambda value, _: whole(value))
    elif counted("stepCount") and (steps := samples_of("stepCount")):
        found["cadence"] = _Curve(steps, curves.amounts, _per_minute, "Steps were")
    return found


def _means(samples: list[Sample], spans: list[Span], paused: list[Span]) -> list[float | None]:
    return curves.means(samples, spans)


def _per_minute(steps: float | None, active: float) -> str | None:
    return None if steps is None else whole(steps / (active / 60))


def _workout_end(row: dict[str, object], available: list[_Curve]) -> float:
    """Seconds from the start to the end: the elapsed time, else end minus start, the active time or the last sample.

    The active time comes late because it leaves out the pauses, so the curve would end too early.
    """
    begin, finish = (row[name] and datetime.fromisoformat(row[name]) for name in ("start_time", "end_time"))
    for seconds in (row["elapsed_s"], finish and (finish - begin).total_seconds(), row["duration_s"]):
        if seconds is not None and seconds > 0:
            return float(seconds)
    last = max(sample.t + sample.duration for curve in available for sample in curve.samples)
    if last <= 0:
        raise ReadableError("This workout's file has no samples after its start, so there is no curve to show.")
    return last


def _part(start_minute: float | None, end_minute: float | None, workout_end: float) -> Span:
    """The part to show in seconds, checked. An end beyond the workout is cut to it."""
    asked = {"start_minute": start_minute, "end_minute": end_minute}
    for name, minutes in asked.items():
        if minutes is not None and (isinstance(minutes, bool) or not isinstance(minutes, (int, float))
                                    or not math.isfinite(minutes)):
            raise ReadableError(f"{name} has to be a number of minutes.")
        if minutes is not None and minutes < 0:
            raise ReadableError(f"{name} can't be negative. The workout is {clock(workout_end)} long.")
    if start_minute is not None and end_minute is not None and start_minute >= end_minute:
        raise ReadableError(f"start_minute ({start_minute:g}) has to be before end_minute ({end_minute:g}).")
    start = 0.0 if start_minute is None else round(start_minute * 60, 3)  # 4.1 * 60 is 245.99999999999997
    if start >= workout_end:
        raise ReadableError(f"The workout is {clock(workout_end)} long, so it has nothing from minute "
                            f"{start_minute:g} on. Use a smaller start_minute.")
    end = workout_end if end_minute is None else min(round(end_minute * 60, 3), workout_end)
    return start, end


def _part_line(start: float, end: float, workout_end: float, length: int, paused: list[Span]) -> str:
    unit = f"{length} s" if length < 60 else f"{length // 60} min"
    line = f"{clock(start)} to {clock(end)} of {clock(workout_end)}, averages per {unit}."
    before = clock(start - curves.active_seconds((0.0, start), paused))
    if before != clock(0):  # the times of the steps in get_workout don't add up to this part's start
        line += f" Paused before this part: {before}."
    inside = [(max(begin, start), min(finish, end)) for begin, finish in paused]
    # The watch often records a pause right before the end, which would read "41:00 to 41:00".
    named = [f"{clock(begin)} to {clock(finish)}" for begin, finish in inside if finish - begin >= 1]
    if named:
        line += " Paused: " + ", ".join(named) + "."
    return line


def _stretch_notes(shown: dict[str, _Curve], start: float, end: float, length: int) -> list[str]:
    """A figure of a sample longer than a row is an even spread over the sample."""
    notes = []
    for metric, curve in shown.items():
        longest = max((sample.duration for sample in curve.samples
                       if sample.duration > length and sample.t < end and sample.t + sample.duration > start),
                      default=0)
        if curve.amount_of and longest:
            notes.append(f"{curve.amount_of} recorded in stretches of up to {clock(longest)}, "
                         f"so the {metric} is an even spread over them.")
    return notes
