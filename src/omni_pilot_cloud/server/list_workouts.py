"""The tool list_workouts: the Workout Entries of a period, 50 to a page."""
from __future__ import annotations

import re
import sqlite3
from datetime import date

from omni_pilot_cloud.days import day
from omni_pilot_cloud.server.answer import MAX_ROWS, ReadableError, Section, Table, write
from omni_pilot_cloud.server.data_age import data_age
from omni_pilot_cloud.server.entries import Entry, entries
from omni_pilot_cloud.server.formats import clock, km, time_of_day, whole
from omni_pilot_cloud.server.periods import period
from omni_pilot_cloud.server.strength import session_name
from omni_pilot_cloud.server.workouts import (
    STRENGTH,
    age_with_workouts,
    data_asked,
    find_kind,
    in_period,
    kind_of,
    means_strength,
    zone3_cell,
    zone3_notes,
)
from omni_pilot_cloud.workout_links import Missing

_COLUMNS = ("Date", "Start", "Type", "Duration", "Avg HR", "Zone 3+", "Effort", "Distance", "Note", "ID")
_NOTES: dict[Missing, str] = {
    "not_logged": "not logged in MacroFactor", "not_reached": "no strength data yet", "no_export": "no export yet",
    "too_far": "not linked", "ambiguous": "not linked", "no_duration": "not linked",
}
_CURSOR = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z)/(.+)", re.DOTALL)


def list_workouts(connection: sqlite3.Connection, today: date, start_date: str | None = None,
                  end_date: str | None = None, type: str | None = None, cursor: str | None = None) -> str:
    """`today` is the Berlin day of the call. The cursor is `<start_utc>/<workout_id>` of the last entry shown."""
    age = age_with_workouts(connection, data_asked(type is not None and means_strength(type)))
    newest = date.fromisoformat(age.workouts)
    first, last = period(start_date, end_date, max(today, newest))
    after = None if cursor is None else _parse_cursor(cursor)
    kind = None if type is None else find_kind(connection, type)
    start, end = first.isoformat(), last.isoformat()

    found = sorted(entries(connection, in_period(connection, start, end, kind)), key=_place, reverse=True)
    if not found:
        what = "workout" if kind is None else f"workout of the type {kind.label}"
        raise ReadableError(f"No {what} from {day(start)} to {day(end)}.",
                            age=data_age(connection, data_asked(kind == STRENGTH), start, end))
    rest = found if after is None else [entry for entry in found if _place(entry) < after]
    if not rest:
        raise ReadableError("No workout of this period comes after the cursor. "
                            "Leave cursor out to start at the newest workout.", age=age)

    page, left = rest[:MAX_ROWS], len(rest) - MAX_ROWS
    skipped = len(found) - len(rest)
    count = f"{len(found)} workout{'' if len(found) == 1 else 's'}"
    title = (f"{count} from {day(start)} to {day(end)}, newest first. "
             f"This page: {skipped + 1} to {skipped + len(page)}.")
    table = Table(_COLUMNS, [_row(entry) for entry in page], title, frozenset({"Note"}))
    parts: list[str | Table] = [table, *zone3_notes(page)]
    if left > 0:
        parts.append(_note(left, start, end, kind.label if kind else None, page[-1]))
    with_strength = any(kind_of(entry.first) == STRENGTH for entry in found)
    return write([Section("list", parts)], data_age(connection, data_asked(with_strength), start, end))


def _place(entry: Entry) -> tuple[str, str]:
    """Two workouts of one session are where the first of them is."""
    return entry.first.start_utc, entry.first.workout_id


def _parse_cursor(text: str) -> tuple[str, str]:
    found = _CURSOR.fullmatch(text)
    if found is None:
        raise ReadableError("cursor has to be the one from the end of an earlier list_workouts answer, "
                            "in the form 2026-01-05T06:00:00Z/TEST-1.")
    return found.group(1), found.group(2)


def _note(left: int, start: str, end: str, type_label: str | None, last: Entry) -> str:
    kind = "" if type_label is None else f", type={type_label}"
    return (f"{left} more. For the rest, call again with start_date={start}, end_date={end}{kind}, "
            f"cursor={'/'.join(_place(last))}")


def _row(entry: Entry) -> tuple[str | None, ...]:
    first = entry.first
    return (
        day(first.date), time_of_day(first.start_time), _type(entry), clock(entry.duration_s),
        whole(entry.avg_heart_rate), zone3_cell(entry), entry.effort_text, km(first.distance_m),
        None if entry.missing is None else _NOTES[entry.missing], first.workout_id,
    )


def _type(entry: Entry) -> str:
    """`Strength training: Lower A + Upper A`; without sessions the workout's own type."""
    if not entry.sessions:
        return entry.first.title
    return f"{STRENGTH.label}: {' + '.join(session_name(session) for session in entry.sessions)}"
