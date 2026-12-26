"""The Health Index: a SQLite file that answers questions about the archived files. No S3.

Here are all of its tables and how a Watch Workout gets into them; export_index.py adds the MacroFactor exports,
aliases.py and config_files.py the user's own files, and food_catalog.py what the app's food files say.

It holds nothing that isn't in the Raw Archive, in one of the user's files or in a food file, so a changed table needs
no migration: raise SCHEMA_VERSION, and the next run builds the index again. No column says when a row was written, so
two indexes of the same files have the same rows.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import NamedTuple

from omni_pilot_cloud import CONFIG_KEYS, FOOD_FILES
from omni_pilot_cloud.errors import FieldError
from omni_pilot_cloud.workout_file import Workout
from omni_pilot_cloud.workout_links import link_day

SCHEMA_VERSION = 5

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
CREATE TABLE macrofactor_exports (
    source_key TEXT PRIMARY KEY, rank TEXT NOT NULL, made_on TEXT, last_day TEXT, partial_day TEXT,
    food_log_complete INTEGER NOT NULL, first_date TEXT NOT NULL, latest_date TEXT NOT NULL, last_session_day TEXT,
    workout_log_complete INTEGER NOT NULL
);
CREATE TABLE export_findings (
    source_key TEXT, kind TEXT, sheet TEXT, name TEXT, PRIMARY KEY (source_key, kind, sheet, name)
);
-- Merged from all exports: one row per date and field, never an empty value, with the export it came from.
CREATE TABLE nutrition_values (
    date TEXT, field TEXT, value REAL NOT NULL, source_key TEXT NOT NULL, PRIMARY KEY (date, field)
);
CREATE TABLE food_log_days (date TEXT PRIMARY KEY, source_key TEXT NOT NULL);
CREATE TABLE food_log_entries (
    date TEXT, position INTEGER, time TEXT, food_name TEXT NOT NULL, serving_size TEXT, serving_qty REAL,
    serving_weight_g REAL, total_weight_g REAL, weight_is_placeholder INTEGER NOT NULL, calories_kcal REAL,
    protein_g REAL, fat_g REAL, carbs_g REAL, fiber_g REAL, PRIMARY KEY (date, position)
);
-- Worked out from the merged tables above, for every date a new file has.
CREATE TABLE daily_nutrition_logs (
    date TEXT PRIMARY KEY, expenditure_kcal REAL, trend_weight_kg REAL, weight_kg REAL, calories_kcal REAL,
    protein_g REAL, fat_g REAL, carbs_g REAL, target_calories_kcal REAL, target_protein_g REAL, target_fat_g REAL,
    target_carbs_g REAL, steps REAL, macros_source TEXT, partly_logged INTEGER NOT NULL,
    steps_unfinished INTEGER NOT NULL
);
-- One row per Strength Session, whatever it was called in each export. `source_key` is where its sets, program and
-- name come from, `position_source_key` where its place among the sessions of the day does.
CREATE TABLE strength_sessions (
    session_key TEXT PRIMARY KEY, date TEXT NOT NULL, duration_s REAL, position INTEGER NOT NULL, program TEXT,
    name TEXT, source_key TEXT NOT NULL, position_source_key TEXT NOT NULL
);
CREATE INDEX strength_sessions_by_date ON strength_sessions (date);
CREATE TABLE strength_sets (
    session_key TEXT, position INTEGER, exercise TEXT NOT NULL, superset TEXT, set_type TEXT, weight_kg REAL, reps REAL,
    rir REAL, base_weight_kg REAL, duration TEXT, distance_short_m REAL, distance_long_km REAL,
    PRIMARY KEY (session_key, position)
);
CREATE TABLE muscle_group_days (date TEXT PRIMARY KEY, total_sets REAL NOT NULL, source_key TEXT NOT NULL);
CREATE TABLE muscle_group_daily (
    date TEXT, muscle_group TEXT, sets REAL, volume_kg REAL, PRIMARY KEY (date, muscle_group)
);
CREATE TABLE active_program (source_key TEXT PRIMARY KEY, program_json TEXT NOT NULL);  -- at most one row
-- Worked out by workout_links.py for every date a new file has. A workout or a session can have two rows.
CREATE TABLE workout_links (workout_id TEXT, session_key TEXT, PRIMARY KEY (workout_id, session_key));
-- Strength workouts without a link, on days that have a session without one too.
CREATE TABLE unlinked_workouts (workout_id TEXT PRIMARY KEY, reason TEXT NOT NULL);
-- The old name is as plain_name() gives it, the current one as the user wrote it. Applied when reading.
CREATE TABLE exercise_aliases (old_name TEXT PRIMARY KEY, name TEXT NOT NULL);
-- Always one row per file of CONFIG_KEYS. `state` is ok, missing or invalid; only an invalid one has a reason, and only
-- an ok one its checked content.
CREATE TABLE config_files (source_key TEXT PRIMARY KEY, state TEXT NOT NULL, reason TEXT, content_json TEXT);
-- The Food Catalog. `food_files` always has one row per file of FOOD_FILES, with the states of config_files.
CREATE TABLE food_files (source_key TEXT PRIMARY KEY, state TEXT NOT NULL, reason TEXT);
-- One row per logged food. `state` is recipe, usda, skipped, not_in_usda, lookup_failed or untranslated. A food that a
-- recipe lists has its name, also when an ingredient is missing; only usda has the columns after it.
CREATE TABLE food_catalog (
    food_name TEXT PRIMARY KEY, state TEXT NOT NULL, recipe_name TEXT, usda_fdc_id INTEGER, usda_name TEXT,
    confidence TEXT, macro_distance REAL, per_100g_json TEXT, macros_json TEXT
);
-- Of every recipe. The last three are empty when the food database doesn't have the ingredient.
CREATE TABLE recipe_ingredients (
    recipe_name TEXT, position INTEGER, fdc_id INTEGER NOT NULL, share REAL NOT NULL, usda_name TEXT,
    per_100g_json TEXT, macros_json TEXT, PRIMARY KEY (recipe_name, position)
);
"""


