"""Merge MacroFactor exports into the Health Index, one at a time. No S3.

Exports overlap, and a newer one can lack values an older one had. So every merged value remembers the
export it came from, and every export has a rank that is made of its own content and its upload: a value
is replaced only by one of a higher rank, and the order in which exports are added makes no difference.

What was merged and what was worked out from it are in tables of their own, so a later export can change either.
"""
from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from math import fsum

from omni_pilot_cloud.export_file import Export
from omni_pilot_cloud.health_index import insert

# The Food Log is ahead of "Quick Export" when its calories are over this many times as high.
_FOOD_LOG_LEAD = 1.05

_MACROS = ("calories_kcal", "protein_g", "fat_g", "carbs_g")
_FIELDS = (
    "expenditure_kcal", "trend_weight_kg", "weight_kg", *_MACROS,
    "target_calories_kcal", "target_protein_g", "target_fat_g", "target_carbs_g", "steps",
)

_KEEP_THE_HIGHER_RANK = """
INSERT INTO nutrition_values (date, field, value, source_key) VALUES (?, ?, ?, ?)
ON CONFLICT (date, field) DO UPDATE SET value = excluded.value, source_key = excluded.source_key
WHERE (SELECT rank FROM macrofactor_exports WHERE source_key = excluded.source_key)
    > (SELECT rank FROM macrofactor_exports WHERE source_key = nutrition_values.source_key)
"""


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
            "food_log_complete": export.food_log_complete,
        })
        for finding in export.findings:
            insert(connection, "export_findings", {
                "source_key": source_key, "kind": finding.kind, "sheet": finding.sheet, "name": finding.name})
        connection.executemany(_KEEP_THE_HIGHER_RANK, [
            (day["date"], field, day[field], source_key)
            for day in export.days for field in _FIELDS if day[field] is not None
        ])
        for date in export.foods:
            _keep_the_better_food_log(connection, export, date, source_key, rank)
        for date in sorted({day["date"] for day in export.days} | set(export.foods)):
            _work_out(connection, date)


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


def _keep_the_better_food_log(
    connection: sqlite3.Connection, export: Export, date: str, source_key: str, rank: str
) -> None:
    """Replace all entries of the day, unless they come from an export that is newer or has a column this one lacks."""
    held = connection.execute(
        "SELECT food_log_complete, rank FROM food_log_days JOIN macrofactor_exports USING (source_key) WHERE date = ?",
        (date,),
    ).fetchone()
    if held is not None and tuple(held) > (export.food_log_complete, rank):
        return
    connection.execute("DELETE FROM food_log_entries WHERE date = ?", (date,))
    connection.execute("INSERT OR REPLACE INTO food_log_days (date, source_key) VALUES (?, ?)", (date, source_key))
    for position, row in enumerate(export.foods[date], start=1):
        insert(connection, "food_log_entries", {**row, "position": position})


def _work_out(connection: sqlite3.Connection, date: str) -> None:
    """Write the day's row in daily_nutrition_logs from what is merged so far."""
    merged = {field: (value, source_key) for field, value, source_key in connection.execute(
        "SELECT field, value, source_key FROM nutrition_values WHERE date = ?", (date,))}
    row = {field: merged.get(field, (None,))[0] for field in _FIELDS}
    calories, calories_from = merged.get("calories_kcal", (None, None))
    food_log = connection.execute("SELECT source_key FROM food_log_days WHERE date = ?", (date,)).fetchone()
    food_log_from = food_log[0] if food_log else None

    source, behind = ("quick_export", calories_from) if calories is not None else (None, None)
    if food_log_from is not None:
        eaten = _totals(connection, date)
        if calories is None:
            source = "food_log_gap"
        elif ((eaten["calories_kcal"] or 0) > _FOOD_LOG_LEAD * calories
              and _export(connection, food_log_from)["rank"] >= _export(connection, calories_from)["rank"]):
            source = "food_log_lag"
        if source != "quick_export":
            row |= eaten
            behind = food_log_from
    row |= {
        "date": date,
        "macros_source": source,
        "partly_logged": behind is not None and _is_partly_logged(_export(connection, behind), date),
        "steps_unfinished": "steps" in merged and _made_during(_export(connection, merged["steps"][1]), date),
    }
    connection.execute("DELETE FROM daily_nutrition_logs WHERE date = ?", (date,))
    insert(connection, "daily_nutrition_logs", row)


def _totals(connection: sqlite3.Connection, date: str) -> dict[str, float | None]:
    """The day's calories and macros from its entries. None for one that no entry has."""
    found = connection.execute(f"SELECT {', '.join(_MACROS)} FROM food_log_entries WHERE date = ?", (date,))
    entries = found.fetchall()
    figures = {field: [entry[index] for entry in entries if entry[index] is not None]
               for index, field in enumerate(_MACROS)}
    return {field: fsum(values) if values else None for field, values in figures.items()}


def _export(connection: sqlite3.Connection, source_key: str) -> dict[str, str | None]:
    columns = ("rank", "made_on", "last_day", "partial_day")
    query = f"SELECT {', '.join(columns)} FROM macrofactor_exports WHERE source_key = ?"
    found = connection.execute(query, (source_key,))
    return dict(zip(columns, found.fetchone()))


def _is_partly_logged(export: dict[str, str | None], date: str) -> bool:
    """Whether the day was still being logged, or only planned: it came after the day the export was made."""
    return export["partial_day"] == date or (export["made_on"] is not None and date > export["made_on"])


def _made_during(export: dict[str, str | None], date: str) -> bool:
    """Whether the export was made on this day. One that doesn't say when it was made: whether it is its last day."""
    return (export["made_on"] or export["last_day"]) == date
