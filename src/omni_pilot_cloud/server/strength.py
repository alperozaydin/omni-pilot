"""Strength Sessions with their Working Sets, and every calculation on sets.

The Watch Workout is the source of truth: a session counts only when a Workout Link joins it to one, so
`linked_sessions` is the only way to sessions that count. Sessions are never compared by their names.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import date

from omni_pilot_cloud.days import day, day_ranges
from omni_pilot_cloud.health_index import plain_name
from omni_pilot_cloud.server.answer import GAP, ReadableError
from omni_pilot_cloud.server.data_age import DataAge, data_age
from omni_pilot_cloud.server.formats import decimal, load, one_line, signed, whole
from omni_pilot_cloud.server.periods import period

SAME_WORKOUT = 0.5  # share of all their exercises that two workouts have in common

_WARM_UP = "Warm-Up Set"
_LOAD_ON_TOP = "weighted"  # names that begin so have load on top of body weight
_MOST_REPS = 12  # with RIR, for an e1RM
_LACKS_SOMETHING = "no set has all it needs"


@dataclass(frozen=True)
class Set:
    load: float | None  # in kg, None without load
    reps: float | None
    rir: float | None


@dataclass(frozen=True)
class Done:
    """An exercise in one session."""

    exercise: str  # its current name
    superset: str | None
    sets: tuple[Set, ...]  # Working Sets only


@dataclass(frozen=True)
class Session:
    key: str
    date: str
    duration_s: float | None
    program: str | None
    name: str | None
    exercises: tuple[Done, ...]  # each one once, at its first place
    warm_ups: int


def linked_sessions(connection: sqlite3.Connection) -> dict[str, list[Session]]:
    """The sessions that count, by workout ID: the workouts by their start, the sessions of each in the day's order."""
    found: dict[str, list[Session]] = {}
    by_key = {session.key: session for session in _sessions(
        connection, "session_key IN (SELECT session_key FROM workout_links)")}
    links = connection.execute(
        "SELECT workout_id, session_key FROM workout_links JOIN watch_workouts USING (workout_id) "
        "JOIN strength_sessions USING (session_key) ORDER BY start_utc, workout_id, position, session_key")
    for link in links:
        found.setdefault(link["workout_id"], []).append(by_key[link["session_key"]])
    return found


def counted_sessions(connection: sqlite3.Connection) -> list[tuple[str, Session]]:
    """Every session that counts, once, oldest first, with the ID of the (first) workout that recorded it."""
    found: dict[str, tuple[str, Session]] = {}
    for workout_id, sessions in linked_sessions(connection).items():
        for session in sessions:
            found.setdefault(session.key, (workout_id, session))
    return list(found.values())


def session_name(session: Session) -> str:
    """For showing it. Names change, so nothing is ever compared by them."""
    return one_line(session.name or "") or "Unnamed session"


def unlinked_sessions(connection: sqlite3.Connection, first: str, last: str) -> list[Session]:
    """The sessions from `first` to `last`, both included, that no Watch Workout recorded or that aren't clear."""
    return _sessions(connection, "date BETWEEN ? AND ? AND session_key NOT IN (SELECT session_key FROM workout_links)",
                     (first, last))


def left_out_note(connection: sqlite3.Connection, first: str, last: str) -> str | None:
    """The line about the sessions that a figure for this period leaves out."""
    left_out = unlinked_sessions(connection, first, last)
    if not left_out:
        return None
    days = day_ranges(sorted({date.fromisoformat(session.date) for session in left_out}))
    if len(left_out) == 1:
        return f"1 session in MacroFactor has no linked Watch Workout and doesn't count here: {days}."
    return f"{len(left_out)} sessions in MacroFactor have no linked Watch Workout and don't count here: {days}."


def linked_period(days: list[date], start: str | None, end: str | None, today: date,
                  length: int) -> tuple[date, date] | None:
    """The first and the last of `days` inside the asked period, None when there is none. `days` are in order.

    Exports arrive days or weeks apart. Up to today, the last weeks of a period would often be half empty.
    """
    first, last = _asked_period(days, start, end, today, length)
    inside = [one for one in days if first <= one <= last]
    return (inside[0], inside[-1]) if inside else None


def _asked_period(days: list[date], start: str | None, end: str | None, today: date, length: int) -> tuple[date, date]:
    """Without an end: up to the last of `days`. Without a start: `length` days."""
    return period(start, end, days[-1] if start is None else max(today, days[-1]), length)


def notes_of_period(connection: sqlite3.Connection, days: list[date], start: str | None, end: str | None, today: date,
                    length: int) -> list[str]:
    """The line about the sessions that don't count, for the period as it was asked for.

    Without an end it also names those after the last linked session: their workouts may still arrive.
    """
    first, last = _asked_period(days, start, end, today, length)
    note = left_out_note(connection, first.isoformat(), (date.max if end is None else last).isoformat())
    return [] if note is None else [note]


