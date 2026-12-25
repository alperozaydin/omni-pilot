"""Workout Links: which Strength Sessions of a day the strength Watch Workouts of that day recorded. No S3.

The watch and MacroFactor don't know each other, so the only thing to go by is how long each training took. A link is
made only when it is clear; otherwise the workout keeps the reason why there is none.
"""
from __future__ import annotations

import sqlite3
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from itertools import combinations
from typing import Literal, NamedTuple

STRENGTH_TYPES = ("traditionalStrengthTraining", "functionalStrengthTraining")
LARGEST_GAP_S = 300  # between the watch's active time and MacroFactor's duration

Reason = Literal["too_far", "ambiguous", "no_duration"]
Missing = Literal["not_logged", "not_reached", "no_export", "too_far", "ambiguous", "no_duration"]


@dataclass(frozen=True)
class WorkoutTimes:
    workout_id: str
    active_s: float | None
    start: float  # start and end in seconds since 1970
    end: float | None


@dataclass(frozen=True)
class SessionTime:
    key: str
    duration_s: float | None


class Matched(NamedTuple):
    links: set[tuple[str, str]]  # (workout ID, session key)
    reasons: dict[str, Reason]  # of the workouts without a link, when there is a session without one too


@dataclass(frozen=True)
class _Group:
    workouts: tuple[WorkoutTimes, ...]
    sessions: tuple[SessionTime, ...]

    @property
    def names(self) -> set[tuple[str, str]]:
        """Every record of the group, told apart by its side."""
        return {("workout", one.workout_id) for one in self.workouts} | {("session", one.key) for one in self.sessions}

    @property
    def links(self) -> set[tuple[str, str]]:
        return {(workout.workout_id, session.key) for workout in self.workouts for session in self.sessions}


def match(workouts: list[WorkoutTimes], sessions: list[SessionTime]) -> Matched:
    """Link the records of one day: the workouts in the order of their start, the sessions in the order of the log."""
    links: set[tuple[str, str]] = set()
    ambiguous: set[str] = set()
    alone_workouts, alone_sessions = [], []
    for group in _alike(workouts, sessions):
        if not group.sessions:
            alone_workouts += group.workouts
        elif not group.workouts:
            alone_sessions += group.sessions
        else:
            paired = _pair(group)
            links |= paired
            if not paired:
                ambiguous |= {workout.workout_id for workout in group.workouts}

    totals = _totals(alone_workouts, alone_sessions)
    used = Counter(name for total in totals for name in total.names)
    for total in totals:
        if all(used[name] == 1 for name in total.names):
            links |= total.links
        else:
            ambiguous |= {workout.workout_id for workout in total.workouts}

    linked = {name for link in links for name in link}
    left = [session for session in sessions if session.key not in linked]
    reasons: dict[str, Reason] = {}
    for workout in workouts:
        if left and workout.workout_id not in linked:
            if workout.workout_id in ambiguous:
                reasons[workout.workout_id] = "ambiguous"
            elif workout.active_s is None or all(session.duration_s is None for session in left):
                reasons[workout.workout_id] = "no_duration"
            else:
                reasons[workout.workout_id] = "too_far"
    return Matched(links, reasons)


def _near(one: float | None, other: float | None) -> bool:
    return one is not None and other is not None and abs(one - other) <= LARGEST_GAP_S


def _alike(workouts: list[WorkoutTimes], sessions: list[SessionTime]) -> list[_Group]:
    """All records in groups: two are in the same one when a chain of matches leads from one to the other."""
    groups = [_Group((workout,), ()) for workout in workouts]
    for session in sessions:
        touched = [group for group in groups if any(_near(one.active_s, session.duration_s) for one in group.workouts)]
        joined = {name for group in touched for name in group.names} | {("session", session.key)}
        groups = [group for group in groups if group not in touched]
        groups.append(_Group(tuple(one for one in workouts if ("workout", one.workout_id) in joined),
                             tuple(one for one in sessions if ("session", one.key) in joined)))
    return groups


