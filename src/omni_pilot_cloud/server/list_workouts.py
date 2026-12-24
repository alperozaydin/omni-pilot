"""The tool list_workouts: the Watch Workouts of a period, 50 to a page."""
from __future__ import annotations

import re
import sqlite3
from datetime import date

from omni_pilot_cloud.server.answer import MAX_ROWS, ReadableError, Section, Table, write
from omni_pilot_cloud.server.formats import clock, day, effort, km, time_of_day, whole
from omni_pilot_cloud.server.periods import period
from omni_pilot_cloud.server.workouts import (
    Summary,
    age_with_workouts,
    find_kind,
    in_period,
    zone3_cell,
    zone3_notes,
)

_COLUMNS = ("Date", "Start", "Type", "Duration", "Avg HR", "Zone 3+", "Effort", "Distance", "ID")
_CURSOR = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z)/(.+)", re.DOTALL)


def list_workouts(connection: sqlite3.Connection, today: date, start_date: str | None = None,
                  end_date: str | None = None, type: str | None = None, cursor: str | None = None) -> str:
    """`today` is the Berlin day of the call. The cursor is `<start_utc>/<workout_id>` of the last workout shown."""
    age = age_with_workouts(connection)
    newest = date.fromisoformat(age.workouts)
    first, last = period(start_date, end_date, max(today, newest))
    after = None if cursor is None else _parse_cursor(cursor)
    kind = None if type is None else find_kind(connection, type)
    start, end = first.isoformat(), last.isoformat()

    found = in_period(connection, start, end, kind)
    if not found:
        what = "workout" if kind is None else f"workout of the type {kind.label}"
        raise ReadableError(f"No {what} from {day(start)} to {day(end)}.", age=age)
    rest = found if after is None else [other for other in found if (other.start_utc, other.workout_id) < after]
    if not rest:
        raise ReadableError("No workout of this period comes after the cursor. "
                            "Leave cursor out to start at the newest workout.", age=age)

    page, left = rest[:MAX_ROWS], len(rest) - MAX_ROWS
    skipped = len(found) - len(rest)
    count = f"{len(found)} workout{'' if len(found) == 1 else 's'}"
    title = (f"{count} from {day(start)} to {day(end)}, newest first. "
             f"This page: {skipped + 1} to {skipped + len(page)}.")
    parts: list[str | Table] = [Table(_COLUMNS, [_row(summary) for summary in page], title), *zone3_notes(page)]
    if left > 0:
        parts.append(_note(left, start, end, kind.label if kind else None, page[-1]))
    return write([Section("list", parts)], age)


def _parse_cursor(text: str) -> tuple[str, str]:
    found = _CURSOR.fullmatch(text)
    if found is None:
        raise ReadableError("cursor has to be the one from the end of an earlier list_workouts answer, "
                            "in the form 2026-01-05T06:00:00Z/TEST-1.")
    return found.group(1), found.group(2)


def _note(left: int, start: str, end: str, type_label: str | None, last: Summary) -> str:
    kind = "" if type_label is None else f", type={type_label}"
    return (f"{left} more. For the rest, call again with start_date={start}, end_date={end}{kind}, "
            f"cursor={last.start_utc}/{last.workout_id}")


def _row(summary: Summary) -> tuple[str | None, ...]:
    return (
        day(summary.date), time_of_day(summary.start_time), summary.title, clock(summary.duration_s),
        whole(summary.avg_heart_rate), zone3_cell(summary), effort(summary.effort, summary.effort_is_estimate),
        km(summary.distance_m), summary.workout_id,
    )
