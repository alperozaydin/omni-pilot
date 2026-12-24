"""The whole chain: files land in the bucket, and the function runs for every event S3 would send."""
import itertools

from omni_pilot_cloud import TOKEN_PATH
from omni_pilot_cloud.handler import run
from omni_pilot_cloud.server.app import start
from omni_pilot_cloud.server.login import Tokens, fingerprint
from tests_cloud.helpers import (
    call,
    deliver,
    export_file,
    food,
    index_rows,
    quick_day,
    sample_run,
    simple_document,
    strength_set,
    upload,
    versions,
    watch_document,
    watch_file,
)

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
    assert run({"command": "rebuild"}, store) == {"workouts": 3, "exports": 0, "failed": {}}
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


def share(store, *exports: bytes) -> None:
    """Share exports from the phone, one after the other. The phone always uses the same name."""
    for body in exports:
        upload(store, "macrofactor/macrofactor.xlsx", body)
        deliver(store)


def calories(store) -> dict[str, float]:
    return {row["date"]: row["calories_kcal"] for row in index_rows(store)["daily_nutrition_logs"]}


OLDER_EXPORT = export_file([quick_day("2026-01-02", 1800), quick_day("2026-01-03", 2000)],
                           [food("2026-01-02", kcal=1800), food("2026-01-03", kcal=2000)], made="2026-01-03T23:00:00")
NEWER_EXPORT = export_file([quick_day("2026-01-03"), quick_day("2026-01-04", 1900)], [food("2026-01-04", kcal=1900)],
                           made="2026-01-04T23:00:00")
STRENGTH_ONLY = export_file(sessions=[strength_set("2026-01-05")])


def test_two_quick_shares_both_count(store):
    for body in (OLDER_EXPORT, NEWER_EXPORT):
        upload(store, "macrofactor/macrofactor.xlsx", body)
    deliver(store)
    assert calories(store) == {"2026-01-02": 1800, "2026-01-03": 2000, "2026-01-04": 1900}


def test_a_newer_export_with_empty_cells_keeps_the_older_values(store):
    share(store, OLDER_EXPORT)
    assert calories(store) == {"2026-01-02": 1800, "2026-01-03": 2000}
    share(store, NEWER_EXPORT)
    assert calories(store) == {"2026-01-02": 1800, "2026-01-03": 2000, "2026-01-04": 1900}


def test_a_strength_only_export_leaves_nutrition_alone(store):
    share(store, OLDER_EXPORT)
    before = index_rows(store)
    share(store, STRENGTH_ONLY)
    after = index_rows(store)
    assert len(store.list_keys("exports/")) == len(after["indexed_sources"]) == 2
    assert {name for name in before if before[name] != after[name]} == {
        "indexed_sources", "macrofactor_exports", "strength_sessions", "strength_sets"}


def test_exports_in_any_order_equal_a_rebuild(store):
    found = []
    for order in itertools.permutations((OLDER_EXPORT, NEWER_EXPORT, STRENGTH_ONLY)):
        for prefix in ("exports/", "index/"):
            for key in store.list_keys(prefix):
                store._client.delete_object(Bucket="omni-pilot-data", Key=key)
        share(store, *order)
        rows = index_rows(store)
        assert run({"command": "rebuild"}, store) == {"workouts": 0, "exports": 3, "failed": {}}
        assert index_rows(store) == rows
        found.append(rows["daily_nutrition_logs"] + rows["food_log_entries"])
    assert all(rows == found[0] for rows in found)


def test_from_an_upload_to_the_answer(store, ssm, tmp_path, keep_running):
    ssm.put_parameter(Name=f"{TOKEN_PATH}/claude", Value=fingerprint("GOOD"), Type="SecureString")
    server = keep_running(start(store, Tokens(ssm), "mcp.example.com", folder=tmp_path / "server"))

    def answer() -> str:
        status, body = call(server, "get_workout", {}, token="GOOD", version="2026-07-28")
        assert (status, body["result"]["isError"]) == (200, False)
        return body["result"]["content"][0]["text"]

    arrive(store, ("workouts/2026-01-05/a.json", sample_run()))
    assert "Average heart rate: 150 bpm" in answer()
    newer = sample_run(exportedAt="2026-01-05T10:30:00+01:00")
    newer["workout"]["statistics"]["heartRate"]["average"] = 144
    arrive(store, ("workouts/2026-01-05/b.json", newer))
    assert "Average heart rate: 144 bpm" in answer()


def test_from_a_shared_export_to_the_answer(store, ssm, tmp_path, keep_running):
    ssm.put_parameter(Name=f"{TOKEN_PATH}/claude", Value=fingerprint("GOOD"), Type="SecureString")
    server = keep_running(start(store, Tokens(ssm), "mcp.example.com", folder=tmp_path / "server"))

    def answer(tool: str, **arguments) -> str:
        status, body = call(server, tool, arguments, token="GOOD", version="2026-07-28")
        assert (status, body["result"]["isError"]) == (200, False)
        return body["result"]["content"][0]["text"]

    def nutrition() -> dict[str, str]:
        """Calories by day."""
        lines = answer("get_nutrition", start_date="2026-01-02", end_date="2026-01-04").split("\n\n")[0].split("\n")
        return {cells[0].strip(): cells[1].strip() for cells in (line.split("|") for line in lines[2:])}

    share(store, OLDER_EXPORT)
    assert nutrition()["Sat 3 Jan 2026"] == "2000"
    assert answer("list_meals").startswith("Sat 3 Jan 2026\n")

    share(store, NEWER_EXPORT)
    after = {"Fri 2 Jan 2026": "1800", "Sat 3 Jan 2026": "2000", "Sun 4 Jan 2026": "1900", "Average": "1900"}
    assert nutrition() == after
    meals = answer("list_meals")
    assert meals.startswith("Sun 4 Jan 2026\n")
    assert "Total |" in answer("list_meals", start_date="2026-01-03")

    share(store, STRENGTH_ONLY)
    assert nutrition() == after
    before, now = meals.rpartition("\n\n"), answer("list_meals").rpartition("\n\n")
    assert now[0] == before[0]
    assert (before[2], now[2]) == (
        "Data has arrived up to: nutrition Sun 4 Jan 2026, no workouts yet, no strength sessions yet.",
        "Data has arrived up to: nutrition Sun 4 Jan 2026, strength sessions Mon 5 Jan 2026, no workouts yet.")
