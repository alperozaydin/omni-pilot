"""Made-up Watch Workout files and other builders for the cloud tests."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.parse import quote_plus

from botocore.exceptions import ClientError

from omni_pilot_cloud import TRIGGER_PREFIXES, health_index
from omni_pilot_cloud.workout_file import read_workout


def _statistics(n: float) -> dict:
    return {
        "heartRate": {"unit": "count/min", "average": n + 0.1, "min": n + 0.2, "max": n + 0.3},
        "distanceWalkingRunning": {"unit": "m", "sum": n + 0.4},
        "runningPower": {"unit": "W", "average": n + 0.5, "mostRecent": n + 0.6},
    }


def _zones(n: float) -> list[dict]:
    return [{
        "metric": "heartRate", "unit": "count/min", "source": "apple", "configurationSource": "system",
        "zones": [
            {"index": 0, "max": n + 0.1, "seconds": n + 0.2},
            {"index": 1, "min": n + 0.1, "max": n + 0.3, "seconds": n + 0.4},
            {"index": 2, "min": n + 0.3, "seconds": n + 0.5},
        ],
    }]


def _events(n: float) -> list[dict]:
    return [{"type": f"event-{n}", "t": n + 0.1, "durationSeconds": n + 0.2, "metadata": {"key": f"event-note-{n}"}}]


def watch_document() -> dict:
    """A file with every field the watch app can write. Real files leave out what the workout doesn't have."""
    return {
        "schemaVersion": 1,
        "exportedAt": "2026-01-05T09:30:00+01:00",
        "exporter": {"app": "Test Exporter", "version": "9.8"},
        "conventions": {"t": "left out: convention"},
        "workout": {
            "id": "TEST-1", "activityType": "running", "activityTypeRaw": 37,
            "start": "2026-01-05T07:00:00+01:00", "end": "2026-01-05T07:41:00+01:00", "timeZone": "Europe/Berlin",
            "durationSeconds": 2400.5, "elapsedSeconds": 2460.25, "indoor": False,
            "swimmingLocationType": "pool", "lapLengthMeters": 25.5,
            "source": {
                "name": "Test Watch", "bundleId": "test.bundle", "version": "5.4", "productType": "Test1,1",
                "osVersion": "3.2.1",
            },
            "device": {
                "name": "Device N", "manufacturer": "Device M", "model": "Device O",
                "hardwareVersion": "Device H", "softwareVersion": "Device S",
            },
            "statistics": _statistics(1000),
            "weather": {"temperatureCelsius": 4.25, "humidityPercent": 8300, "condition": "cloudy"},
            "elevation": {"ascendedMeters": 31.5, "descendedMeters": 29.5},
            "averageMETs": 7.75, "averageSpeedMetersPerSecond": 2.625, "maximumSpeedMetersPerSecond": 3.875,
            "effort": {"rated": 6, "estimated": 5.5},
            "metadata": {
                "HKWeatherHumidity": {"unit": "%", "value": 8300}, "HKTimeZone": "Europe/Berlin",
                "custom": ["deep", {"flag": True}],
            },
        },
        "athlete": {
            "ageAtWorkout": 91, "biologicalSex": "notSet", "bodyMassKg": 123.5, "heightCm": 211,
            "restingHeartRate": 99, "vo2Max": 11.5, "cyclingFTPWatts": 77.5,
        },
        "zones": _zones(2000),
        "activities": [
            {
                "activityType": "running", "activityTypeRaw": 37, "locationType": "outdoor", "startT": 0,
                "endT": 600.5, "durationSeconds": 590.5, "statistics": _statistics(3000),
                "metadata": {"WOIntervalStepKeyPath": "0.0.0"}, "events": _events(3100), "zones": _zones(3200),
            },
            {
                "activityType": "walking", "activityTypeRaw": 52, "locationType": "indoor",
                "swimmingLocationType": "openWater", "lapLengthMeters": 33.5, "startT": 601.5, "endT": 1200.5,
                "durationSeconds": 580.5, "statistics": _statistics(4000), "metadata": {}, "events": [], "zones": [],
            },
        ],
        "events": _events(5000),
        "splits": {
            "unit": "km", "splitLengthMeters": 1000, "paceUnit": "s/km",
            "items": [{
                "index": 1, "distanceMeters": 1000.5, "durationSeconds": 361.5, "pace": 361.25, "avgHeartRate": 141.5,
                "maxHeartRate": 152.5, "avgRunningPower": 201.5, "avgCyclingPower": 202.5, "avgCadence": 163.5,
                "elevationGainMeters": 6.5, "elevationLossMeters": 7.5,
            }],
        },
        "series": {
            "heartRate": {"unit": "left out: series", "sources": [], "fields": ["left out: field"], "data": [[0, 1]]},
        },
        "routes": [{"fields": ["left out: route"], "units": {}, "data": [[0, 1.5, 2.5]]}],
        "postWorkout": {
            "heartRate": {
                "unit": "count/min", "sources": ["Test Watch"], "fields": ["t", "value"], "data": [[2470.5, 118.5]],
            },
            "heartRateRecoveryOneMinute": 27.5,
        },
        "dataNotes": ["Made-up note"],
    }


