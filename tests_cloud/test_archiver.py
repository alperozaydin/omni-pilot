"""Upload Inbox to Raw Archive: what is in the bucket afterwards."""
import hashlib
import json

import pytest

from omni_pilot import macrofactor
from omni_pilot_cloud.archiver import Archived, archive_upload, retry_unreadable
from omni_pilot_cloud.errors import IngestError, WriteConflict
from tests_cloud.helpers import (
    before_put,
    export_file,
    food,
    quick_day,
    simple_document,
    strength_set,
    upload,
    versions,
    watch_file,
)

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


EXPORT_KEY = "macrofactor/macrofactor.xlsx"  # the phone always uses the same name
EXPORT = export_file([quick_day("2026-01-03", 2000)], [food("2026-01-02"), food("2026-01-03")])
NEXT_EXPORT = export_file([quick_day("2026-01-04", 1900)], [food("2026-01-04")])


def app_key(body: bytes) -> str:
    return macrofactor.export_key(body, macrofactor.read_export(body))


def test_an_export_is_kept_under_the_apps_name(store):
    result = deliver_upload(store, EXPORT, EXPORT_KEY)
    digest = hashlib.sha256(EXPORT).hexdigest()[:8]
    assert result == Archived("archived", digest, None, f"exports/2026-01-02_2026-01-03_{digest}.xlsx")
    assert result.export_key == app_key(EXPORT)
    assert store.get(result.export_key).body == EXPORT
    assert store.list_keys("archive/") == []


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_two_quick_shares_are_both_kept(store, order):
    """The second one overwrites the first before the function has run."""
    uploaded = [upload(store, EXPORT_KEY, body) for body in (EXPORT, NEXT_EXPORT)]
    for index in order:
        assert archive_upload(store, EXPORT_KEY, uploaded[index]).outcome == "archived"
    assert store.list_keys("exports/") == sorted([app_key(EXPORT), app_key(NEXT_EXPORT)])


@pytest.mark.parametrize("stored_by_the_app", [True, False])
def test_the_same_export_again_writes_nothing(store, stored_by_the_app):
    if stored_by_the_app:
        store.put(app_key(EXPORT), EXPORT)
    else:
        deliver_upload(store, EXPORT, EXPORT_KEY)
    digest = hashlib.sha256(EXPORT).hexdigest()[:8]
    assert deliver_upload(store, EXPORT, EXPORT_KEY) == Archived("already_archived", digest, None, app_key(EXPORT))
    assert versions(store, app_key(EXPORT)) == 1


def test_a_strength_only_export_is_kept(store):
    body = export_file(sessions=[strength_set("2026-01-03")])
    assert deliver_upload(store, body, EXPORT_KEY).export_key == app_key(body)
    assert store.get(app_key(body)).body == body


@pytest.mark.parametrize("body", [
    b"broken", export_file(foods=[food(None)]), export_file([quick_day("2026-01-03", "x")]),
], ids=["no workbook", "no date", "a text as calories"])
def test_an_unreadable_export_goes_unchanged_to_unreadable(store, body):
    digest = hashlib.sha256(body).hexdigest()
    for _ in range(2):
        assert deliver_upload(store, body, EXPORT_KEY) == Archived("unreadable", digest[:8], None)
    kept = f"archive/unreadable/{digest}.xlsx"
    assert store.list_keys("archive/") + store.list_keys("exports/") == [kept]
    assert versions(store, kept) == 1
    assert store.get(kept).body == body
    assert store.get(kept).metadata == {"source-key": EXPORT_KEY}


@pytest.mark.parametrize(("body", "suffix", "archived_as", "again"), [
    (OLDER, "json", ARCHIVED, "not_newer"), (EXPORT, "xlsx", app_key(EXPORT), "already_archived"),
], ids=["workout", "export"])
def test_an_unreadable_file_that_can_be_read_now_is_archived(store, body, suffix, archived_as, again):
    """As after a fix of the code that reads it."""
    key = f"archive/unreadable/{hashlib.sha256(body).hexdigest()}.{suffix}"
    store.put(key, body)
    assert retry_unreadable(store, key).outcome == "archived"
    assert store.get(archived_as).body == body
    assert store.get(key).body == body
    assert retry_unreadable(store, key).outcome == again
    assert versions(store, archived_as) == versions(store, key) == 1


@pytest.mark.parametrize("suffix", ["json", "xlsx"])
def test_a_file_that_is_still_unreadable_writes_nothing(store, suffix):
    key = f"archive/unreadable/{hashlib.sha256(b'broken').hexdigest()}.{suffix}"
    store.put(key, b"broken")
    assert retry_unreadable(store, key).outcome == "unreadable"
    assert store.list_keys("") == [key]
    assert versions(store, key) == 1


def test_an_unreadable_file_that_is_gone_fails(store):
    with pytest.raises(IngestError):
        retry_unreadable(store, "archive/unreadable/nope.json")