_WAITING = """
SELECT DISTINCT date, food_name, ifnull(state, 'lookup_failed'), recipe_name
FROM food_log_entries JOIN food_log_days USING (date) JOIN macrofactor_exports USING (source_key)
LEFT JOIN food_catalog USING (food_name)
WHERE food_log_complete AND ifnull(state, 'lookup_failed') IN ('lookup_failed', 'untranslated')
AND date BETWEEN ifnull(?, date) AND ifnull(?, date) ORDER BY date, food_name
"""


class WaitingFood(NamedTuple):
    """A day with a logged food that has no nutrients yet, because it isn't looked up or translated."""

    date: str
    name: str
    state: str  # lookup_failed, also without a catalog, or untranslated
    recipe_name: str | None


def create(path: Path) -> sqlite3.Connection:
    """Create an empty index, in place of any file that is there."""
    path.unlink(missing_ok=True)
    connection = sqlite3.connect(path)
    connection.executescript(_TABLES)
    with connection:
        insert(connection, "index_meta", {"key": "schema_version", "value": str(SCHEMA_VERSION)})
        for key in CONFIG_KEYS:
            insert(connection, "config_files", {"source_key": key, "state": "missing"})
        for key in FOOD_FILES:
            insert(connection, "food_files", {"source_key": key, "state": "missing"})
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
    """Replace all rows of this workout and link its day, or change nothing and raise FieldError."""
    workout_id = {"workout_id": workout.workout_id}
    source = {"source_key": archive_key, "etag": etag, "exported_at": workout.exported_at}
    try:
        with connection:  # one transaction
            old_date = _date_of(connection, archive_key)
            _delete(connection, archive_key)
            insert(connection, "watch_workouts", {**workout.row, "archive_key": archive_key})
            for zone in workout.zones:
                insert(connection, "watch_workout_zones", {**workout_id, **zone})
            for step in workout.steps:
                insert(connection, "watch_workout_steps", {**workout_id, **step})
            insert(connection, "indexed_sources", source)
            for date in {workout.row["date"], old_date or workout.row["date"]}:
                link_day(connection, date)
    except sqlite3.IntegrityError as error:  # its text names the columns, not their values
        raise FieldError(f"the file doesn't fit the index: {error}") from None
    except OverflowError:
        raise FieldError("the file has a whole number that is too big for the index") from None
    except UnicodeEncodeError:
        raise FieldError("the file has a text that is not valid Unicode") from None


def remove_file(connection: sqlite3.Connection, archive_key: str) -> bool:
    """Remove all rows of an archived file. Returns whether there were any."""
    with connection:
        date = _date_of(connection, archive_key)
        removed = _delete(connection, archive_key)
        if date is not None:
            link_day(connection, date)  # its session may belong to another workout now
        return removed


def _date_of(connection: sqlite3.Connection, archive_key: str) -> str | None:
    """The local day of the workout that the index has from this file."""
    found = connection.execute("SELECT date FROM watch_workouts WHERE archive_key = ?", (archive_key,)).fetchone()
    return found[0] if found else None


def _delete(connection: sqlite3.Connection, archive_key: str) -> bool:
    for table in ("watch_workout_zones", "watch_workout_steps", "workout_links", "unlinked_workouts"):
        connection.execute(
            f"DELETE FROM {table} WHERE workout_id IN (SELECT workout_id FROM watch_workouts WHERE archive_key = ?)",
            (archive_key,),
        )
    connection.execute("DELETE FROM watch_workouts WHERE archive_key = ?", (archive_key,))
    return connection.execute("DELETE FROM indexed_sources WHERE source_key = ?", (archive_key,)).rowcount > 0


def waiting_foods(connection: sqlite3.Connection, first: str | None = None, last: str | None = None
                  ) -> list[WaitingFood]:
    """Every such food on every day from `first` to `last` (None: no limit).

    Without the days whose export lacks a needed column: no food is looked up for them, and no answer counts them.
    """
    return [WaitingFood(*row) for row in connection.execute(_WAITING, (first, last))]


def plain_name(name: str) -> str:
    """An exercise's name as it is compared: without regard to upper and lower case or extra spaces."""
    return " ".join(name.split()).casefold()


def insert(connection: sqlite3.Connection, table: str, row: dict[str, object]) -> None:
    """The column names are the ones in this package, never names from a file."""
    places = ", ".join(f":{column}" for column in row)
    connection.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({places})", row)
