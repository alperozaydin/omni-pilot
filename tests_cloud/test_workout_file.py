"""Reading a Watch Workout file: what the Health Index gets out of it."""
import json
from datetime import UTC, datetime

import pytest

from omni_pilot_cloud.errors import FieldError, UnreadableFile
from omni_pilot_cloud.workout_file import read_identity, read_workout
from tests_cloud.helpers import simple_document, watch_document, watch_file


def leaves(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from leaves(item)
    elif isinstance(value, list):
        for item in value:
            yield from leaves(item)
    else:
        yield value


def indexed_values(workout):
    for row in (workout.row, *workout.zones, *workout.steps):
        for column, value in row.items():
            if column.endswith("_json") and value is not None:
                yield from leaves(json.loads(value))
            else:
                yield value


def changed(path: str, value: object) -> dict:
    """The complete document with one value replaced, e.g. at `zones.0.zones.1.seconds`."""
    document = watch_document()
    *parents, last = [int(part) if part.isdigit() else part for part in path.split(".")]
    target = document
    for part in parents:
        target = target[part]
    target[last] = value
    return document


def test_every_value_except_series_routes_and_conventions_is_kept():
    document = watch_document()
    found = list(indexed_values(read_workout(watch_file(document))))
    for left_out in ("series", "routes", "conventions"):
        assert not [v for v in leaves(document.pop(left_out)) if isinstance(v, str) and v in found]
    document.pop("exportedAt")  # stored as UTC, checked below
    document["workout"]["weather"].pop("humidityPercent")  # corrected, checked below
    document["workout"]["metadata"].pop("HKWeatherHumidity")
    assert [v for v in leaves(document) if v not in found] == []


def test_values_are_in_their_columns():
    row = read_workout(watch_file()).row
    assert {column: value for column, value in row.items() if not column.endswith("_json")} == {
        "workout_id": "TEST-1", "exported_at": "2026-01-05T08:30:00Z",
        "date": "2026-01-05", "start_time": "2026-01-05T07:00:00+01:00", "start_utc": "2026-01-05T06:00:00Z",
        "end_time": "2026-01-05T07:41:00+01:00", "end_utc": "2026-01-05T06:41:00Z", "time_zone": "Europe/Berlin",
        "file_schema_version": 1, "exporter_app": "Test Exporter", "exporter_version": "9.8",
        "activity_type": "running", "activity_type_raw": 37, "duration_s": 2400.5, "elapsed_s": 2460.25,
        "indoor": False, "swimming_location_type": "pool", "lap_length_m": 25.5, "distance_m": 1000.4,
        "avg_heart_rate": 1000.1, "min_heart_rate": 1000.2, "max_heart_rate": 1000.3,
        "effort_rated": 6, "effort_estimated": 5.5,
        "weather_temperature_c": 4.25, "weather_humidity_pct": 83, "weather_condition": "cloudy",
        "elevation_ascended_m": 31.5, "elevation_descended_m": 29.5,
        "average_mets": 7.75, "average_speed_mps": 2.625, "maximum_speed_mps": 3.875,
        "athlete_age": 91, "athlete_sex": "notSet", "athlete_body_mass_kg": 123.5, "athlete_height_cm": 211,
        "athlete_resting_heart_rate": 99, "athlete_vo2max": 11.5, "athlete_cycling_ftp_w": 77.5,
        "heart_rate_recovery_1min": 27.5,
    }


def test_nested_parts_are_kept_as_json():
    document = watch_document()
    row = read_workout(watch_file(document)).row
    for column, part in {
        "statistics_json": document["workout"]["statistics"],
        "splits_json": document["splits"],
        "events_json": document["events"],
        "source_json": document["workout"]["source"],
        "device_json": document["workout"]["device"],
        "post_workout_heart_rate_json": document["postWorkout"]["heartRate"],
        "data_notes_json": ["Made-up note"],
    }.items():
        assert json.loads(row[column]) == part, column
    assert row["data_notes_json"] == '["Made-up note"]'


def test_zones_are_numbered_from_one():
    workout = read_workout(watch_file())
    assert workout.zones[0] == {
        "metric": "heartRate", "zone": 1, "min_value": None, "max_value": 2000.1, "seconds": 2000.2,
        "unit": "count/min", "source": "apple", "configuration_source": "system",
    }
    assert [zone["zone"] for zone in workout.zones] == [1, 2, 3]
    assert workout.zones[2]["max_value"] is None
    step_zones = json.loads(workout.steps[0]["zones_json"])[0]["zones"]
    assert step_zones[0] == {"zone": 1, "max": 3200.1, "seconds": 3200.2}


def test_steps_keep_their_order_and_own_figures():
    first, second = read_workout(watch_file()).steps
    assert (first["step"], first["activity_type"], first["location_type"]) == (1, "running", "outdoor")
    assert (first["start_s"], first["end_s"], first["duration_s"]) == (0, 600.5, 590.5)
    assert json.loads(first["statistics_json"])["heartRate"]["average"] == 3000.1
    assert json.loads(first["metadata_json"]) == {"WOIntervalStepKeyPath": "0.0.0"}
    assert (second["step"], second["activity_type_raw"], second["lap_length_m"]) == (2, 52, 33.5)
    assert (second["swimming_location_type"], second["events_json"], second["zones_json"]) == ("openWater", "[]", "[]")


@pytest.mark.parametrize(("in_file", "indexed"), [(8300, 83), (100, 100), (55, 55), (101, 1.01)])
def test_humidity_above_100_is_corrected_in_both_places(in_file, indexed):
    document = changed("workout.weather.humidityPercent", in_file)
    document["workout"]["metadata"]["HKWeatherHumidity"]["value"] = in_file
    row = read_workout(watch_file(document)).row
    assert row["weather_humidity_pct"] == indexed
    assert json.loads(row["metadata_json"])["HKWeatherHumidity"] == {"unit": "%", "value": indexed}


def test_a_late_workout_in_another_time_zone_keeps_its_local_day():
    row = read_workout(watch_file(simple_document(start="2026-01-05T23:30:00-05:00"))).row
    assert (row["date"], row["start_utc"]) == ("2026-01-05", "2026-01-06T04:30:00Z")


def test_distance_is_the_first_type_with_a_total():
    statistics = {
        "distanceCycling": {"unit": "m", "sum": 12000.5},
        "distanceSwimming": {"unit": "m", "sum": 300.5},
        "distanceWalkingRunning": {"unit": "m", "sum": 0},
    }
    assert read_workout(watch_file(simple_document(statistics=statistics))).row["distance_m"] == 12000.5


REQUIRED = {"workout_id", "exported_at", "date", "start_time", "start_utc"}


def test_a_file_with_only_the_required_fields_has_no_zeros():
    workout = read_workout(watch_file(simple_document()))
    assert {column for column, value in workout.row.items() if value is not None} == REQUIRED
    assert (workout.zones, workout.steps) == ([], [])


def test_null_is_the_same_as_missing():
    document = simple_document(weather=None, statistics=None, durationSeconds=None, metadata=None, end=None)
    document |= {"athlete": None, "zones": None, "activities": None, "splits": None, "postWorkout": None}
    assert read_workout(watch_file(document)) == read_workout(watch_file(simple_document()))


@pytest.mark.parametrize("token", ['"NaN"', '"Infinity"', '"-Infinity"', "NaN", "1e999"])
def test_unusable_numbers_are_missing(token):
    document = simple_document(durationSeconds="@@")
    document["splits"] = {"items": [{"pace": "@@"}]}
    row = read_workout(watch_file(document).replace(b'"@@"', token.encode())).row
    assert row["duration_s"] is None
    assert row["splits_json"] == '{"items":[{"pace":null}]}'


@pytest.mark.parametrize(("path", "value", "named"), [
    ("workout.durationSeconds", "SECRET", "workout.durationSeconds"),
    ("workout.durationSeconds", True, "workout.durationSeconds"),
    ("workout.indoor", "SECRET", "workout.indoor"),
    ("workout.activityType", 123454321, "workout.activityType"),
    ("workout.start", "SECRET", "workout.start"),
    ("workout.start", "2026-01-05T07:00:00", "workout.start"),
    ("workout.start", None, "workout.start"),
    ("workout.end", "SECRET", "workout.end"),
    ("workout.statistics.heartRate", "SECRET", "workout.statistics.heartRate"),
    ("athlete", ["SECRET"], "athlete"),
    ("zones", {"a": "SECRET"}, "zones"),
    ("zones.0", "SECRET", "zones[0]"),
    ("zones.0.metric", None, "zones[0].metric"),
    ("zones.0.zones.1.seconds", "SECRET", "zones[0].zones[1].seconds"),
    ("zones.0.zones.1.index", None, "zones[0].zones[1].index"),
    ("activities.0.startT", "SECRET", "activities[0].startT"),
    ("activities.0.zones.0.zones.1.index", "SECRET", "activities[0].zones[0].zones[1].index"),
    ("splits", "SECRET", "splits"),
])
def test_an_unreadable_field_is_named_without_its_value(path, value, named):
    with pytest.raises(FieldError) as error:
        read_workout(watch_file(changed(path, value)))
    assert str(error.value).split(" ")[0] == named
    assert "SECRET" not in str(error.value) and "123454321" not in str(error.value)


def test_identity_is_read_in_utc():
    identity = read_identity(watch_file())
    assert identity.workout_id == "TEST-1"
    assert identity.exported_at == datetime(2026, 1, 5, 8, 30, tzinfo=UTC)
    assert identity.exported_at.tzinfo is UTC


def _identity_file(**changes) -> bytes:
    document = {"id": "TEST-1", "exportedAt": "2026-01-05T09:30:00+01:00", **changes}
    return json.dumps({"exportedAt": document["exportedAt"], "workout": {"id": document["id"]}}).encode()


@pytest.mark.parametrize("body", [
    b"", b"\xff\xfe", b"SECRET", b"[]", b"{}", b'"SECRET"', b"[" * 200_000,
    b'{"exportedAt": "2026-01-05T09:30:00+01:00", "workout": ["SECRET"]}',
    b'{"exportedAt": "2026-01-05T09:30:00+01:00", "workout": {}}',
    b'{"workout": {"id": "TEST-1"}}',
    *(_identity_file(id=value) for value in ("", 7, None, "SECRET/b", "SECRET b", "SECRETä", "S" * 201)),
    *(_identity_file(exportedAt=value) for value in ("SECRET", 5, None, "2026-01-05T09:30:00", "2026-01-05")),
])
def test_a_file_without_a_usable_identity_is_unreadable(body):
    with pytest.raises(UnreadableFile) as error:
        read_identity(body)
    assert "SECRET" not in str(error.value)
    with pytest.raises(UnreadableFile):
        read_workout(body)


@pytest.mark.parametrize("extra", ["SECRET", {"deep": 1}, 7])
def test_a_zone_number_comes_only_from_the_index(extra):
    document = watch_document()
    for parent in (document, document["activities"][0]):
        for zone in parent["zones"][0]["zones"]:
            zone["zone"] = extra
    workout = read_workout(watch_file(document))
    assert [zone["zone"] for zone in workout.zones] == [1, 2, 3]
    assert [zone["zone"] for zone in json.loads(workout.steps[0]["zones_json"])[0]["zones"]] == [1, 2, 3]
