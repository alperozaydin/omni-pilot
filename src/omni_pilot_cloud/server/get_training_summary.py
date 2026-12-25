"""The tool get_training_summary: what each week or month had, with every training counted once."""
from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Iterable
from datetime import date
from math import fsum
from typing import Literal

from omni_pilot_cloud.days import day, day_ranges
from omni_pilot_cloud.open_problems import Data
from omni_pilot_cloud.server.answer import MAX_ROWS, Notes, ReadableError, Section, Table, write
from omni_pilot_cloud.server.data_age import data_age
from omni_pilot_cloud.server.entries import Entry, entries
from omni_pilot_cloud.server.formats import clock, km, load
from omni_pilot_cloud.server.periods import GROUP_COLUMNS, Span, call_again, span_name, spans, whole_period
from omni_pilot_cloud.server.strength import left_out_note, muscle_sets
from omni_pilot_cloud.server.workouts import (
    STRENGTH,
    Summary,
    age_with_workouts,
    first_and_last_day,
    in_period,
    kind_of,
    nearest_days,
)

_DATA: tuple[Data, ...] = ("workouts", "strength")  # sessions without a Watch Workout have a line of their own
_DEFAULT_COUNT = {"week": 4, "month": 6}
_NOTES = Notes(sections=lambda names: "",
               rows=lambda count: f"… {count} more rows don't fit in this answer. Ask for a shorter period.")
_MUSCLES = "Working Sets per muscle group, as MacroFactor counts them (a secondary muscle gets half a set)"


def get_training_summary(connection: sqlite3.Connection, today: date, start_date: str | None = None,
                         end_date: str | None = None, group_by: Literal["week", "month"] = "week") -> str:
    """`today` is the Berlin day of the call."""
    age_with_workouts(connection, _DATA)
    first_data, last_data = first_and_last_day(connection)
    asked = (start_date, end_date, today, group_by, _DEFAULT_COUNT[group_by])
    begin_asked, end_asked = whole_period(*asked, latest=last_data)
    age = data_age(connection, _DATA, begin_asked.isoformat(), end_asked.isoformat())
    rows = spans(*asked, first_data, latest=last_data)
    first, last = rows[0].first.isoformat(), rows[-1].last.isoformat()
    if not in_period(connection, first, last, None):
        nearest = [nearest_days(connection, first, None)[0], nearest_days(connection, last, None)[1]]
        named = " and ".join(day(other) for other in nearest if other)
        raise ReadableError(f"No workouts from {day(first)} to {day(last)}. Nearest days with one: {named}.", age=age)

    shown, left = rows[-MAX_ROWS:], rows[:-MAX_ROWS]
    begin = shown[0].first.isoformat()
    by_span: dict[Span, list[Entry]] = {span: [] for span in shown}
    for entry in entries(connection, in_period(connection, begin, last, None)):
        started = date.fromisoformat(entry.first.date)
        by_span[next(span for span in shown if span.first <= started <= span.last)].append(entry)
    everything = [entry for found in by_span.values() for entry in found]

    title = f"Training from {day(first)} to {day(last)}, by {group_by}"
    columns = (GROUP_COLUMNS[group_by], "Workouts", "By type", "Active time", "Zone 3+")
    parts: list[str | Table] = [
        Table(columns, [(span_name(span, group_by), *_row(found)) for span, found in by_span.items()], title)]
    muscles = muscle_sets(connection, begin, last)
    table = _muscle_table(by_span, muscles, group_by)
    if table is not None:
        parts.append(table)

    notes = [*_gaps(everything), *_missing_muscles(everything, muscles, table is not None)]
    left_out = left_out_note(connection, begin, last)
    if left_out:
        notes.append(left_out)
    if begin_asked < first_data:
        notes.append(f"No workouts before {day(first_data.isoformat())}.")
    if left:
        notes.append(call_again(left, group_by))
    if notes:
        parts.append("\n".join(notes))
    return write([Section("summary", parts)], age, _NOTES)


