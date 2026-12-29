"""Deletion Notices: a workout deleted in Apple Health goes from the archive and the index, and stays away."""
import json
from unittest.mock import Mock

import pytest

from omni_pilot_cloud.errors import IngestError, WriteConflict
from omni_pilot_cloud.handler import run
from omni_pilot_cloud.indexer import rebuild
from tests_cloud.helpers import (
    deletion_notice,
    deliver,
    export_file,
    index_rows,
    lift,
    s3_error,
    s3_event,
    strength_set,
    upload,
    watch_document,
    watch_file,
)

INDEX = "index/health.sqlite"
SESSION = export_file(sessions=[strength_set("2026-01-05")])


def key(workout_id: str) -> str:
    return f"archive/workouts/{workout_id}.json"


def marker(workout_id: str) -> str:
    return f"archive/deleted/{workout_id}.json"


def full_workout(workout_id: str) -> dict:
    """With zones, steps and everything else a file can have."""
    document = watch_document()
    document["workout"]["id"] = workout_id
    return document


def send(store, *documents: dict) -> None:
    """Upload workouts like the phone does, and run the function for them and for what it archives."""
    for document in documents:
        upload(store, f"workouts/2026-01-05/{document['workout']['id']}.json", watch_file(document))
    deliver(store)


def report(store, workout_id: str) -> None:
    """Upload a Deletion Notice like the phone does, and run the function for it."""
    upload(store, *deletion_notice(workout_id))
    deliver(store)


def workout_ids(store) -> list[str]:
    return [row["workout_id"] for row in index_rows(store)["watch_workouts"]]


def written(store) -> list[tuple]:
    """Every version and every delete marker in the bucket."""
    listing = store._client.list_object_versions(Bucket=store._bucket)
    return [(item["Key"], item["VersionId"])
            for kind in ("Versions", "DeleteMarkers") for item in listing.get(kind, [])]


def test_a_notice_erases_the_workout(store):
    send(store, full_workout("A"), full_workout("B"))
    report(store, "A")
    assert store.get(key("A")) is None
    assert store.get(marker("A")).body == deletion_notice("A")[1]
    assert store.get(key("B")) is not None
    rows = index_rows(store)
    assert [row["workout_id"] for row in rows["watch_workouts"]] == ["B"]
    for table in ("watch_workout_zones", "watch_workout_steps"):
        assert {row["workout_id"] for row in rows[table]} == {"B"}
    assert key("A") not in {row["source_key"] for row in rows["indexed_sources"]}
    rebuild(store)
    assert index_rows(store) == rows


def test_an_erased_strength_workout_gives_its_session_to_the_other_one(store):
    upload(store, "macrofactor/macrofactor.xlsx", SESSION)
    send(store, lift("A"), lift("B", "2026-01-05T18:00:00+01:00", seconds=3100))
    assert [row["workout_id"] for row in index_rows(store)["unlinked_workouts"]] == ["A", "B"]
    report(store, "A")
    rows = index_rows(store)
    assert rows["workout_links"] == [{"workout_id": "B", "session_key": "2026-01-05 3000 1"}]
    assert rows["unlinked_workouts"] == []
    rebuild(store)
    assert index_rows(store) == rows


def test_the_same_notice_twice_changes_nothing(store):
    """S3 can send an event twice, and the phone a notice. The archived file gets no second delete marker either, or
    taking one away wouldn't bring it back."""
    send(store, lift("A"), lift("B"))
    report(store, "A")
    name, first = deletion_notice("A")
    again = upload(store, name, first.replace(b"2026-01-06", b"2026-01-07"))
    before = written(store)
    assert run(s3_event((name, again)), store) == {"processed": 1}
    assert written(store) == before
    assert store.get(marker("A")).body == first


def test_an_unknown_workout_gets_a_marker(store):
    send(store, lift("B"))
    before = index_rows(store)
    report(store, "A")
    assert store.get(marker("A")).body == deletion_notice("A")[1]
    assert index_rows(store) == before


@pytest.mark.parametrize("stored", [None, b"broken"])
def test_without_a_usable_index_a_new_one_is_built(store, stored):
    for name in ("A", "B"):
        store.put(key(name), watch_file(lift(name)))
    if stored is not None:
        store.put(INDEX, stored)
    name, body = deletion_notice("A")
    run(s3_event((name, upload(store, name, body))), store)
    assert workout_ids(store) == ["B"]


@pytest.mark.parametrize(("name", "body"), [
    ("deleted/A.json", b"no json"),
    ("deleted/A.json", b"[]"),
    pytest.param("deleted/A.json", b"[" * 100_000, id="nested too deeply"),
    ("deleted/A.json", b"{}"),
    ("deleted/A.json", b'{"workoutId": 5}'),
    ("deleted/A.json", b'{"workoutId": "B"}'),
    ("deleted/a.json", b'{"workoutId": "A"}'),
    ("deleted/A", b'{"workoutId": "A"}'),
    ("deleted/2026-01-05/A.json", b'{"workoutId": "A"}'),
    ("deleted/a b.json", b'{"workoutId": "a b"}'),
    ("deleted/../workouts/A.json", b'{"workoutId": "../workouts/A"}'),
])
def test_an_invalid_notice_deletes_nothing(store, name, body):
    send(store, lift("A"), lift("B"))
    version = upload(store, name, body)
    before = written(store)
    with pytest.raises(IngestError, match="^1 of 1 files failed, see the log$"):
        run(s3_event((name, version)), store)
    assert written(store) == before
    assert workout_ids(store) == ["A", "B"]


@pytest.mark.parametrize("error", [
    s3_error("SlowDown"),
    WriteConflict("the file in S3 changed at the same time"),  # by another write, which may have failed
], ids=["refused", "conflict"])
def test_nothing_is_deleted_without_a_marker(store, monkeypatch, error):
    send(store, lift("A"))
    name, body = deletion_notice("A")
    event = s3_event((name, upload(store, name, body)))
    with monkeypatch.context() as patch:
        patch.setattr(store, "put", Mock(side_effect=error))
        with pytest.raises(IngestError):
            run(event, store)
    assert store.get(key("A")) is not None
    assert workout_ids(store) == ["A"]
    assert run(event, store) == {"processed": 1}
    assert store.get(key("A")) is None


def test_folders_and_the_connection_check_are_no_notices(store):
    for name in ("deleted/", "deleted/.check"):
        assert run(s3_event((name, upload(store, name, b""))), store) == {"processed": 0}
    assert store.list_keys("archive/") == []


def test_the_log_names_only_a_valid_workout_id(store, capsys):
    objects = [deletion_notice("A"), ("deleted/2026-01-05_0700_running_7.77km.json", b'{"workoutId": "SECRET-VALUE"}')]
    events = [(name, upload(store, name, body)) for name, body in objects]
    with pytest.raises(IngestError) as raised:
        run(s3_event(*events), store)
    output = capsys.readouterr().out
    erased, failed = [json.loads(line) for line in output.splitlines()]
    assert (erased["job"], erased["outcome"], erased["workout_id"]) == ("delete", "deleted", "A")
    assert (failed["job"], failed["outcome"]) == ("delete", "failed")
    for private in ("running", "7.77", "SECRET-VALUE"):
        assert private not in output + str(raised.value)
