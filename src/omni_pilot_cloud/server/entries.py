"""Workout Entries: one training as the answers show it, a Watch Workout with the Strength Sessions linked to it.

Two Watch Workouts that recorded one session are one entry, and it counts once.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from omni_pilot_cloud.server.answer import GAP
from omni_pilot_cloud.server.formats import effort
from omni_pilot_cloud.server.strength import SAME_WORKOUT, Done, Session, linked_sessions, similarity
from omni_pilot_cloud.server.workouts import STRENGTH, Summary, before, by_id, kind_of

Missing = Literal["not_logged", "not_reached", "no_export", "too_far", "ambiguous", "no_duration"]


@dataclass(frozen=True)
class Entry:
    workouts: tuple[Summary, ...]  # one, or two for one session; by start
    sessions: tuple[Session, ...]  # the linked ones; empty for every other type
    missing: Missing | None  # why a strength workout has no sessions

    @property
    def first(self) -> Summary:
        """The workout that places the entry among the others."""
        return self.workouts[0]

    @property
    def exercises(self) -> frozenset[str]:
        return frozenset(done.exercise for session in self.sessions for done in session.exercises)

    @property
    def sets(self) -> int:
        return sum(len(done.sets) for session in self.sessions for done in session.exercises)

    @property
    def reps(self) -> float | None:
        """Of all Working Sets together."""
        reps = [one.reps for session in self.sessions for done in session.exercises for one in done.sets
                if one.reps is not None]
        return sum(reps) if reps else None

    # The figures of two workouts together are a gap when one of them has none.

    @property
    def duration_s(self) -> float | None:
        return _sum(one.duration_s for one in self.workouts)

    @property
    def avg_heart_rate(self) -> float | None:
        """Weighted by active time."""
        if len(self.workouts) == 1:
            return self.first.avg_heart_rate
        beats = _sum(None if one.avg_heart_rate is None or one.duration_s is None
                     else one.avg_heart_rate * one.duration_s for one in self.workouts)
        return beats / self.duration_s if beats is not None and self.duration_s else None

    @property
    def zone3_s(self) -> float | None:
        return _sum(one.zone3_s for one in self.workouts)

    @property
    def zones_cover_little(self) -> bool:
        return any(one.zones_cover_little for one in self.workouts)

    @property
    def effort_text(self) -> str | None:
        """`7`, or `6 / 7` for two workouts."""
        efforts = [effort(one.effort, one.effort_is_estimate) for one in self.workouts]
        return " / ".join(text or GAP for text in efforts) if any(efforts) else None


def _sum(values: Iterable[float | None]) -> float | None:
    figures = list(values)
    return None if None in figures else sum(figures)


def entries(connection: sqlite3.Connection, summaries: Iterable[Summary]) -> list[Entry]:
    """The entries of these workouts, in their order. The second workout of an entry joins the first one shown."""
    sessions = linked_sessions(connection)
    recorded_by: dict[str, list[str]] = {}
    for workout_id, linked in sessions.items():
        for session in linked:
            recorded_by.setdefault(session.key, []).append(workout_id)

    found: list[Entry] = []
    shown: set[str] = set()
    for summary in summaries:
        if summary.workout_id in shown:
            continue
        linked = sessions.get(summary.workout_id, [])
        together = {workout_id for session in linked for workout_id in recorded_by[session.key]}
        others = [by_id(connection, workout_id) for workout_id in together - {summary.workout_id}]
        workouts = sorted([summary, *filter(None, others)], key=lambda one: (one.start_utc, one.workout_id))
        shown |= {one.workout_id for one in workouts}
        missing = _why_missing(connection, summary) if kind_of(summary) == STRENGTH and not linked else None
        found.append(Entry(tuple(workouts), tuple(linked), missing))
    return found


def _why_missing(connection: sqlite3.Connection, summary: Summary) -> Missing:
    """Looked up when asked, because a later export can change it without touching the day.

    MacroFactor's strength data can lag behind the days an export covers. So only an export that also has a later
    session can tell that this workout isn't logged.
    """
    unlinked = connection.execute("SELECT reason FROM unlinked_workouts WHERE workout_id = ?",
                                  (summary.workout_id,)).fetchone()
    if unlinked is not None:
        return unlinked["reason"]
    exports, later = connection.execute(
        "SELECT COUNT(*), COUNT(*) FILTER (WHERE last_session_day > ?) FROM macrofactor_exports "
        "WHERE ? BETWEEN first_date AND latest_date", (summary.date, summary.date)).fetchone()
    if later:
        return "not_logged"
    return "not_reached" if exports else "no_export"


def last_times(connection: sqlite3.Connection, entry: Entry) -> dict[str, tuple[str, Done]]:
    """By exercise of the entry: the day and the sets of the last linked session before it, whatever its name."""
    found: dict[str, tuple[str, Done]] = {}
    for earlier in _before(connection, entry):
        for session in reversed(earlier.sessions):
            for done in session.exercises:
                if done.exercise in entry.exercises:
                    found.setdefault(done.exercise, (session.date, done))
    return found


def same_workouts_before(connection: sqlite3.Connection, entry: Entry, limit: int = 5) -> list[Entry]:
    """The last ones before it, newest first: with sets, those that share at least half of all exercises, else those of
    the same type."""
    earlier = _before(connection, entry)
    if entry.sessions:
        earlier = [other for other in earlier if similarity(entry.exercises, other.exercises) >= SAME_WORKOUT]
    return earlier[:limit]


def _before(connection: sqlite3.Connection, entry: Entry) -> list[Entry]:
    """All entries of the same type that started earlier, newest first."""
    return entries(connection, before(connection, entry.first, limit=-1))
