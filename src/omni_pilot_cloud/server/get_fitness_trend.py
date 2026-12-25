"""The tool get_fitness_trend: VO₂max, resting heart rate and trend weight over months, by week or month."""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Literal

from omni_pilot_cloud.days import day
from omni_pilot_cloud.open_problems import Data
from omni_pilot_cloud.server.answer import MAX_ROWS, ReadableError, Section, Table, write
from omni_pilot_cloud.server.data_age import data_age
from omni_pilot_cloud.server.formats import decimal, kg, whole
from omni_pilot_cloud.server.nutrition import average, days_between
from omni_pilot_cloud.server.periods import GROUP_COLUMNS, call_again, span_name, spans, whole_period
from omni_pilot_cloud.server.workouts import athlete_values

TrendMetric = Literal["vo2max", "resting_heart_rate", "trend_weight"]

_DEFAULT_COUNT = {"week": 26, "month": 6}


def _vo2max(connection: sqlite3.Connection, first: date, last: date) -> dict[date, float]:
    return athlete_values(connection, "athlete_vo2max", first, last)


def _resting_heart_rates(connection: sqlite3.Connection, first: date, last: date) -> dict[date, float]:
    return athlete_values(connection, "athlete_resting_heart_rate", first, last)


def _trend_weights(connection: sqlite3.Connection, first: date, last: date) -> dict[date, float]:
    logs = days_between(connection, first, last)
    return {one: log.trend_weight_kg for one, log in logs.items() if log.trend_weight_kg is not None}


@dataclass(frozen=True)
class _Metric:
    name: str  # as in the middle of a sentence
    column: str
    show: Callable[[float | None], str | None]
    values: Callable[[sqlite3.Connection, date, date], dict[date, float]]  # by day, both ends included
    unit: str | None = None  # of a metric that comes from Watch Workouts

    @property
    def data(self) -> Data:
        return "workouts" if self.unit else "nutrition"

    @property
    def title(self) -> str:
        return self.name[0].upper() + self.name[1:]


_METRICS: dict[TrendMetric, _Metric] = {
    "vo2max": _Metric("VO₂max", "VO₂max", decimal, _vo2max, "ml/kg/min"),
    "resting_heart_rate": _Metric("resting heart rate", "Resting HR", whole, _resting_heart_rates, "bpm"),
    "trend_weight": _Metric("trend weight", "Trend weight", kg, _trend_weights),
}


def get_fitness_trend(connection: sqlite3.Connection, today: date, metrics: list[TrendMetric] | None = None,
                      start_date: str | None = None, end_date: str | None = None,
                      group_by: Literal["week", "month"] = "week") -> str:
    """`today` is the Berlin day of the call. An empty list of metrics counts as not given."""
    asked = [name for name in _METRICS if not metrics or name in metrics]
    recorded = {name: _METRICS[name].values(connection, date.min, date.max) for name in asked}
    days = [one for values in recorded.values() for one in values]
    period = (start_date, end_date, today, group_by, _DEFAULT_COUNT[group_by])
    latest = max(days, default=None)
    begin, end = whole_period(*period, latest=latest)
    age = data_age(connection, {_METRICS[name].data for name in asked}, begin.isoformat(), end.isoformat())
    rows = spans(*period, min(days), latest=latest) if days else []
    first, last = (rows[0].first, rows[-1].last) if rows else (begin, end)
    found = {
        name: values for name in asked
        if (values := {one: value for one, value in recorded[name].items() if first <= one <= last})
    }
    if not found:
        names = [_METRICS[name].name for name in asked]
        listed = " or ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)
        raise ReadableError(f"No {listed} from {day(first.isoformat())} to {day(last.isoformat())}.", age=age)

    shown = [_METRICS[name] for name in found]
    cells = [
        tuple(_METRICS[name].show(average(value for one, value in values.items() if span.first <= one <= span.last))
              for name, values in found.items())
        for span in rows[-MAX_ROWS:]
    ]
    table = Table(
        (GROUP_COLUMNS[group_by], *(metric.column for metric in shown)),
        [(span_name(span, group_by), *figures) for span, figures in zip(rows[-MAX_ROWS:], cells)],
        f"Fitness trend from {day(first.isoformat())} to {day(last.isoformat())}, averages by {group_by}",
    )
    notes = _units([metric for metric in shown if metric.unit])
    notes += [f"{_METRICS[name].title}: not recorded in this period." for name in asked if name not in found]
    notes += _gaps(shown, cells, group_by)
    if begin < min(days):
        notes.append(f"No data before {day(min(days).isoformat())}.")
    if len(rows) > MAX_ROWS:
        only = "" if len(asked) == len(_METRICS) else f", metrics={json.dumps(asked)}"
        notes.append(call_again(rows[:-MAX_ROWS], group_by) + only)
    return write([Section("trend", [table, "\n".join(notes)] if notes else [table])], age)


def _gaps(shown: list[_Metric], cells: list[tuple[str | None, ...]], group_by: str) -> list[str]:
    """How many rows have no figure: an AI client that leaves them out of its own table can say so."""
    counts = [sum(figure is None for figure in column) for column in zip(*cells)]
    named = [f"{metric.name} {count} of {len(cells)}" for metric, count in zip(shown, counts) if count]
    return [f"{group_by.capitalize()}s without a figure: {', '.join(named)}."] if named else []


def _units(from_workouts: list[_Metric]) -> list[str]:
    if not from_workouts:
        return []
    units = ", ".join(f"{metric.name} in {metric.unit}" for metric in from_workouts)
    exist = "Both exist" if len(from_workouts) > 1 else "It exists"
    return [f"{units[0].upper()}{units[1:]}. {exist} only on days with a Watch Workout."]
