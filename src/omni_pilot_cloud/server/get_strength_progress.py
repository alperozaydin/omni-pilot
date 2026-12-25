"""The tool get_strength_progress: every exercise in one line, the best of the first and of the last 4 weeks."""
from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from datetime import date, timedelta

from omni_pilot_cloud.days import day
from omni_pilot_cloud.server.answer import GAP, MAX_ROWS, Notes, Section, Table, write
from omni_pilot_cloud.server.data_age import data_age
from omni_pilot_cloud.server.formats import kg, one_line
from omni_pilot_cloud.server.strength import (
    Session,
    Set,
    best_set,
    change_between,
    counted_sessions,
    e1rm,
    linked_period,
    notes_of_period,
    nothing_in_period,
    nothing_linked,
    set_text,
)

_DAYS = 91  # 13 weeks
_WINDOW = timedelta(days=28)
_FEWEST_DAYS = 56  # with less, the two windows would overlap

_COMPARED = ("Exercise", "Sessions", "Best, first 4 weeks", "Best, last 4 weeks", "Change", "Last done")
_NOT_COMPARED = ("Exercise", "Sessions", "Best set", "Last done")
_NOTES = Notes(sections=lambda names: "", rows=lambda count: f"… {count} more exercises don't fit in this answer. "
                                                             "get_exercise_history shows any of them.")


def get_strength_progress(connection: sqlite3.Connection, today: date, start_date: str | None = None,
                          end_date: str | None = None) -> str:
    """`today` is the Berlin day of the call."""
    sessions = [session for _, session in counted_sessions(connection)]
    if not sessions:
        raise nothing_linked(connection)
    asked = (sorted({date.fromisoformat(session.date) for session in sessions}), start_date, end_date, today, _DAYS)
    found = linked_period(*asked)
    if found is None:
        raise nothing_in_period(connection, "linked strength sessions", *asked)
    first, last = found
    length = (last - first).days + 1
    windows = [(first, first + _WINDOW - timedelta(days=1)), (last - _WINDOW + timedelta(days=1), last)]

    title = f"Strength from {_day(first)} to {_day(last)}. Best sets as kg × reps @ RIR, e1RM in brackets."
    if length < _FEWEST_DAYS:
        columns, windows = _NOT_COMPARED, [(first, last)]
        notes = [f"The period has {length} day{'' if length == 1 else 's'}. "
                 f"Comparing the first with the last 4 weeks needs at least {_FEWEST_DAYS}."]
    else:
        columns, notes = _COMPARED, []
        names = ("First 4 weeks", "Last 4 weeks")
        title += "\n" + " ".join(f"{name}: {_day(begin)} to {_day(end)}." for name, (begin, end) in zip(names, windows))

    by_exercise = _sets_by_day(session for session in sessions if first <= date.fromisoformat(session.date) <= last)
    ordered = sorted(sorted(by_exercise), key=lambda name: by_exercise[name][-1][0], reverse=True)
    rows = [_row(name, by_exercise[name], windows) for name in ordered[:MAX_ROWS]]
    left = ordered[MAX_ROWS:]
    if left:
        notes.append(f"{len(left)} more exercise{'' if len(left) == 1 else 's'}, last done on "
                     f"{_day(by_exercise[left[0]][-1][0])} or earlier. get_exercise_history shows any of them.")
    notes += notes_of_period(connection, *asked)
    table = Table(columns, rows, title)
    return write([Section("strength", [table, "\n".join(notes)] if notes else [table])], data_age(connection), _NOTES)


def _day(value: date) -> str:
    return day(value.isoformat())


def _sets_by_day(sessions: Iterable[Session]) -> dict[str, list[tuple[date, tuple[Set, ...]]]]:
    """By exercise: the day and the sets of each session that has it, oldest first."""
    found: dict[str, list[tuple[date, tuple[Set, ...]]]] = {}
    for session in sessions:
        for done in session.exercises:
            found.setdefault(done.exercise, []).append((date.fromisoformat(session.date), done.sets))
    return found


def _row(exercise: str, times: list[tuple[date, tuple[Set, ...]]],
         windows: list[tuple[date, date]]) -> tuple[str | None, ...]:
    best = []
    for begin, end in windows:
        sets = [one for on, done in times if begin <= on <= end for one in done]
        best.append(best_set(exercise, sets) if sets else None)
    cells = [None if one is None else _best_text(exercise, one) for one in best]
    if len(windows) == 2:
        cells.append("not enough data" if None in best else change_between(exercise, *best) or None)
    return one_line(exercise) or GAP, str(len(times)), *cells, _day(times[-1][0])


def _best_text(exercise: str, one: Set) -> str:
    estimate = e1rm(exercise, one)
    return set_text(one) if estimate is None else f"{set_text(one)} ({kg(estimate)})"
