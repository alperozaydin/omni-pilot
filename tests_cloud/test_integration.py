"""The whole chain: files land in the bucket, and the function runs for every event S3 would send."""
from omni_pilot_cloud.handler import run
from tests_cloud.helpers import deliver, index_rows, simple_document, upload, versions, watch_document, watch_file

INDEX = "index/health.sqlite"
OLD = simple_document("TWICE", "2026-01-05T09:30:00+01:00", activityType="old export")
NEW = simple_document("TWICE", "2026-01-05T09:00:00Z", activityType="new export")  # 30 minutes later
UPLOADS = [
    ("workouts/2026-01-05/a.json", watch_document()),
    ("workouts/2026-01-05/b.json", OLD),
    ("manual/2026-01-06/b.json", NEW),
    ("manual/c.json", simple_document("OTHER")),
]


def arrive(store, *uploads) -> None:
    """Let files arrive one after the other."""
    for key, document in uploads:
        upload(store, key, watch_file(document))
        deliver(store)


def test_uploads_are_archived_and_indexed(store):
    arrive(store, *UPLOADS)
    names = ["OTHER", "TEST-1", "TWICE"]
    assert store.list_keys("archive/") == [f"archive/workouts/{name}.json" for name in names]
    assert store.get("archive/workouts/TWICE.json").body == watch_file(NEW)
    rows = index_rows(store)["watch_workouts"]
    assert sorted(row["workout_id"] for row in rows) == names
    assert [row["activity_type"] for row in rows if row["workout_id"] == "TWICE"] == ["new export"]


def test_the_order_of_arrival_and_a_rebuild_make_no_difference(store):
    arrive(store, *UPLOADS)
    forwards = index_rows(store)
    for prefix in ("workouts/", "manual/", "archive/", "index/"):
        for key in store.list_keys(prefix):
            store._client.delete_object(Bucket="omni-pilot-data", Key=key)
    arrive(store, *reversed(UPLOADS))
    assert index_rows(store) == forwards
    assert run({"command": "rebuild"}, store) == {"indexed": 3, "failed": {}}
    assert index_rows(store) == forwards


def test_files_that_arrive_together(store):
    for key, document in UPLOADS:
        upload(store, key, watch_file(document))
    deliver(store)
    assert store.get("archive/workouts/TWICE.json").body == watch_file(NEW)
    assert len(index_rows(store)["watch_workouts"]) == 3


def test_an_older_export_that_arrives_late_changes_nothing(store):
    arrive(store, ("manual/new.json", NEW))
    arrive(store, ("manual/old.json", OLD))
    assert versions(store, "archive/workouts/TWICE.json") == versions(store, INDEX) == 1


def test_an_unreadable_file_is_kept_and_the_others_are_indexed(store):
    upload(store, "manual/broken.json", b"broken")
    deliver(store)
    arrive(store, *UPLOADS)
    [unreadable] = store.list_keys("archive/unreadable/")
    assert store.get(unreadable).body == b"broken"
    assert len(index_rows(store)["watch_workouts"]) == 3