def simple_document(
    workout_id: str = "TEST-1",
    exported_at: str = "2026-01-05T09:30:00+01:00",
    start: str = "2026-01-05T07:00:00+01:00",
    **workout: object,
) -> dict:
    """Only what every file must have, plus the given fields of `workout`."""
    return {"exportedAt": exported_at, "workout": {"id": workout_id, "start": start, **workout}}


def watch_file(document: dict | None = None) -> bytes:
    return json.dumps(watch_document() if document is None else document, ensure_ascii=False).encode()


def upload(store, key: str, body: bytes) -> str:
    """Put a file into the bucket like the phone does. Returns the version ID that S3 names in its event."""
    return store._client.put_object(Bucket=store._bucket, Key=key, Body=body)["VersionId"]


def versions(store, key: str) -> int:
    """How often the object was written."""
    listing = store._client.list_object_versions(Bucket=store._bucket, Prefix=key)
    return len([version for version in listing.get("Versions", []) if version["Key"] == key])


def before_put(store, monkeypatch, action, times: int = 1) -> list[str]:
    """Run `action()` right before each of the next `times` writes, as if something else wrote in between.

    Returns a list that fills with the key of every write that `store` tries.
    """
    real_put = store.put
    tried: list[str] = []

    def put(key, body, **options):
        tried.append(key)
        if len(tried) <= times:
            monkeypatch.setattr(store, "put", real_put)
            action()
            monkeypatch.setattr(store, "put", put)
        real_put(key, body, **options)

    monkeypatch.setattr(store, "put", put)
    return tried


def archive(store, *documents: dict) -> None:
    """Put files into the Raw Archive directly, as the Archiver would."""
    for document in documents:
        store.put(f"archive/workouts/{document['workout']['id']}.json", watch_file(document))


def index_rows(store) -> dict[str, list[dict]]:
    """Every row of every table in the stored Health Index, in a fixed order."""
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.deserialize(store.get("index/health.sqlite").body)
        connection.row_factory = sqlite3.Row
        tables = [row["name"] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        return {
            table: sorted((dict(row) for row in connection.execute(f"SELECT * FROM {table}")), key=str)
            for table in sorted(tables)
        }


def s3_event(*objects: tuple[str, str | None]) -> dict:
    """The event S3 sends for new objects, given as (key, version ID)."""
    return {
        "Records": [
            {
                "eventSource": "aws:s3", "eventName": "ObjectCreated:Put",
                "s3": {
                    "bucket": {"name": "omni-pilot-data"},
                    "object": {"key": quote_plus(key, safe="/"), "versionId": version_id},
                },
            }
            for key, version_id in objects
        ]
    }


def deliver(store) -> None:
    """Run the function for every object that is new since the last call, and for those it writes itself."""
    from omni_pilot_cloud.handler import run

    delivered = store.__dict__.setdefault("delivered_in_test", set())
    while True:
        listing = store._client.list_object_versions(Bucket=store._bucket).get("Versions", [])
        new = [
            (version["Key"], version["VersionId"])
            for version in listing
            if version["Key"].startswith(TRIGGER_PREFIXES) and version["VersionId"] not in delivered
        ]
        if not new:
            return
        for key, version_id in new:
            delivered.add(version_id)
            run(s3_event((key, version_id)), store)


def _build_index(tmp_path: Path, documents: tuple[dict, ...]) -> Path:
    path = tmp_path / "built-index" / "health.sqlite"
    path.parent.mkdir(exist_ok=True)
    with closing(health_index.create(path)) as connection:
        for document in documents:
            health_index.add_workout(connection, read_workout(watch_file(document)), "archive/workouts/x.json", '"e"')
    return path


def index_file_of(tmp_path: Path, *documents: dict) -> bytes:
    """A Health Index with these files in it, as S3 would hold it. Built in a folder of its own below `tmp_path`."""
    return _build_index(tmp_path, documents).read_bytes()


def connect(tmp_path: Path, *documents: dict) -> sqlite3.Connection:
    """The same index, opened with rows as sqlite3.Row."""
    connection = sqlite3.connect(_build_index(tmp_path, documents))
    connection.row_factory = sqlite3.Row
    return connection


def s3_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": "made up"}}, "GetObject")