def _pair(group: _Group) -> set[tuple[str, str]]:
    """One to one, or two to two: in order, or crossed when only that fits. Empty when it isn't clear."""
    if len(group.workouts) == len(group.sessions) == 1:
        return group.links
    if len(group.workouts) == len(group.sessions) == 2:
        for one_way in (group.sessions, group.sessions[::-1]):
            pairs = list(zip(group.workouts, one_way))
            if all(_near(workout.active_s, session.duration_s) for workout, session in pairs):
                return {(workout.workout_id, session.key) for workout, session in pairs}
    return set()


def _totals(workouts: list[WorkoutTimes], sessions: list[SessionTime]) -> list[_Group]:
    """Every workout that fits two sessions together, and every two workouts that fit one session."""
    timed_workouts = [one for one in workouts if one.active_s is not None]
    timed_sessions = [one for one in sessions if one.duration_s is not None]
    found = [_Group((workout,), pair) for workout in timed_workouts for pair in combinations(timed_sessions, 2)
             if _near(workout.active_s, pair[0].duration_s + pair[1].duration_s)]
    for pair in combinations(timed_workouts, 2):
        both = pair[0].active_s + pair[1].active_s
        ends = [one.end for one in pair if one.end is not None]
        from_start_to_end = max(ends) - min(one.start for one in pair) if len(ends) == 2 else None
        found += [_Group(pair, (session,)) for session in timed_sessions
                  if _near(both, session.duration_s) or _near(from_start_to_end, session.duration_s)]
    return found


def link_day(connection: sqlite3.Connection, date: str) -> None:
    """Work out the date's links again from what is merged so far. Part of the caller's transaction."""
    connection.execute(
        "DELETE FROM workout_links WHERE workout_id IN (SELECT workout_id FROM watch_workouts WHERE date = ?) "
        "OR session_key IN (SELECT session_key FROM strength_sessions WHERE date = ?)", (date, date))
    connection.execute(
        "DELETE FROM unlinked_workouts WHERE workout_id IN (SELECT workout_id FROM watch_workouts WHERE date = ?)",
        (date,))
    workouts = [
        WorkoutTimes(workout_id, active_s, _seconds(start), None if end is None else _seconds(end))
        for workout_id, active_s, start, end in connection.execute(
            "SELECT workout_id, duration_s, start_utc, end_utc FROM watch_workouts "
            f"WHERE date = ? AND activity_type IN ({', '.join('?' * len(STRENGTH_TYPES))}) "
            "ORDER BY start_utc, workout_id", (date, *STRENGTH_TYPES))
    ]
    sessions = [
        SessionTime(key, duration_s) for key, duration_s in connection.execute(
            "SELECT session_key, duration_s FROM strength_sessions WHERE date = ? ORDER BY position, session_key",
            (date,))
    ]
    found = match(workouts, sessions)
    connection.executemany("INSERT INTO workout_links (workout_id, session_key) VALUES (?, ?)", sorted(found.links))
    connection.executemany("INSERT INTO unlinked_workouts (workout_id, reason) VALUES (?, ?)",
                           sorted(found.reasons.items()))


def why_missing(connection: sqlite3.Connection, workout_id: str, date: str) -> Missing:
    """Why a strength workout of this date has no sets. Works with plain and with named rows.

    Looked up when asked, because a later export can change it without touching the day.
    MacroFactor's strength data can lag behind the days an export covers. So only an export that also has a later
    session can tell that this workout isn't logged.
    """
    unlinked = connection.execute("SELECT reason FROM unlinked_workouts WHERE workout_id = ?",
                                  (workout_id,)).fetchone()
    if unlinked is not None:
        return unlinked[0]
    exports, later = connection.execute(
        "SELECT COUNT(*), COUNT(*) FILTER (WHERE last_session_day > ?) FROM macrofactor_exports "
        "WHERE ? BETWEEN first_date AND latest_date", (date, date)).fetchone()
    if later:
        return "not_logged"
    return "not_reached" if exports else "no_export"


def _seconds(utc: str) -> float:
    return datetime.fromisoformat(utc).timestamp()
