"""Strength Sessions with their Working Sets, and every calculation on sets.

The Watch Workout is the source of truth: a session counts only when a Workout Link joins it to one, so
`linked_sessions` is the only way to sessions that count. Sessions are never compared by their names.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import date

from omni_pilot_cloud.health_index import plain_name
from omni_pilot_cloud.server.answer import GAP
from omni_pilot_cloud.server.formats import decimal, load, one_line, signed, whole
from omni_pilot_cloud.server.periods import day_ranges

SAME_WORKOUT = 0.5  # share of all their exercises that two workouts have in common

_WARM_UP = "Warm-Up Set"
_LOAD_ON_TOP = "weighted"  # names that begin so have load on top of body weight
_MOST_REPS = 12  # with RIR, for an e1RM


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
    """The sessions that count, by workout ID, in the order of the day."""
    found: dict[str, list[Session]] = {}
    by_key = {session.key: session for session in _sessions(
        connection, "session_key IN (SELECT session_key FROM workout_links)")}
    links = connection.execute("SELECT workout_id, session_key FROM workout_links JOIN strength_sessions "
                               "USING (session_key) ORDER BY date, position, session_key")
    for link in links:
        found.setdefault(link["workout_id"], []).append(by_key[link["session_key"]])
    return found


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


def _sessions(connection: sqlite3.Connection, condition: str, values: tuple[str, ...] = ()) -> list[Session]:
    names = _current_names(connection)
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


def _current_names(connection: sqlite3.Connection) -> dict[str, str]:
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
    if one.load is None or one.reps is None or one.rir is None or plain_name(exercise).startswith(_LOAD_ON_TOP):
        return None
    reps = one.reps + one.rir
    return one.load * (1 + reps / 30) if reps <= _MOST_REPS else None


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