def age_of_period(connection: sqlite3.Connection, days: list[date], start: str | None, end: str | None, today: date,
                  length: int) -> DataAge:
    """How current the data is, with the open problems of the period as it was asked for. Without an end, also of the
    days after the last linked session."""
    first, last = _asked_period(days, start, end, today, length)
    return data_age(connection, ("strength",), first.isoformat(), None if end is None else last.isoformat())


def nothing_linked(connection: sqlite3.Connection) -> ReadableError:
    """For an index without any session that counts."""
    note = left_out_note(connection, date.min.isoformat(), date.max.isoformat())
    text = "There are no strength workouts with sets in the Health Index yet."
    return ReadableError("\n".join(filter(None, (text, note))), age=data_age(connection, ("strength",)))


def nothing_in_period(connection: sqlite3.Connection, what: str, days: list[date], start: str | None, end: str | None,
                      today: date, length: int) -> ReadableError:
    """For a period without any of `days`."""
    first, last = _asked_period(days, start, end, today, length)
    nearest = [max((one for one in days if one < first), default=None),
               min((one for one in days if one > last), default=None)]
    named = " and ".join(day(one.isoformat()) for one in nearest if one)
    text = f"No {what} from {day(first.isoformat())} to {day(last.isoformat())}. Nearest days with one: {named}."
    notes = notes_of_period(connection, days, start, end, today, length)
    return ReadableError("\n".join([text, *notes]), age=age_of_period(connection, days, start, end, today, length))


def _sessions(connection: sqlite3.Connection, condition: str, values: tuple[str, ...] = ()) -> list[Session]:
    names = exercise_names(connection)
    sets: dict[str, list[sqlite3.Row]] = {}
    for row in connection.execute(
            "SELECT session_key, exercise, superset, set_type, weight_kg, reps, rir "
            "FROM strength_sets AS sets JOIN strength_sessions USING (session_key) "
            f"WHERE {condition} ORDER BY session_key, sets.position", values):
        sets.setdefault(row["session_key"], []).append(row)
    sessions = []
    for row in connection.execute(
            "SELECT session_key, date, duration_s, program, name FROM strength_sessions "
            f"WHERE {condition} ORDER BY date, position, session_key", values):
        logged = sets.get(row["session_key"], [])
        working = [one for one in logged if one["set_type"] != _WARM_UP]
        sessions.append(Session(row["session_key"], row["date"], row["duration_s"], row["program"], row["name"],
                                _exercises(working, names), len(logged) - len(working)))
    return sessions


def _exercises(working: list[sqlite3.Row], names: dict[str, str]) -> tuple[Done, ...]:
    supersets: dict[str, str | None] = {}
    sets: dict[str, list[Set]] = {}
    for row in working:
        name = names[plain_name(row["exercise"])]
        supersets.setdefault(name, row["superset"])
        sets.setdefault(name, []).append(Set(row["weight_kg"] or None, row["reps"], row["rir"]))
    return tuple(Done(name, supersets[name], tuple(done)) for name, done in sets.items())


def muscle_sets(connection: sqlite3.Connection, first: str, last: str) -> dict[str, dict[str, float]]:
    """MacroFactor's Working Sets by date and muscle group. It gives them only per day, so they count for the days
    that have a linked session."""
    found: dict[str, dict[str, float]] = {}
    for row in connection.execute(
            "SELECT date, muscle_group, sets FROM muscle_group_daily WHERE sets IS NOT NULL AND date BETWEEN ? AND ? "
            "AND date IN (SELECT date FROM strength_sessions JOIN workout_links USING (session_key)) "
            "ORDER BY date, muscle_group", (first, last)):
        found.setdefault(row["date"], {})[row["muscle_group"]] = row["sets"]
    return found


def exercise_names(connection: sqlite3.Connection) -> dict[str, str]:
    """For every name in the log, as plain_name() gives it: what the exercise is called today.

    That is the name in the alias file, else the logged one in its latest spelling.
    """
    logged = connection.execute("SELECT exercise FROM strength_sets JOIN strength_sessions USING (session_key) "
                                "GROUP BY exercise ORDER BY MAX(date), exercise")
    names = {plain_name(row["exercise"]): row["exercise"] for row in logged}
    aliases = connection.execute("SELECT old_name, name FROM exercise_aliases").fetchall()
    return names | {plain_name(row["name"]): row["name"] for row in aliases} | {
        row["old_name"]: row["name"] for row in aliases}


