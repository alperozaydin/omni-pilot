"""Merge the strength data of an export into the Health Index. No S3.

MacroFactor's exports can leave out sets, and its muscle groups lag behind its own log. So the version that has the
most wins, and only then the one from the export of a higher rank (export_index.py).
"""
from __future__ import annotations

import json
import sqlite3
from math import fsum

from omni_pilot.macrofactor import Program
from omni_pilot_cloud.export_file import Export, Session
from omni_pilot_cloud.health_index import insert
from omni_pilot_cloud.workout_links import link_day

_SET_COLUMNS = ("exercise", "superset", "set_type", "weight_kg", "reps", "rir", "base_weight_kg", "duration",
                "distance_short_m", "distance_long_km")


def merge(connection: sqlite3.Connection, export: Export, source_key: str, rank: str) -> None:
    """Part of the transaction of export_index.add_export, after the export's own row is written."""
    for session in export.sessions:
        _merge_session(connection, session, export.workout_log_complete, source_key, rank)
    for date in sorted({session.date for session in export.sessions}):
        link_day(connection, date)
    for date in export.muscle_groups:
        _merge_muscle_groups(connection, export, date, source_key, rank)
    if export.program is not None:
        _merge_program(connection, export.program, source_key, rank)


def _merge_session(connection: sqlite3.Connection, session: Session, complete: bool, source_key: str,
                   rank: str) -> None:
    """Sets, program and name are replaced together, the place among the day's sessions on its own."""
    held = connection.execute(
        "SELECT source.workout_log_complete, "
        "    (SELECT COUNT(*) FROM strength_sets AS sets WHERE sets.session_key = sessions.session_key), "
        "    source.rank, position_source.rank "
        "FROM strength_sessions AS sessions JOIN macrofactor_exports AS source USING (source_key) "
        "JOIN macrofactor_exports AS position_source ON position_source.source_key = sessions.position_source_key "
        "WHERE session_key = ?", (session.key,)).fetchone()
    if held is None:
        insert(connection, "strength_sessions", {
            "session_key": session.key, "date": session.date, "duration_s": session.duration_s,
            "position": session.position, "program": session.program, "name": session.name, "source_key": source_key,
            "position_source_key": source_key,
        })
        _write_sets(connection, session)
        return
    *version, position_rank = held
    if (complete, len(session.sets), rank) > tuple(version):
        connection.execute("UPDATE strength_sessions SET program = ?, name = ?, source_key = ? WHERE session_key = ?",
                           (session.program, session.name, source_key, session.key))
        connection.execute("DELETE FROM strength_sets WHERE session_key = ?", (session.key,))
        _write_sets(connection, session)
    if rank > position_rank:
        connection.execute("UPDATE strength_sessions SET position = ?, position_source_key = ? WHERE session_key = ?",
                           (session.position, source_key, session.key))


def _write_sets(connection: sqlite3.Connection, session: Session) -> None:
    for position, row in enumerate(session.sets, start=1):
        insert(connection, "strength_sets", {
            "session_key": session.key, "position": position, **{column: row[column] for column in _SET_COLUMNS}})


def _merge_muscle_groups(connection: sqlite3.Connection, export: Export, date: str, source_key: str,
                         rank: str) -> None:
    """Replace the whole day when this export counts more sets for it, or as many and is newer."""
    groups = export.muscle_groups[date]
    total = round(fsum(group["sets"] or 0 for group in groups), 6)
    held = connection.execute(
        "SELECT total_sets, rank FROM muscle_group_days JOIN macrofactor_exports USING (source_key) WHERE date = ?",
        (date,)).fetchone()
    if held is not None and tuple(held) > (total, rank):
        return
    connection.execute("DELETE FROM muscle_group_days WHERE date = ?", (date,))
    connection.execute("DELETE FROM muscle_group_daily WHERE date = ?", (date,))
    insert(connection, "muscle_group_days", {"date": date, "total_sets": total, "source_key": source_key})
    for group in groups:
        insert(connection, "muscle_group_daily", dict(group))


def _merge_program(connection: sqlite3.Connection, program: Program, source_key: str, rank: str) -> None:
    held = connection.execute("SELECT rank FROM active_program JOIN macrofactor_exports USING (source_key)").fetchone()
    if held is None or rank > held[0]:
        connection.execute("DELETE FROM active_program")
        insert(connection, "active_program", {
            "source_key": source_key, "program_json": json.dumps(program, ensure_ascii=False)})
