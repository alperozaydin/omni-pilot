"""Deletion Notices: a workout deleted in Apple Health goes from the archive and the index, and stays away."""
import json
from datetime import date
from unittest.mock import Mock

import pytest

from omni_pilot_cloud.archiver import retry_unreadable
from omni_pilot_cloud.errors import IngestError, WriteConflict
from omni_pilot_cloud.handler import run
from omni_pilot_cloud.indexer import rebuild
from omni_pilot_cloud.repair import Repaired, repair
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
    versions,
    watch_document,
    watch_file,
)

TODAY = date(2026, 1, 10)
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


def test_a_late_upload_is_not_archived(store, capsys):
    report(store, "A")
    name = "workouts/2026-01-05/a.json"
    version = upload(store, name, watch_file(lift("A")))
    capsys.readouterr()
    assert run(s3_event((name, version)), store) == {"processed": 1}
    [line] = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert (line["job"], line["outcome"], line["workout_id"]) == ("archive", "deleted", "A")
    assert store.list_keys("archive/") == [marker("A")]


def test_a_newer_export_is_not_archived(store):
    send(store, lift("A"))
    report(store, "A")
    send(store, {**lift("A"), "exportedAt": "2026-02-01T09:30:00+01:00"})
    assert store.list_keys("archive/") == [marker("A")]
    assert workout_ids(store) == []


def test_an_unreadable_file_that_can_be_read_now_stays_erased(store):
    report(store, "A")
    kept = "archive/unreadable/0123.json"
    store.put(kept, watch_file(lift("A")))
    assert retry_unreadable(store, kept).outcome == "deleted"
    assert repair(store, TODAY).unreadable == []
    assert store.list_keys("archive/") == [marker("A"), kept]


def test_the_daily_check_does_not_restore_it(store):
    """S3 still has every version of its uploads, also after the phone deleted the file."""
    send(store, lift("A"), lift("B"))
    send(store, {**lift("A"), "exportedAt": "2026-01-05T12:30:00+01:00"})
    report(store, "A")
    store.delete("workouts/2026-01-05/A.json")
    copies = versions(store, key("A"))
    for _ in range(2):
        found = repair(store, TODAY)
        assert found == Repaired(count=0, not_archived=[], not_indexed=[], unreadable=[], index_error=None)
        assert versions(store, key("A")) == copies  # not even for a moment
        assert store.list_keys("archive/") == [marker("A"), key("B")]
        assert workout_ids(store) == ["B"]


def test_the_phones_cleanup_erases_nothing(store):
    """My Workouts keeps only its last exports under workouts/. That is no deletion in Apple Health."""
    send(store, lift("A"), lift("B"))
    before = index_rows(store)
    store.delete("workouts/2026-01-05/A.json")
    deliver(store)
    repair(store, TODAY)
    rebuild(store)
    assert store.list_keys("archive/") == [key("A"), key("B")]
    assert index_rows(store) == before


def test_a_missed_notice_is_picked_up(store):
    send(store, lift("A"), lift("B"))
    upload(store, *deletion_notice("A"))
    found = repair(store, TODAY)
    assert (found.count, found.not_archived, found.not_indexed) == (0, [], [])
    assert store.list_keys("archive/") == [marker("A"), key("B")]
    assert workout_ids(store) == ["B"]


def test_a_missed_notice_that_has_expired_is_picked_up(store):
    send(store, lift("A"), lift("B"))
    name, body = deletion_notice("A")
    upload(store, name, body)
    store.delete(name)  # as the lifecycle rule does: the notice is only there as an old version
    assert repair(store, TODAY).not_archived == []
    assert store.list_keys("archive/") == [marker("A"), key("B")]
    assert workout_ids(store) == ["B"]


def test_a_missed_upload_and_its_missed_notice(store):
    upload(store, "workouts/2026-01-05/a.json", watch_file(lift("A")))
    upload(store, *deletion_notice("A"))
    assert repair(store, TODAY).not_archived == []
    assert store.list_keys("archive/") == [marker("A")]
    assert workout_ids(store) == []


def test_a_done_notice_is_not_processed_again(store, capsys):
    send(store, lift("A"))
    for _ in range(2):  # the phone may send it twice
        upload(store, *deletion_notice("A"))
    deliver(store)
    report(store, "UNKNOWN")
    before = written(store)
    capsys.readouterr()
    repair(store, TODAY)
    assert '"delete"' not in capsys.readouterr().out
    assert written(store) == before


@pytest.mark.parametrize("file_deleted", [False, True])
def test_an_interrupted_erasure_is_finished(store, file_deleted):
    """The run stopped after the marker, or after the archived file and before the index."""
    send(store, lift("A"), lift("B"))
    name, body = deletion_notice("A")
    upload(store, name, body)
    store.put(marker("A"), body)
    if file_deleted:
        store.delete(key("A"))
    assert workout_ids(store) == ["A", "B"]
    found = repair(store, TODAY)
    assert (found.count, found.not_archived, found.not_indexed) == (0, [], [])
    assert store.list_keys("archive/") == [marker("A"), key("B")]
    assert workout_ids(store) == ["B"]


def test_a_failed_notice_is_reported_and_stops_no_other(store):
    send(store, lift("A"), lift("B"))
    upload(store, "deleted/A.json", b"broken")
    upload(store, *deletion_notice("B"))
    [failed] = repair(store, TODAY).not_archived
    assert (failed.key, failed.reason) == ("deleted/A.json", "the deletion notice is not JSON")
    assert workout_ids(store) == ["A"]


@pytest.mark.parametrize("file_deleted", [False, True])
def test_a_rebuild_leaves_it_out(store, file_deleted):
    """Also when the erasure stopped before the archived file was deleted."""
    send(store, lift("A"), lift("B"))
    store.put(marker("A"), deletion_notice("A")[1])
    if file_deleted:
        store.delete(key("A"))
    assert run({"command": "rebuild"}, store) == {"workouts": 1, "exports": 0, "failed": {}}
    assert workout_ids(store) == ["B"]


@pytest.mark.parametrize("file_deleted", [False, True])
def test_the_index_event_of_an_erased_workout_is_ignored(store, file_deleted):
    """Its rows go too, if there are any. A failed run would be tried again by AWS."""
    send(store, lift("A"), lift("B"))
    store.put(marker("A"), deletion_notice("A")[1])
    if file_deleted:
        store.delete(key("A"))
    assert run(s3_event((key("A"), None)), store) == {"processed": 0}
    assert workout_ids(store) == ["B"]


def test_an_erasure_can_be_undone(store):
    """As the README says. The notice has to go with all its versions, or the next daily check would erase it again."""
    send(store, lift("A"), lift("B"))
    before = index_rows(store)
    report(store, "A")
    store.delete("deleted/A.json")  # it expired, and S3 still has its old version

    listing = store._client.list_object_versions(Bucket=store._bucket, Prefix="deleted/A.json")
    for item in listing["Versions"] + listing["DeleteMarkers"]:
        store._client.delete_object(Bucket=store._bucket, Key="deleted/A.json", VersionId=item["VersionId"])
    store.delete(marker("A"))
    [gone] = store._client.list_object_versions(Bucket=store._bucket, Prefix=key("A"))["DeleteMarkers"]
    store._client.delete_object(Bucket=store._bucket, Key=key("A"), VersionId=gone["VersionId"])
    run({"command": "rebuild"}, store)
    assert index_rows(store) == before
    assert repair(store, TODAY).count == 0
    assert index_rows(store) == before