def e1rm(exercise: str, one: Set) -> float | None:
    """The estimated one-rep max in kg. None when the set lacks something for it or the estimate would be too rough."""
    return None if _why_no_e1rm(exercise, one) else one.load * (1 + (one.reps + one.rir) / 30)


def logged_names(connection: sqlite3.Connection, exercise: str) -> list[str]:
    """The other names under which the log has this exercise."""
    names = exercise_names(connection)
    logged = connection.execute("SELECT exercise FROM strength_sets JOIN strength_sessions USING (session_key) "
                                "GROUP BY exercise ORDER BY MAX(date), exercise")
    others = {plain_name(row["exercise"]): row["exercise"] for row in logged
              if names[plain_name(row["exercise"])] == exercise}
    others.pop(plain_name(exercise), None)
    return sorted(others.values())


def _why_no_e1rm(exercise: str, one: Set) -> str | None:
    if one.load is None:
        return "done without load"
    if plain_name(exercise).startswith(_LOAD_ON_TOP):
        return "the load is added to body weight"
    if one.reps is None or one.rir is None:
        return _LACKS_SOMETHING
    return f"every set has more than {_MOST_REPS} reps including RIR" if one.reps + one.rir > _MOST_REPS else None


def no_e1rm_note(exercise: str, sets: Iterable[Set]) -> str | None:
    """The line that says why none of the sets has an e1RM. None when one has."""
    reasons = {_why_no_e1rm(exercise, one) for one in sets}
    if None in reasons:
        return None
    return f"No e1RM: {reasons.pop() if len(reasons) == 1 else _LACKS_SOMETHING}."


def best_set(exercise: str, sets: Iterable[Set]) -> Set:
    """The one with the highest e1RM. Without any, the heaviest, then the one with the most reps. Then the higher RIR,
    then the earlier set."""
    def worth(one: Set) -> tuple[float, ...]:
        estimate = e1rm(exercise, one)
        rir = -1 if one.rir is None else one.rir
        if estimate is not None:
            return 1, round(estimate, 6), 0, rir
        return 0, one.load or 0, one.reps or 0, rir

    return max(sets, key=worth)


def set_text(one: Set) -> str:
    """`20 × 10 @2`, or `15 @2` without load."""
    text = GAP if one.reps is None else load(one.reps)
    if one.load is not None:
        text = f"{load(one.load)} × {text}"
    return text if one.rir is None else f"{text} @{load(one.rir)}"


def sets_text(sets: Iterable[Set]) -> str:
    return ", ".join(set_text(one) for one in sets)


def change_since(now: Done, before: Done) -> str:
    """The heaviest load and all reps against the last time, and the number of sets when it differs.

    Empty when neither time has a load or reps.
    """
    parts = [_load_change(_heaviest(now), _heaviest(before)), _reps_change(_all_reps(now), _all_reps(before))]
    more = len(now.sets) - len(before.sets)
    if more:
        parts.append(f"{signed(more, load)} {_plural('set', more)}")
    return ", ".join(part for part in parts if part)


def change_between(exercise: str, first: Set, last: Set) -> str:
    """The second set against the first one, with the e1RM when both have one."""
    parts = [_load_change(last.load, first.load), _reps_change(last.reps, first.reps)]
    old, new = e1rm(exercise, first), e1rm(exercise, last)
    if old is not None and new is not None:
        more = new - old
        if decimal(abs(more)) == "0.0":
            parts.append("same e1RM")
        else:
            parts.append(f"e1RM {signed(more, decimal)} kg ({signed(100 * more / old, whole)}%)")
    return ", ".join(part for part in parts if part)


def _heaviest(done: Done) -> float | None:
    return max((one.load for one in done.sets if one.load is not None), default=None)


def _all_reps(done: Done) -> float | None:
    reps = [one.reps for one in done.sets if one.reps is not None]
    return sum(reps) if reps else None


def _load_change(now: float | None, before: float | None) -> str | None:
    if now is None and before is None:
        return None
    if before is None:
        return f"with {load(now)} kg instead of no load"
    if now is None:
        return f"without load instead of {load(before)} kg"
    more = now - before
    return "same load" if load(abs(more)) == "0" else f"{signed(more, load)} kg"


def _reps_change(now: float | None, before: float | None) -> str | None:
    if now is None or before is None:
        return None
    more = now - before
    return "same reps" if load(abs(more)) == "0" else f"{signed(more, load)} {_plural('rep', more)}"


def _plural(word: str, count: float) -> str:
    return word if abs(count) == 1 else f"{word}s"


def similarity(one: Collection[str], other: Collection[str]) -> float:
    """The exercises that both have, as a share of all their different ones."""
    both, either = set(one) & set(other), set(one) | set(other)
    return len(both) / len(either) if either else 0