def _row(found: list[Entry]) -> tuple[str | None, ...]:
    workouts = [one for entry in found for one in entry.workouts]
    return (str(len(found)), _types(found), clock(_total(found, (one.duration_s for one in workouts))),
            clock(_total(found, (one.zone3_s for one in workouts))))


def _total(found: list[Entry], figures: Iterable[float | None]) -> float | None:
    """What there is, added up. A gap when no workout has it, and a real zero without any workout."""
    recorded = [figure for figure in figures if figure is not None]
    return fsum(recorded) if recorded or not found else None


def _types(found: list[Entry]) -> str | None:
    """`Strength training 3, Running 2 (14.20 km)`. A total distance over all types would say nothing."""
    counts = Counter(kind_of(entry.first).label for entry in found)
    texts = []
    for label, count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
        meters = [one.distance_m for entry in found for one in entry.workouts
                  if kind_of(one).label == label and one.distance_m is not None]
        texts.append(f"{label} {count} ({km(fsum(meters))})" if meters else f"{label} {count}")
    return ", ".join(texts) or None


def _muscle_table(by_span: dict[Span, list[Entry]], muscles: dict[str, dict[str, float]],
                  group_by: Literal["week", "month"]) -> Table | None:
    """One column per week or month. A gap where strength workouts have no figures yet, 0 where there were none."""
    totals = Counter()
    for figures in muscles.values():
        totals.update(figures)
    groups = sorted((group for group, total in totals.items() if total), key=lambda group: (-totals[group], group))
    if not groups:
        return None

    def cell(span: Span, found: list[Entry], group: str) -> str | None:
        there = [figures for on, figures in muscles.items() if span.first.isoformat() <= on <= span.last.isoformat()]
        if not there and any(_is_strength(entry.first) for entry in found):
            return None
        return load(fsum(figures.get(group, 0) for figures in there))

    names = [_short_name(span, group_by) for span in by_span]
    rows = [(group, *(cell(span, found, group) for span, found in by_span.items())) for group in groups]
    return Table(("Muscle group", *names), rows, _MUSCLES)


def _short_name(span: Span, group_by: Literal["week", "month"]) -> str:
    """`15 Dec`, or `Jan 2026`."""
    if group_by == "month":
        return span_name(Span(span.first, span.last), group_by)
    return " ".join(day(span.first.isoformat()).split()[1:3])


def _is_strength(summary: Summary) -> bool:
    return kind_of(summary) == STRENGTH


def _gaps(everything: list[Entry]) -> list[str]:
    """The lines about sums that miss a workout."""
    zones = sum(any(one.zone3_s is None or one.zones_cover_little for one in entry.workouts) for entry in everything)
    times = sum(any(one.duration_s is None for one in entry.workouts) for entry in everything)
    notes = []
    if zones:
        notes.append(f"Zone 3+ Time may be higher: {_workouts(zones)} no or only partly recorded heart rate zones.")
    if times:
        notes.append(f"Active time may be higher: {_workouts(times)} none recorded.")
    return notes


def _workouts(count: int) -> str:
    return "1 workout has" if count == 1 else f"{count} workouts have"


def _missing_muscles(everything: list[Entry], muscles: dict[str, dict[str, float]], with_table: bool) -> list[str]:
    """MacroFactor's muscle groups lag behind its own log, and a workout can have no sets at all."""
    without = [entry.first.date for entry in everything
               if _is_strength(entry.first) and entry.first.date not in muscles]
    if not without:
        return []
    days = day_ranges(sorted({date.fromisoformat(one) for one in without}))
    one = len(without) == 1
    text = f"No muscle-group figures for the strength workout{'' if one else 's'} on {days}"
    return [f"{text}, so {'its' if one else 'their'} sets are missing above." if with_table else f"{text}."]
