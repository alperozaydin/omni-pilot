"""The tool get_nutrition: calories, macros, body weight and steps by day, or their averages by week or month."""
from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import date

from omni_pilot_cloud.days import day, day_ranges
from omni_pilot_cloud.server.answer import MAX_ROWS, ReadableError, Section, Table, write
from omni_pilot_cloud.server.data_age import data_age
from omni_pilot_cloud.server.formats import kg, whole, with_target
from omni_pilot_cloud.server.nutrition import DayLog, average, days_between, first_and_last_day, nearest_days
from omni_pilot_cloud.server.periods import (
    GROUP_COLUMNS,
    GroupBy,
    Span,
    call_again,
    days_of,
    span_name,
    spans,
    whole_period,
)

_DEFAULT_COUNT: dict[GroupBy, int] = {"day": 7, "week": 4, "month": 6}
_FIGURES = ("Calories", "Protein", "Fat", "Carbs", "Expenditure", "Weight", "Trend weight", "Steps")


def get_nutrition(connection: sqlite3.Connection, today: date, start_date: str | None = None,
                  end_date: str | None = None, group_by: GroupBy = "day") -> str:
    """`today` is the Berlin day of the call. Food logged ahead for a later day still belongs to the default period."""
    covered = first_and_last_day(connection)
    if covered is None:
        raise ReadableError("There is no nutrition data in the Health Index yet.",
                            age=data_age(connection, ("nutrition",)))
    first_data, last_data = covered
    asked = (start_date, end_date, today, group_by, _DEFAULT_COUNT[group_by])
    begin, end = whole_period(*asked, latest=last_data)
    age = data_age(connection, ("nutrition",), begin.isoformat(), end.isoformat())
    rows = spans(*asked, first_data, latest=last_data)
    first, last = rows[0].first, rows[-1].last
    logs = days_between(connection, first, last)
    if not logs:
        nearest = " and ".join(day(other) for other in nearest_days(connection, first, last) if other)
        raise ReadableError(f"No nutrition data from {_day(first)} to {_day(last)}. "
                            f"Nearest days with data: {nearest}.", age=age)

    by_day = group_by == "day"
    shown = rows[-MAX_ROWS:]
    kind = "by day" if by_day else f"daily averages by {group_by}"
    title = f"Nutrition from {_day(first)} to {_day(last)}, {kind}. Targets in brackets."
    has_averages = not by_day or len(rows) > 1
    if by_day:
        table = _day_table(shown, logs, title, _averages(list(logs.values())) if has_averages else None)
    else:
        table = _average_table(shown, logs, group_by, title)

    notes = _left_out_days(logs) if has_averages else []
    missing = [one for one in days_of(max(first, first_data), last) if one not in logs]
    if missing:
        notes.append(f"No data: {day_ranges(missing)}.")
    if begin < first_data:
        notes.append(f"No data before {_day(first_data)}.")
    if len(rows) > len(shown):
        notes.append(call_again(rows[:-MAX_ROWS], group_by, still_averaged=by_day))
    return write([Section("nutrition", [table, "\n".join(notes)] if notes else [table])], age)


def _day(value: date) -> str:
    return day(value.isoformat())


def _day_table(shown: list[Span], logs: dict[date, DayLog], title: str,
               averages: tuple[str | None, ...] | None) -> Table:
    notes = [_day_note(logs.get(span.first)) for span in shown]
    without = "" if any(notes) else None  # None in every row leaves the column out
    rows = [(span_name(span, "day"), *_figures(logs.get(span.first)), note or without)
            for span, note in zip(shown, notes)]
    if averages is not None:
        rows.append(("Average", *averages, without))
    return Table((GROUP_COLUMNS["day"], *_FIGURES, "Note"), rows, title, frozenset({"Note"}))


def _day_note(log: DayLog | None) -> str | None:
    if log is None:
        return "no data"
    notes = [
        text for text, applies in (("no food logged", not log.with_food), ("partly logged", log.partly_logged),
                                   ("steps so far", log.steps_unfinished)) if applies
    ]
    return ", ".join(notes) or None


def _figures(log: DayLog | None) -> tuple[str | None, ...]:
    if log is None:
        return (None,) * len(_FIGURES)
    return (
        with_target(log.calories_kcal, log.target_calories_kcal), with_target(log.protein_g, log.target_protein_g),
        with_target(log.fat_g, log.target_fat_g), with_target(log.carbs_g, log.target_carbs_g),
        whole(log.expenditure_kcal), kg(log.weight_kg), kg(log.trend_weight_kg), whole(log.steps),
    )


def _average_table(shown: list[Span], logs: dict[date, DayLog], group_by: GroupBy, title: str) -> Table:
    rows = []
    for span in shown:
        days = days_of(span.first, span.last)
        found = [logs[one] for one in days if one in logs]
        full = sum(log.fully_logged for log in found)
        rows.append((span_name(span, group_by), f"{full} of {len(days)}", *_averages(found)))
    return Table((GROUP_COLUMNS[group_by], "Days", *_FIGURES), rows, title)


def _averages(logs: list[DayLog]) -> tuple[str | None, ...]:
    """Calories, macros and targets count full days with food, steps finished days, and the rest every day it has."""
    full = [log for log in logs if log.fully_logged]

    def of(days: list[DayLog], figure: Callable[[DayLog], float | None]) -> float | None:
        return average(figure(log) for log in days)

    return (
        with_target(of(full, lambda log: log.calories_kcal), of(full, lambda log: log.target_calories_kcal)),
        with_target(of(full, lambda log: log.protein_g), of(full, lambda log: log.target_protein_g)),
        with_target(of(full, lambda log: log.fat_g), of(full, lambda log: log.target_fat_g)),
        with_target(of(full, lambda log: log.carbs_g), of(full, lambda log: log.target_carbs_g)),
        whole(of(logs, lambda log: log.expenditure_kcal)),
        kg(of(logs, lambda log: log.weight_kg)),
        kg(of(logs, lambda log: log.trend_weight_kg)),
        whole(of([log for log in logs if not log.steps_unfinished], lambda log: log.steps)),
    )


def _left_out_days(logs: dict[date, DayLog]) -> list[str]:
    """The line that names the days the averages leave out, when there are any."""
    reasons = {
        "no food logged": [one for one, log in logs.items() if not log.with_food],
        "partly logged": [one for one, log in logs.items() if log.partly_logged],
    }
    unfinished = [one for one, log in logs.items() if log.steps_unfinished]
    named = [f"{day_ranges(days)} ({reason})" for reason, days in reasons.items() if days]
    texts = [f"Not in the averages of calories, macros and targets: {', '.join(named)}."] if named else []
    if unfinished:
        texts.append(f"Steps leave out {day_ranges(unfinished)}.")
    return [" ".join(texts)] if texts else []
