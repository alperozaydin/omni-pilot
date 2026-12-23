"""The Health Index: a SQLite file that answers questions about the archived files. No S3.

It holds nothing that isn't in the Raw Archive, so a changed table needs no migration: raise
SCHEMA_VERSION, and the next run builds the index again. No column says when a row was written,
so two indexes of the same archive have the same rows.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from omni_pilot_cloud.errors import FieldError
from omni_pilot_cloud.workout_file import Workout

SCHEMA_VERSION = 1

_TABLES = """
CREATE TABLE index_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE indexed_sources (source_key TEXT PRIMARY KEY, etag TEXT NOT NULL, exported_at TEXT);
CREATE TABLE watch_workouts (
    workout_id TEXT PRIMARY KEY, archive_key TEXT NOT NULL, exported_at TEXT NOT NULL,
    date TEXT NOT NULL, start_time TEXT NOT NULL, start_utc TEXT NOT NULL, end_time TEXT, end_utc TEXT, time_zone TEXT,
    file_schema_version INTEGER, exporter_app TEXT, exporter_version TEXT,
    activity_type TEXT, activity_type_raw INTEGER, duration_s REAL, elapsed_s REAL, indoor INTEGER,
    swimming_location_type TEXT, lap_length_m REAL, distance_m REAL,
    avg_heart_rate REAL, min_heart_rate REAL, max_heart_rate REAL, effort_rated REAL, effort_estimated REAL,
    weather_temperature_c REAL, weather_humidity_pct REAL, weather_condition TEXT,
    elevation_ascended_m REAL, elevation_descended_m REAL,
    average_mets REAL, average_speed_mps REAL, maximum_speed_mps REAL,
    athlete_age INTEGER, athlete_sex TEXT, athlete_body_mass_kg REAL, athlete_height_cm REAL,
    athlete_resting_heart_rate REAL, athlete_vo2max REAL, athlete_cycling_ftp_w REAL, heart_rate_recovery_1min REAL,
    statistics_json TEXT, splits_json TEXT, events_json TEXT, metadata_json TEXT, source_json TEXT, device_json TEXT,
    post_workout_heart_rate_json TEXT, data_notes_json TEXT
);
CREATE INDEX watch_workouts_by_start ON watch_workouts (start_utc);
CREATE TABLE watch_workout_zones (
    workout_id TEXT NOT NULL, metric TEXT NOT NULL, zone INTEGER NOT NULL, min_value REAL, max_value REAL, seconds REAL,
    unit TEXT, source TEXT, configuration_source TEXT, PRIMARY KEY (workout_id, metric, zone)
);
CREATE TABLE watch_workout_steps (
    workout_id TEXT NOT NULL, step INTEGER NOT NULL, activity_type TEXT, activity_type_raw INTEGER, location_type TEXT,
    swimming_location_type TEXT, lap_length_m REAL, start_s REAL, end_s REAL, duration_s REAL,
    statistics_json TEXT, zones_json TEXT, events_json TEXT, metadata_json TEXT, PRIMARY KEY (workout_id, step)
);
"""


def create(path: Path) -> sqlite3.Connection:
    """Create an empty index, in place of any file that is there."""
    path.unlink(missing_ok=True)
    connection = sqlite3.connect(path)
    connection.executescript(_TABLES)
    with connection:
        _insert(connection, "index_meta", {"key": "schema_version", "value": str(SCHEMA_VERSION)})
    return connection


def open_current(path: Path) -> sqlite3.Connection | None:
    """Open an index. None when the file is broken or was made for other tables."""
    connection = sqlite3.connect(path)
    try:
        version = connection.execute("SELECT value FROM index_meta WHERE key = 'schema_version'").fetchone()
        if version == (str(SCHEMA_VERSION),) and connection.execute("PRAGMA quick_check").fetchone() == ("ok",):
            return connection
    except sqlite3.DatabaseError:
        pass
    connection.close()
    return None


def holds(connection: sqlite3.Connection, archive_key: str, etag: str) -> bool:
    """Whether exactly this version of the archived file is in the index."""
    found = connection.execute("SELECT 1 FROM indexed_sources WHERE source_key = ? AND etag = ?", (archive_key, etag))
    return found.fetchone() is not None


def add_workout(connection: sqlite3.Connection, workout: Workout, archive_key: str, etag: str) -> None:
    """Replace all rows of this workout, or change nothing and raise FieldError."""
    workout_id = {"workout_id": workout.workout_id}
    source = {"source_key": archive_key, "etag": etag, "exported_at": workout.exported_at}
    try:
        with connection:  # one transaction
            _delete(connection, archive_key)
            _insert(connection, "watch_workouts", {**workout.row, "archive_key": archive_key})
            for zone in workout.zones:
                _insert(connection, "watch_workout_zones", {**workout_id, **zone})
            for step in workout.steps:
                _insert(connection, "watch_workout_steps", {**workout_id, **step})
            _insert(connection, "indexed_sources", source)
    except sqlite3.IntegrityError as error:  # its text names the columns, not their values
        raise FieldError(f"the file doesn't fit the index: {error}") from None
    except OverflowError:
        raise FieldError("the file has a whole number that is too big for the index") from None
    except UnicodeEncodeError:
        raise FieldError("the file has a text that is not valid Unicode") from None


def remove_file(connection: sqlite3.Connection, archive_key: str) -> bool:
    """Remove all rows of an archived file. Returns whether there were any."""
    with connection:
        return _delete(connection, archive_key)


def _delete(connection: sqlite3.Connection, archive_key: str) -> bool:
    for table in ("watch_workout_zones", "watch_workout_steps"):
        connection.execute(
            f"DELETE FROM {table} WHERE workout_id IN (SELECT workout_id FROM watch_workouts WHERE archive_key = ?)",
            (archive_key,),
        )
    connection.execute("DELETE FROM watch_workouts WHERE archive_key = ?", (archive_key,))
    return connection.execute("DELETE FROM indexed_sources WHERE source_key = ?", (archive_key,)).rowcount > 0


def _insert(connection: sqlite3.Connection, table: str, row: dict[str, object]) -> None:
    """The column names are the ones in this package, never names from a file."""
    places = ", ".join(f":{column}" for column in row)
    connection.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({places})", row)
