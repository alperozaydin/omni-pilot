"""The tool get_exercise_history: one exercise, session by session.

Only a full name gets figures, the current or an old one. Anything else gets the closest names, even if only one is
close: figures for another exercise than the user meant would look right.
"""
from __future__ import annotations

import re
import sqlite3
from datetime import date
from difflib import SequenceMatcher

from omni_pilot_cloud.days import day, day_ranges
from omni_pilot_cloud.health_index import plain_name
from omni_pilot_cloud.server.answer import GAP, MAX_ROWS, Notes, ReadableError, Section, Table, write
from omni_pilot_cloud.server.data_age import data_age
from omni_pilot_cloud.server.formats import kg, letters, load, one_line
from omni_pilot_cloud.server.strength import (
    Done,
    Session,
    age_of_period,
    best_set,
    counted_sessions,
    e1rm,
    exercise_names,
    linked_period,
    logged_names,
    no_e1rm_note,
    notes_of_period,
    nothing_in_period,
    nothing_linked,
    session_name,
    set_text,
    sets_text,
    unlinked_sessions,
)

_DAYS = 182  # 26 weeks
_CLOSEST = 10  # names in an error
_ALIKE = 0.6  # of difflib's ratio
_LONGEST_NAME = 60  # of an unknown exercise, repeated in the error

_COLUMNS = ("Date", "Session", "Working Sets", "Reps", "Best set", "e1RM", "ID")
_NOTES = Notes(sections=lambda names: "",
               rows=lambda count: f"… {count} more sessions don't fit in this answer. Ask for a shorter period.")


def get_exercise_history(connection: sqlite3.Connection, today: date, exercise: str, start_date: str | None = None,
                         end_date: str | None = None) -> str:
    """`today` is the Berlin day of the call."""
    sessions = counted_sessions(connection)
    if not sessions:
        raise nothing_linked(connection)
    name = _find(connection, sessions, exercise)
    shown_name = one_line(name) or GAP
    times = [(workout_id, session, done) for workout_id, session in sessions for done in session.exercises
             if done.exercise == name]
    days = sorted({date.fromisoformat(session.date) for _, session, _ in times})
    asked = (days, start_date, end_date, today, _DAYS)
    found = linked_period(*asked)
    if found is None:
        raise nothing_in_period(connection, f"linked strength sessions with {shown_name}", *asked)
    first, last = (one.isoformat() for one in found)
    times = [one for one in times if first <= one[1].date <= last]

    count = f"{len(times)} session{'' if len(times) == 1 else 's'}"
    when = f"on {day(first)}" if len(times) == 1 else f"from {day(first)} to {day(last)}"
    title = f"{shown_name}, {count} {when}. Sets as kg × reps @ RIR."
    notes = [no_e1rm_note(name, [one for _, _, done in times for one in done.sets])]
    others = [one_line(other) for other in logged_names(connection, name)]
    if others:
        notes.append(f"Also logged as: {', '.join(others)}.")
    left = times[:-MAX_ROWS]
    if left:
        text = "1 earlier session is left out. For it" if len(left) == 1 else (
            f"{len(left)} earlier sessions are left out. For them")
        notes.append(f"{text}, call again with exercise={shown_name}, start_date={left[0][1].date}, "
                     f"end_date={left[-1][1].date}")
    notes += notes_of_period(connection, *asked)
    parts = [Table(_COLUMNS, [_row(*one) for one in times[-MAX_ROWS:]], title), *filter(None, notes)]
    return write([Section("history", parts)], age_of_period(connection, *asked), _NOTES)


def _row(workout_id: str, session: Session, done: Done) -> tuple[str | None, ...]:
    best = best_set(done.exercise, done.sets)
    reps = [one.reps for one in done.sets if one.reps is not None]
    return (day(session.date), session_name(session), sets_text(done.sets), load(sum(reps)) if reps else None,
            set_text(best), kg(e1rm(done.exercise, best)), workout_id)


def _find(connection: sqlite3.Connection, sessions: list[tuple[str, Session]], asked: str) -> str:
    """The current name of the exercise that `asked` is a full name of. Raises ReadableError with the closest ones."""
    last_done = {done.exercise: session.date for _, session in sessions for done in session.exercises}
    names = exercise_names(connection)
    wanted = letters(asked)
    matches = {current for other, current in names.items() if wanted and letters(other) == wanted}
    if len(matches) > 1:  # they differ only in punctuation
        matches = {names[plain_name(asked)]} if plain_name(asked) in names else matches
    linked = matches & last_done.keys()
    if len(linked) == 1:
        return linked.pop()
    if len(matches) == 1:
        raise _never_linked(connection, matches.pop())

    text = f'No exercise is called "{one_line(asked, _LONGEST_NAME)}"'
    closest = _closest(asked, names, last_done)
    if closest:
        listed = ", ".join(f"{one_line(name) or GAP} (last done {day(last_done[name])})" for name in closest)
        raise ReadableError(f"{text}. Closest: {listed}.", age=data_age(connection, ("strength",)))
    newest = sorted(sorted(last_done), key=last_done.get, reverse=True)[:_CLOSEST]
    listed = ", ".join(f"{one_line(name) or GAP} ({day(last_done[name])})" for name in newest)
    raise ReadableError(f"{text}, and none is close. Last done: {listed}.", age=data_age(connection, ("strength",)))


def _never_linked(connection: sqlite3.Connection, name: str) -> ReadableError:
    days = sorted({date.fromisoformat(session.date)
                   for session in unlinked_sessions(connection, date.min.isoformat(), date.max.isoformat())
                   if any(done.exercise == name for done in session.exercises)})
    return ReadableError(f"{one_line(name) or GAP} was only done in sessions without a linked Watch Workout, "
                         f"and those don't count: {day_ranges(days)}.", age=data_age(connection, ("strength",)))


def _closest(asked: str, names: dict[str, str], last_done: dict[str, str]) -> list[str]:
    """The current names with a word of `asked` in them or spelled much like it, best first."""
    plain, words = plain_name(asked), _words(asked)
    scores: dict[str, tuple[int, float]] = {}
    for other, current in names.items():
        shared, ratio = len(words & _words(other)), SequenceMatcher(None, plain, other).ratio()
        if current in last_done and (shared or ratio >= _ALIKE):
            scores[current] = max(scores.get(current, (0, 0)), (shared, ratio))
    return sorted(sorted(scores), key=scores.get, reverse=True)[:_CLOSEST]


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.casefold()))
