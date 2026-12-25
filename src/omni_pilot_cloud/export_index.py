"""Add a MacroFactor export to the Health Index, in one transaction. No S3.

Exports overlap, and a newer one can lack what an older one had. So everything merged remembers the export it
came from, and every export has a rank that is made of its own content and its upload. nutrition_index.py and
strength_index.py decide by it, each for its own tables, and the order in which exports are added makes no difference.
"""
from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

from omni_pilot_cloud import nutrition_index, strength_index
from omni_pilot_cloud.export_file import Export
from omni_pilot_cloud.health_index import insert


def add_export(
    connection: sqlite3.Connection, export: Export, source_key: str, etag: str, uploaded_at: datetime
) -> None:
    """Merge an export that the index doesn't know yet, in one transaction."""
    rank = _rank(export, source_key, uploaded_at)
    with connection:
        insert(connection, "indexed_sources", {"source_key": source_key, "etag": etag, "exported_at": export.made_at})
        insert(connection, "macrofactor_exports", {
            "source_key": source_key, "rank": rank, "made_on": export.made_at[:10] if export.made_at else None,
            "last_day": export.last_day, "partial_day": export.partial_day,
            "food_log_complete": export.food_log_complete, "first_date": export.first_date,
            "latest_date": export.latest_date, "last_session_day": export.last_session_day,
            "workout_log_complete": export.workout_log_complete,
        })
        for finding in export.findings:
            insert(connection, "export_findings", {
                "source_key": source_key, "kind": finding.kind, "sheet": finding.sheet, "name": finding.name})
        nutrition_index.merge(connection, export, source_key, rank)
        strength_index.merge(connection, export, source_key, rank)


def knows(connection: sqlite3.Connection, source_key: str) -> bool:
    """Whether any version of this export is in the index."""
    found = connection.execute("SELECT 1 FROM macrofactor_exports WHERE source_key = ?", (source_key,))
    return found.fetchone() is not None


def _rank(export: Export, source_key: str, uploaded_at: datetime) -> str:
    """A text that sorts like the latest date, the time the file was made, the upload time and the key, in this order.

    A missing time is as many spaces as a time has characters, so it sorts before any time.
    """
    uploaded = f"{uploaded_at.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}"
    return f"{export.latest_date} {export.made_at or '':26} {uploaded} {source_key}"
