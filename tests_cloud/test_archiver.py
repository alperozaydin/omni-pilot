"""Upload Inbox to Raw Archive: what is in the bucket afterwards."""
import hashlib
import json

import pytest

from omni_pilot_cloud.archiver import Archived, archive_upload
from omni_pilot_cloud.errors import IngestError, WriteConflict
from tests_cloud.helpers import before_put, simple_document, upload, versions, watch_file

KEY = "workouts/2026-01-05/a.json"
ARCHIVED = "archive/workouts/TEST-1.json"
OLDER = watch_file(simple_document(exported_at="2026-01-05T09:30:00+01:00"))
NEWER = watch_file(simple_document(exported_at="2026-01-05T11:30:00+01:00"))
NEWEST = watch_file(simple_document(exported_at="2026-01-05T12:30:00+01:00"))


def deliver_upload(store, body: bytes, key: str = KEY) -> Archived:
    return archive_upload(store, key, upload(store, key, body))


def test_the_unmodified_file_is_archived(store):
    body = b'{ "workout" : {"id":"TEST-1"},\n\n "exportedAt": "2026-01-05T09:30:00+01:00" }\n'
    result = deliver_upload(store, body)
    archived = store.get(ARCHIVED)
    assert archived.body == body
    assert archived.metadata == {"exported-at": "2026-01-05T08:30:00+00:00"}
    assert result == Archived("archived", hashlib.sha256(body).hexdigest()[:8], "TEST-1")


@pytest.mark.parametrize(("first", "second", "outcomes"), [
    (OLDER, NEWER, ["archived", "archived"]),
    (NEWER, OLDER, ["archived", "not_newer"]),
])
def test_the_newest_export_wins_in_both_orders(store, first, second, outcomes):
    found = [deliver_upload(store, first).outcome, deliver_upload(store, second, "manual/2026-01-05/a.json").outcome]
    assert found == outcomes
    assert store.get(ARCHIVED).body == NEWER


def test_offsets_are_compared_as_points_in_time(store):
    later = watch_file(simple_document(exported_at="2026-01-05T09:30:00+01:00"))
    earlier = watch_file(simple_document(exported_at="2026-01-05T10:00:00+02:00"))
    deliver_upload(store, later)
    assert deliver_upload(store, earlier).outcome == "not_newer"
    assert store.get(ARCHIVED).body == later


def test_a_repeated_event_changes_nothing(store):
    version = upload(store, KEY, OLDER)
    archive_upload(store, KEY, version)
    assert archive_upload(store, KEY, version).outcome == "not_newer"
    assert versions(store, ARCHIVED) == 1


def test_an_overwritten_upload_is_read_by_version(store):
    first = upload(store, KEY, watch_file(simple_document("TEST-1")))
    second = upload(store, KEY, watch_file(simple_document("TEST-2")))
    archive_upload(store, KEY, first)
    archive_upload(store, KEY, second)
    assert store.list_keys("archive/workouts/") == ["archive/workouts/TEST-1.json", "archive/workouts/TEST-2.json"]


@pytest.mark.parametrize("already_archived", [None, OLDER])
@pytest.mark.parametrize(("arriving", "in_between", "outcome", "winner"), [
    (NEWER, NEWEST, "not_newer", NEWEST),
    (NEWEST, NEWER, "archived", NEWEST),
])
def test_two_copies_at_once(store, monkeypatch, already_archived, arriving, in_between, outcome, winner):
    if already_archived:
        deliver_upload(store, already_archived)
    version = upload(store, KEY, arriving)
    before_put(store, monkeypatch, lambda: deliver_upload(store, in_between, "manual/2026-01-05/a.json"))
    assert archive_upload(store, KEY, version).outcome == outcome
    assert store.get(ARCHIVED).body == winner


def test_gives_up_after_four_attempts(store, monkeypatch):
    deliver_upload(store, OLDER)
    version = upload(store, KEY, NEWEST)
    minutes = iter(range(10, 60))

    def another_older_copy():
        body = watch_file(simple_document(exported_at=f"2026-01-05T10:{next(minutes)}:00+01:00"))
        store.put(ARCHIVED, body, metadata={"exported-at": json.loads(body)["exportedAt"]})

    tried = before_put(store, monkeypatch, another_older_copy, times=99)
    with pytest.raises(WriteConflict):
        archive_upload(store, KEY, version)
    assert tried == [ARCHIVED] * 4


@pytest.mark.parametrize("metadata", [{}, {"exported-at": "soon"}])
def test_missing_metadata_falls_back_to_the_file(store, metadata):
    store.put(ARCHIVED, NEWER, metadata=metadata)
    assert deliver_upload(store, OLDER).outcome == "not_newer"
    assert deliver_upload(store, NEWEST).outcome == "archived"
    assert store.get(ARCHIVED).body == NEWEST


def test_an_unreadable_archived_file_is_replaced(store):
    store.put(ARCHIVED, b"broken by hand")
    assert deliver_upload(store, OLDER).outcome == "archived"
    assert store.get(ARCHIVED).body == OLDER


@pytest.mark.parametrize("body", [
    b"not json",
    b'{"exportedAt": "2026-01-05T09:30:00+01:00", "workout": {}}',
    b'{"workout": {"id": "TEST-1"}}',
])
def test_unreadable_files_are_kept_once(store, body):
    key = "manual/2026-01-05/Läufe + mehr.json"
    digest = hashlib.sha256(body).hexdigest()
    version = upload(store, key, body)
    assert archive_upload(store, key, version) == Archived("unreadable", digest[:8], None)
    assert archive_upload(store, key, version) == Archived("unreadable", digest[:8], None)

    kept = f"archive/unreadable/{digest}.json"
    assert store.list_keys("archive/") == [kept]
    assert versions(store, kept) == 1
    assert store.get(kept).body == body
    assert store.get(kept).metadata == {"source-key": "manual/2026-01-05/L%C3%A4ufe%20%2B%20mehr.json"}


def test_a_deleted_upload_fails(store):
    with pytest.raises(IngestError):
        archive_upload(store, KEY, "00000000-0000-0000-0000-000000000000")
    assert store.list_keys("archive/") == []
