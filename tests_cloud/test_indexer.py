"""Raw Archive to Health Index: the rows that are in the stored index afterwards."""
import copy
import itertools
import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from botocore.exceptions import ClientError

from omni_pilot_cloud import (
    CONFIG_KEYS,
    FOOD_DB_KEY,
    FOOD_FILES,
    MAPPINGS_KEY,
    RANGES_KEY,
    RECIPES_KEY,
    SUPPLEMENTS_KEY,
)
from omni_pilot_cloud.config_files import read_config
from omni_pilot_cloud.errors import FieldError, IngestError, UnreadableFile, WriteConflict
from omni_pilot_cloud.indexer import Indexed, RebuildResult, index_file, rebuild, refresh_catalog
from omni_pilot_cloud.workout_file import read_workout
from tests_cloud.helpers import (
    VALID_CONFIG,
    archive,
    before_put,
    export_file,
    food,
    food_files,
    index_rows,
    lift,
    quick_day,
    simple_document,
    store_config,
    store_exports,
    strength_set,
    versions,
    watch_document,
    watch_file,
)

INDEX = "index/health.sqlite"


def key(workout_id: str) -> str:
    return f"archive/workouts/{workout_id}.json"


def workout_ids(store) -> list[str]:
    return [row["workout_id"] for row in index_rows(store)["watch_workouts"]]


def full(workout_id: str, **changes) -> dict:
    """A complete document under another ID."""
    document = copy.deepcopy(watch_document())
    document["workout"]["id"] = workout_id
    return document | changes


BAD = simple_document("BAD", durationSeconds="SECRET")


def test_indexes_a_complete_file(store):
    archive(store, watch_document())
    assert index_file(store, key("TEST-1")).outcome == "rebuilt"  # there was no index yet

    rows = index_rows(store)
    expected = read_workout(watch_file())
    assert rows["watch_workouts"] == [{**expected.row, "archive_key": key("TEST-1")}]
    assert rows["watch_workout_zones"] == [{"workout_id": "TEST-1", **zone} for zone in expected.zones]
    assert rows["watch_workout_steps"] == [{"workout_id": "TEST-1", **step} for step in expected.steps]
    assert rows["indexed_sources"] == [{
        "source_key": key("TEST-1"), "etag": store.head(key("TEST-1")).etag, "exported_at": "2026-01-05T08:30:00Z",
    }]
    assert rows["index_meta"] == [{"key": "schema_version", "value": "5"}]


def test_the_archived_file_keeps_its_humidity(store):
    archive(store, watch_document())
    index_file(store, key("TEST-1"))
    assert store.get(key("TEST-1")).body == watch_file()
    assert index_rows(store)["watch_workouts"][0]["weather_humidity_pct"] == 83


def test_any_order_and_a_rebuild_give_the_same_rows(store):
    rebuild(store)
    empty = store.get(INDEX).body
    archive(store, full("A"), full("B"), simple_document("C"))
    found = []
    for order in itertools.permutations("ABC"):
        store.put(INDEX, empty)
        assert [index_file(store, key(name))[0] for name in order] == ["indexed"] * 3
        found.append(index_rows(store))
    rebuild(store)
    found.append(index_rows(store))
    assert sorted(row["workout_id"] for row in found[0]["watch_workouts"]) == ["A", "B", "C"]
    assert all(rows == found[0] for rows in found)


def test_a_newer_version_replaces_all_rows(store):
    archive(store, full("A"), full("B"))
    rebuild(store)
    shorter = full("A", activities=[])
    shorter["zones"][0]["zones"] = shorter["zones"][0]["zones"][:1]
    archive(store, shorter)
    assert index_file(store, key("A"))[0] == "indexed"

    rows = index_rows(store)
    assert [zone["zone"] for zone in rows["watch_workout_zones"] if zone["workout_id"] == "A"] == [1]
    assert [step for step in rows["watch_workout_steps"] if step["workout_id"] == "A"] == []
    assert len([step for step in rows["watch_workout_steps"] if step["workout_id"] == "B"]) == 2
    assert len(rows["watch_workouts"]) == len(rows["indexed_sources"]) == 2


def test_a_newer_file_that_cannot_be_indexed_removes_the_older_rows(store):
    """The index answers only from what is archived now, so the order and a rebuild make no difference."""
    archive(store, full("A"), full("B"))
    rebuild(store)
    bad = full("A")
    bad["workout"]["durationSeconds"] = "SECRET"
    archive(store, bad)
    with pytest.raises(FieldError, match="workout.durationSeconds"):
        index_file(store, key("A"))
    file_by_file = index_rows(store)
    assert {row["workout_id"] for table in file_by_file for row in file_by_file[table] if "workout_id" in row} == {"B"}
    assert [row["source_key"] for row in file_by_file["indexed_sources"]] == [key("B")]

    written = versions(store, INDEX)
    with pytest.raises(FieldError):  # Lambda tries again
        index_file(store, key("A"))
    assert versions(store, INDEX) == written

    assert list(rebuild(store).failed) == [key("A")]
    assert index_rows(store) == file_by_file


def test_the_same_file_again_writes_nothing(store):
    archive(store, full("A"))
    index_file(store, key("A"))
    assert index_file(store, key("A")) == Indexed("unchanged")
    assert versions(store, INDEX) == 1


@pytest.mark.parametrize("with_index", [True, False])
def test_a_write_conflict_loses_nothing(store, monkeypatch, with_index):
    if with_index:
        rebuild(store)
    archive(store, full("A"))

    def another_file():
        archive(store, full("B"))
        index_file(store, key("B"))

    before_put(store, monkeypatch, another_file)
    index_file(store, key("A"))
    assert sorted(workout_ids(store)) == ["A", "B"]


def test_an_older_copy_never_replaces_a_newer_one(store, monkeypatch):
    """The archived file is replaced and indexed right after this run has read the older one."""
    archive(store, full("A"))
    rebuild(store)
    archive(store, full("A", exportedAt="2026-01-06T00:00:00Z"))
    real_get = store.get

    def get(name, version_id=None):
        found = real_get(name, version_id)
        if name == key("A"):
            monkeypatch.setattr(store, "get", real_get)
            archive(store, full("A", exportedAt="2026-01-07T00:00:00Z"))
            index_file(store, key("A"))
        return found

    monkeypatch.setattr(store, "get", get)
    index_file(store, key("A"))
    assert [row["exported_at"] for row in index_rows(store)["watch_workouts"]] == ["2026-01-07T00:00:00Z"]


def test_a_rebuild_includes_a_file_that_came_in_between(store, monkeypatch):
    archive(store, full("A"))
    rebuild(store)

    def another_file():
        archive(store, full("B"))
        index_file(store, key("B"))

    before_put(store, monkeypatch, another_file)
    assert rebuild(store).workouts == 2
    assert sorted(workout_ids(store)) == ["A", "B"]


@pytest.mark.parametrize("job", [lambda store: index_file(store, key("A")), rebuild])
def test_gives_up_after_four_attempts(store, monkeypatch, job):
    archive(store, full("A"))
    names = iter(range(100))
    tried = before_put(store, monkeypatch, lambda: store.put(INDEX, f"other {next(names)}".encode()), times=99)
    with pytest.raises(WriteConflict):
        job(store)
    assert tried == [INDEX] * 4


def _sqlite_file(*statements: str) -> bytes:
    with closing(sqlite3.connect(":memory:")) as connection:
        for statement in statements:
            connection.execute(statement)
        connection.commit()
        return connection.serialize()


@pytest.mark.parametrize("stored", [
    None,
    b"broken",
    _sqlite_file("CREATE TABLE something_else (a)"),
    _sqlite_file("CREATE TABLE index_meta (key, value)"),
    _sqlite_file("CREATE TABLE index_meta (key, value)", "INSERT INTO index_meta VALUES ('schema_version', '0')"),
])
def test_missing_broken_or_outdated_index_is_rebuilt(store, stored):
    if stored is not None:
        store.put(INDEX, stored)
    archive(store, full("A"), full("B"))
    outcome, result, *_ = index_file(store, key("B"))
    assert (outcome, result.workouts, result.failed) == ("rebuilt", 2, {})
    assert sorted(workout_ids(store)) == ["A", "B"]


@pytest.mark.parametrize("damage", [
    lambda whole: whole[: len(whole) // 2],
    lambda whole: whole[: len(whole) // 2] + b"\xff" * (len(whole) // 2),  # its schema_version can still be read
])
def test_a_damaged_index_is_rebuilt(store, damage):
    archive(store, *(full(f"W{number}") for number in range(20)))
    rebuild(store)
    store.put(INDEX, damage(store.get(INDEX).body))
    archive(store, full("NEW"))
    assert index_file(store, key("NEW"))[0] == "rebuilt"
    assert len(workout_ids(store)) == 21


def test_one_bad_file_does_not_stop_a_rebuild(store):
    archive(store, full("A"), BAD, full("C"))
    result = rebuild(store)
    assert result.workouts == 2
    assert list(result.failed) == [key("BAD")]
    assert "workout.durationSeconds" in result.failed[key("BAD")]
    assert "SECRET" not in result.failed[key("BAD")]
    assert sorted(workout_ids(store)) == ["A", "C"]


def test_an_extreme_file_does_not_stop_a_rebuild(store):
    deep = watch_file(simple_document("DEEP", metadata={"key": "@@"}))
    huge = watch_file(simple_document("HUGE", weather={"humidityPercent": "@@"}))
    archive(store, full("A"))
    store.put(key("DEEP"), deep.replace(b'"@@"', b"[" * 5000 + b"]" * 5000))
    store.put(key("HUGE"), huge.replace(b'"@@"', b"1" + b"0" * 400))
    result = rebuild(store)
    assert (result.workouts, sorted(result.failed)) == (1, [key("DEEP"), key("HUGE")])


def test_a_file_that_sqlite_refuses_is_a_failed_file_too(store):
    doubled = full("DOUBLED")
    doubled["zones"] *= 2
    archive(
        store,
        full("A"),
        doubled,
        simple_document("HUGE", activityTypeRaw=2**70),
        simple_document("TEXT", timeZone="@@"),
    )
    store.put(key("TEXT"), store.get(key("TEXT")).body.replace(b"@@", b"\\ud800"))
    result = rebuild(store)
    assert (result.workouts, sorted(result.failed)) == (1, [key("DOUBLED"), key("HUGE"), key("TEXT")])
    rows = index_rows(store)
    assert {row["workout_id"] for table in ("watch_workouts", "watch_workout_zones") for row in rows[table]} == {"A"}


@pytest.mark.parametrize("started_by", ["A", "BAD"])
def test_a_rebuild_started_by_a_file_reports_all_bad_files(store, started_by):
    archive(store, full("A"), BAD, full("C"))
    outcome, result, *_ = index_file(store, key(started_by))
    assert (outcome, result.workouts, list(result.failed)) == ("rebuilt", 2, [key("BAD")])
    assert sorted(workout_ids(store)) == ["A", "C"]
    with pytest.raises(FieldError):
        index_file(store, key("BAD"))


def test_an_id_that_does_not_match_its_key_is_a_failed_file(store):
    archive(store, full("A"))
    store.put(key("COPY"), watch_file(full("A")))
    result = rebuild(store)
    assert (result.workouts, list(result.failed)) == (1, [key("COPY")])


def test_an_s3_error_in_a_rebuild_keeps_the_old_index(store, monkeypatch):
    archive(store, full("A"), full("B"))
    rebuild(store)
    real_get = store.get

    def failing_get(name, version_id=None):
        if name == key("B"):
            raise ClientError({"Error": {"Code": "SlowDown"}}, "GetObject")
        return real_get(name, version_id)

    monkeypatch.setattr(store, "get", failing_get)
    with pytest.raises(ClientError):
        rebuild(store)
    assert versions(store, INDEX) == 1


def test_a_file_missing_from_the_archive_fails(store):
    with pytest.raises(IngestError):
        index_file(store, key("NOPE"))
    assert store.head(INDEX) is None


def test_an_empty_archive_gives_an_empty_index(store):
    assert rebuild(store).workouts == 0
    assert index_rows(store)["watch_workouts"] == []


def test_a_folder_made_in_the_console_is_no_file(store):
    archive(store, full("A"))
    store.put("archive/workouts/", b"")
    result = rebuild(store)
    assert (result.workouts, result.failed) == (1, {})


OLDER_EXPORT = export_file([quick_day("2026-01-03", 2000)], [food("2026-01-03", kcal=2000)], made="2026-01-03T23:00:00")
NEWER_EXPORT = export_file([quick_day("2026-01-03"), quick_day("2026-01-04", 1900)], made="2026-01-04T23:00:00")


def calories(store) -> dict[str, float]:
    return {row["date"]: row["calories_kcal"] for row in index_rows(store)["daily_nutrition_logs"]}


def test_indexes_an_export(store):
    [first, second] = store_exports(store, OLDER_EXPORT, NEWER_EXPORT)
    outcome, result, missing, unknown = index_file(store, first)
    assert (outcome, result, missing, unknown) == ("rebuilt", RebuildResult(workouts=0, exports=2, failed={}), (), 0)
    assert index_file(store, second) == Indexed("unchanged")
    [third] = store_exports(store, export_file([quick_day("2026-01-05", 1800)], made="2026-01-05T23:00:00"))
    assert index_file(store, third) == Indexed("indexed")
    assert calories(store) == {"2026-01-03": 2000, "2026-01-04": 1900, "2026-01-05": 1800}
    sources = {row["source_key"]: row for row in index_rows(store)["indexed_sources"]}
    assert sources[first] == {
        "source_key": first, "etag": store.head(first).etag, "exported_at": "2026-01-03T23:00:00.000000"}


def test_the_upload_time_decides_between_exports_that_do_not_say_when_they_were_made(store, monkeypatch):
    bodies = [export_file([quick_day("2026-01-03", kcal)], made=None) for kcal in (1000, 2000)]
    keys = store_exports(store, *bodies)
    real_get = store.get

    def get(name, *arguments):
        found = real_get(name, *arguments)
        if name in keys:  # the first one was uploaded last
            found = replace(found, uploaded_at=datetime(2026, 1, 10 - keys.index(name), tzinfo=UTC))
        return found

    monkeypatch.setattr(store, "get", get)
    rebuild(store)
    assert calories(store) == {"2026-01-03": 1000}


def test_a_changed_export_says_what_it_lacks(store):
    rebuild(store)
    renamed = export_file([quick_day("2026-01-03", 2000)], [food("2026-01-03")], rename={"Protein (g)": "Renamed"},
                          sheets={"New Sheet": [["x"]]})
    [changed] = store_exports(store, renamed)
    assert index_file(store, changed) == Indexed(
        "indexed", missing=("Food Log: Protein (g)", "Quick Export: Protein (g)"), unknown=3)


def test_workouts_and_exports_in_any_order_equal_a_rebuild(store):
    rebuild(store)
    empty = store.get(INDEX).body
    archive(store, full("A"), simple_document("B"))
    keys = [key("A"), key("B"), *store_exports(store, OLDER_EXPORT, NEWER_EXPORT)]
    found = []
    for order in itertools.permutations(keys):
        store.put(INDEX, empty)
        assert [index_file(store, name).outcome for name in order] == ["indexed"] * 4
        found.append(index_rows(store))
    assert rebuild(store) == RebuildResult(workouts=2, exports=2, failed={})
    assert all(rows == index_rows(store) for rows in found)
    assert calories(store) == {"2026-01-03": 2000, "2026-01-04": 1900}


def test_a_write_conflict_loses_no_export(store, monkeypatch):
    rebuild(store)
    [first] = store_exports(store, OLDER_EXPORT)

    def another_export():
        [second] = store_exports(store, NEWER_EXPORT)
        index_file(store, second)

    before_put(store, monkeypatch, another_export)
    index_file(store, first)
    assert calories(store) == {"2026-01-03": 2000, "2026-01-04": 1900}


def test_an_export_with_other_content_under_the_same_key_rebuilds(store):
    [first, second] = store_exports(store, OLDER_EXPORT, NEWER_EXPORT)
    rebuild(store)
    store.put(first, export_file([quick_day("2026-01-02", 1700)], made="2026-01-02T23:00:00"))
    assert index_file(store, first) == Indexed("rebuilt", RebuildResult(workouts=0, exports=2, failed={}))
    assert calories(store) == {"2026-01-02": 1700, "2026-01-03": None, "2026-01-04": 1900}

    store.put(first, b"broken")
    assert index_file(store, first).rebuilt.failed == {first: "the file can't be opened"}
    assert calories(store) == {"2026-01-03": None, "2026-01-04": 1900}


def test_an_unreadable_export_fails_and_is_left_out_of_a_rebuild(store):
    archive(store, full("A"))
    [good] = store_exports(store, OLDER_EXPORT)
    rebuild(store)
    before, written = index_rows(store), versions(store, INDEX)
    store.put("exports/broken.xlsx", b"broken")
    with pytest.raises(UnreadableFile, match="the file can't be opened"):
        index_file(store, "exports/broken.xlsx")
    assert versions(store, INDEX) == written
    assert rebuild(store) == RebuildResult(
        workouts=1, exports=1, failed={"exports/broken.xlsx": "the file can't be opened"})
    assert index_rows(store) == before


def links(store) -> list[tuple[str, str]]:
    return [(row["workout_id"], row["session_key"]) for row in index_rows(store)["workout_links"]]


STRENGTH_EXPORT = export_file(sessions=[strength_set("2026-01-05"), strength_set("2026-01-06", duration=2000)])


def test_links_do_not_depend_on_the_order(store):
    rebuild(store)
    empty = store.get(INDEX).body
    archive(store, lift("A"), lift("B", "2026-01-06T09:00:00+01:00"))
    keys = [key("A"), key("B"), *store_exports(store, STRENGTH_EXPORT, OLDER_EXPORT)]
    found = []
    for order in itertools.permutations(keys):
        store.put(INDEX, empty)
        assert {index_file(store, name).outcome for name in order} == {"indexed"}
        found.append(index_rows(store))
    rebuild(store)
    assert all(rows == index_rows(store) for rows in found)
    assert links(store) == [("A", "2026-01-05 3000 1")]
    assert index_rows(store)["unlinked_workouts"] == [{"workout_id": "B", "reason": "too_far"}]


@pytest.mark.parametrize(("changed", "expected"), [
    (lift("A", "2026-01-06T09:00:00+01:00", seconds=2000), [("A", "2026-01-06 2000 1")]),
    (lift("A", "2026-01-07T09:00:00+01:00"), []),
    (lift("A", activityType="climbing"), []),
], ids=["another day with a session", "another day", "another type"])
def test_a_newer_copy_on_another_day_or_of_another_type_loses_the_link(store, changed, expected):
    archive(store, lift("A"))
    store_exports(store, STRENGTH_EXPORT)
    rebuild(store)
    assert links(store) == [("A", "2026-01-05 3000 1")]
    archive(store, changed)
    assert index_file(store, key("A")).outcome == "indexed"
    file_by_file = index_rows(store)
    assert links(store) == expected
    rebuild(store)
    assert index_rows(store) == file_by_file


def test_a_workout_that_moves_away_frees_the_session_for_another(store):
    archive(store, lift("A"), lift("B", "2026-01-05T18:00:00+01:00"))
    store_exports(store, STRENGTH_EXPORT)
    rebuild(store)
    assert links(store) == []
    archive(store, lift("A", "2026-01-07T09:00:00+01:00"))
    index_file(store, key("A"))
    assert links(store) == [("B", "2026-01-05 3000 1")]
    assert index_rows(store)["unlinked_workouts"] == []


def test_a_workout_that_cannot_be_indexed_any_more_loses_its_link(store):
    archive(store, lift("A"), lift("B", "2026-01-05T18:00:00+01:00", seconds=3100))
    store_exports(store, STRENGTH_EXPORT)
    rebuild(store)
    assert index_rows(store)["unlinked_workouts"] == [
        {"workout_id": "A", "reason": "ambiguous"}, {"workout_id": "B", "reason": "ambiguous"}]
    archive(store, lift("A", durationSeconds="SECRET"))
    with pytest.raises(FieldError):
        index_file(store, key("A"))
    file_by_file = index_rows(store)
    assert links(store) == [("B", "2026-01-05 3000 1")]
    assert file_by_file["unlinked_workouts"] == []
    rebuild(store)
    assert index_rows(store) == file_by_file


ALIASES = "exercise_aliases.yaml"


def aliases(store) -> dict[str, str]:
    return {row["old_name"]: row["name"] for row in index_rows(store)["exercise_aliases"]}


def test_aliases_are_replaced(store):
    rebuild(store)
    store.put(ALIASES, b"Test Row: [Old Test Row]\nTest Dip: [Old Test Dip]\n")
    assert index_file(store, ALIASES) == Indexed("indexed")
    assert aliases(store) == {"old test row": "Test Row", "old test dip": "Test Dip"}
    assert index_file(store, ALIASES) == Indexed("unchanged")
    store.put(ALIASES, b"Test Dip: [Older Test Dip]\n")
    assert index_file(store, ALIASES) == Indexed("indexed")
    assert aliases(store) == {"older test dip": "Test Dip"}
    assert index_rows(store)["indexed_sources"] == [
        {"source_key": ALIASES, "etag": store.head(ALIASES).etag, "exported_at": None}]


def test_a_broken_alias_file_joins_nothing_and_stops_nothing(store):
    store.put(ALIASES, b"Test Row: [Old Test Row]\n")
    rebuild(store)
    store.put(ALIASES, b"Test Row: Old Test Row\n")
    error = "the alias file has to be a list of names, each with its old names"
    with pytest.raises(FieldError, match=f"^{error}$"):
        index_file(store, ALIASES)
    assert aliases(store) == {}
    written = versions(store, INDEX)
    with pytest.raises(FieldError):  # Lambda tries again
        index_file(store, ALIASES)
    assert versions(store, INDEX) == written

    [export] = store_exports(store, STRENGTH_EXPORT)
    assert index_file(store, export) == Indexed("indexed")
    file_by_file = index_rows(store)
    assert rebuild(store) == RebuildResult(workouts=0, exports=1, failed={ALIASES: error})
    assert index_rows(store) == file_by_file


def test_a_rebuild_reads_the_aliases(store):
    store_exports(store, STRENGTH_EXPORT)
    store.put(ALIASES, b"Test Row: [Old Test Row]\n")
    store.put(f"{ALIASES}.bak", b"broken: [")
    assert rebuild(store) == RebuildResult(workouts=0, exports=1, failed={})
    assert aliases(store) == {"old test row": "Test Row"}


def test_the_alias_file_builds_a_missing_index(store):
    store_exports(store, STRENGTH_EXPORT)
    store.put(ALIASES, b"Test Row: [Old Test Row]\n")
    assert index_file(store, ALIASES) == Indexed("rebuilt", RebuildResult(workouts=0, exports=1, failed={}))
    assert aliases(store) == {"old test row": "Test Row"}


MISSING = {"state": "missing", "reason": None, "content_json": None}
# By file: another valid body, and a broken one with its error.
OTHER_CONFIG = {
    SUPPLEMENTS_KEY: b"zinc_mg: 7.5\n",
    RANGES_KEY: VALID_CONFIG[RANGES_KEY].replace(b"body_weight_kg: 70", b"body_weight_kg: 81.5"),
}
BROKEN_CONFIG = {
    SUPPLEMENTS_KEY: (b"iron_mg: 5\nSECRET: 1\n", "line 2: unknown nutrient"),
    RANGES_KEY: (b"nutrients: {}\n", "demographic is missing"),
}


def configs(store) -> dict[str, dict]:
    rows = index_rows(store)["config_files"]
    return {row.pop("source_key"): row for row in rows}


def valid(key: str, body: bytes) -> dict:
    """The row of a file that passes the check, with its content read back from JSON."""
    return {"state": "ok", "reason": None, "content": read_config(key, body)}


def config(store, key: str) -> dict:
    row = configs(store)[key]
    return {"state": row["state"], "reason": row["reason"], "content": json.loads(row["content_json"])}


def test_a_new_index_has_both_files_as_missing(store):
    rebuild(store)
    assert configs(store) == {key: MISSING for key in CONFIG_KEYS}


@pytest.mark.parametrize("key", CONFIG_KEYS)
def test_a_config_file_is_replaced(store, key):
    rebuild(store)
    for body in (VALID_CONFIG[key], OTHER_CONFIG[key]):
        store.put(key, body)
        assert index_file(store, key) == Indexed("indexed")
        assert config(store, key) == valid(key, body)
        assert index_rows(store)["indexed_sources"] == [
            {"source_key": key, "etag": store.head(key).etag, "exported_at": None}]
        assert index_file(store, key) == Indexed("unchanged")
    [other] = set(CONFIG_KEYS) - {key}
    assert configs(store)[other] == MISSING


@pytest.mark.parametrize("key", CONFIG_KEYS)
def test_a_broken_config_file_loses_its_content_and_stops_nothing(store, key):
    store.put(key, VALID_CONFIG[key])
    rebuild(store)
    body, error = BROKEN_CONFIG[key]
    store.put(key, body)
    with pytest.raises(FieldError) as raised:
        index_file(store, key)
    assert str(raised.value) == error
    assert configs(store)[key] == {"state": "invalid", "reason": error, "content_json": None}
    assert index_rows(store)["indexed_sources"] == []
    written = versions(store, INDEX)
    with pytest.raises(FieldError):  # Lambda tries again
        index_file(store, key)
    assert versions(store, INDEX) == written

    [export] = store_exports(store, STRENGTH_EXPORT)
    assert index_file(store, export) == Indexed("indexed")
    file_by_file = index_rows(store)
    assert rebuild(store) == RebuildResult(workouts=0, exports=1, failed={key: error})
    assert index_rows(store) == file_by_file

    store.put(key, VALID_CONFIG[key])
    assert index_file(store, key) == Indexed("indexed")
    assert config(store, key) == valid(key, VALID_CONFIG[key])


def test_another_mistake_replaces_the_reason(store):
    rebuild(store)
    for body, error in ((b"SECRET: 1\n", "line 1: unknown nutrient"), (b"iron_mg:\n", "line 1: iron_mg has to be a")):
        store.put(SUPPLEMENTS_KEY, body)
        with pytest.raises(FieldError, match=error):
            index_file(store, SUPPLEMENTS_KEY)
        assert configs(store)[SUPPLEMENTS_KEY]["reason"].startswith(error)


def test_a_rebuild_reads_the_config_files(store):
    store_config(store)
    for key in CONFIG_KEYS:
        store.put(f"{key}.bak", b"broken: [")
    assert rebuild(store) == RebuildResult(workouts=0, exports=0, failed={})
    for key, body in VALID_CONFIG.items():
        assert config(store, key) == valid(key, body)


def test_a_config_file_builds_a_missing_index(store):
    store_exports(store, STRENGTH_EXPORT)
    store_config(store)
    assert index_file(store, SUPPLEMENTS_KEY) == Indexed("rebuilt", RebuildResult(workouts=0, exports=1, failed={}))
    assert {row["state"] for row in configs(store).values()} == {"ok"}


NO_FIT = "the food files have a text or number that doesn't fit the index"
IRON = {"nutrients": {"iron_mg": 2.5}}
FOODS = {"Test Porridge": {"text": "oats", **IRON}, "Water": {"text": "skip"}}
RECIPES = {"salad": {"foods": ["Test Salad"], "ingredients": {11: 1}}}
GOOD_FOOD = food_files(FOODS, RECIPES, {11: IRON})
BROKEN_RECIPE = b"SECRET:\n  foods: [SECRET]\n"
RECIPE_ERROR = "custom_foods.yaml: recipe 1 isn't valid"
FOOD_EXPORT = export_file(foods=[food("2026-01-03", name) for name in ("Test Porridge", "Water", "Test Salad")])
SOUP_EXPORT = export_file(foods=[food("2026-01-04", "Test Soup")], made="2026-01-06T12:00:00")
CATALOG = {"Test Porridge": "usda", "Water": "skipped", "Test Salad": "recipe"}


def put_all(store, files: dict[str, bytes]) -> None:
    for key, body in files.items():
        store.put(key, body)


def catalog(store) -> dict[str, str]:
    return {row["food_name"]: row["state"] for row in index_rows(store)["food_catalog"]}


def food_states(store) -> dict[str, tuple[str, str | None]]:
    return {row["source_key"]: (row["state"], row["reason"]) for row in index_rows(store)["food_files"]}


def held_food_files(store) -> set[str]:
    return {row["source_key"] for row in index_rows(store)["indexed_sources"]} & set(FOOD_FILES)


def test_a_new_index_has_the_food_files_as_missing(store):
    rebuild(store)
    assert food_states(store) == dict.fromkeys(FOOD_FILES, ("missing", None))


def test_the_food_files_are_read_in_order(store, monkeypatch):
    """The database last, because every writer uploads it first. All of them after the index and the export."""
    rebuild(store)
    put_all(store, GOOD_FOOD)
    [export] = store_exports(store, FOOD_EXPORT)
    read, real_get = [], store.get

    def get(name, *arguments, **options):
        read.append(name)
        return real_get(name, *arguments, **options)

    monkeypatch.setattr(store, "get", get)
    index_file(store, export)
    assert read == [INDEX, export, RECIPES_KEY, MAPPINGS_KEY, FOOD_DB_KEY]


def test_a_food_file_builds_a_missing_index(store):
    store_exports(store, FOOD_EXPORT)
    put_all(store, GOOD_FOOD)
    assert index_file(store, RECIPES_KEY) == Indexed("rebuilt", RebuildResult(workouts=0, exports=1, failed={}))
    assert catalog(store) == CATALOG
    assert held_food_files(store) == set(FOOD_FILES)
    for name in FOOD_FILES:
        assert index_file(store, name) == Indexed("unchanged")
    assert versions(store, INDEX) == 1


def test_a_workout_leaves_the_catalog_alone(store):
    store_exports(store, FOOD_EXPORT)
    put_all(store, GOOD_FOOD)
    rebuild(store)
    store.put(RECIPES_KEY, BROKEN_RECIPE)
    archive(store, full("A"))
    assert index_file(store, key("A")) == Indexed("indexed")
    assert (catalog(store), food_states(store)[RECIPES_KEY]) == (CATALOG, ("ok", None))


def test_a_broken_recipe_file_keeps_the_catalog(store):
    store_exports(store, FOOD_EXPORT)
    put_all(store, GOOD_FOOD)
    rebuild(store)
    before = index_rows(store)
    tables = ("food_catalog", "recipe_ingredients")

    store.put(RECIPES_KEY, BROKEN_RECIPE)
    with pytest.raises(FieldError) as raised:
        index_file(store, RECIPES_KEY)
    assert str(raised.value) == RECIPE_ERROR
    assert food_states(store)[RECIPES_KEY] == ("invalid", RECIPE_ERROR)
    assert held_food_files(store) == {MAPPINGS_KEY, FOOD_DB_KEY}

    changed = food_files({**FOODS, "Test Porridge": {"text": "skip"}, "Test Soup": IRON})
    store.put(FOOD_DB_KEY, changed[FOOD_DB_KEY])
    store.put(MAPPINGS_KEY, changed[MAPPINGS_KEY])
    [export] = store_exports(store, SOUP_EXPORT)
    assert index_file(store, export) == Indexed("indexed")
    after = index_rows(store)
    assert [after[table] for table in tables] == [before[table] for table in tables]
    assert {row["food_name"] for row in after["food_log_entries"]} == {*CATALOG, "Test Soup"}

    written = versions(store, INDEX)
    for name in (*FOOD_FILES, *FOOD_FILES):  # Lambda and every check try again
        with pytest.raises(FieldError, match=f"^{RECIPE_ERROR}$"):
            index_file(store, name)
    assert index_file(store, export) == Indexed("unchanged")
    assert versions(store, INDEX) == written


def test_a_rebuild_with_a_broken_recipe_file_has_no_catalog(store):
    archive(store, full("A"))
    store_exports(store, FOOD_EXPORT)
    put_all(store, {**GOOD_FOOD, RECIPES_KEY: BROKEN_RECIPE})
    assert rebuild(store) == RebuildResult(workouts=1, exports=1, failed={RECIPES_KEY: RECIPE_ERROR})
    rows = index_rows(store)
    assert (rows["food_catalog"], rows["recipe_ingredients"]) == ([], [])
    assert food_states(store) == {
        RECIPES_KEY: ("invalid", RECIPE_ERROR), MAPPINGS_KEY: ("ok", None), FOOD_DB_KEY: ("ok", None)}
    assert held_food_files(store) == set()
    assert (workout_ids(store), len(rows["food_log_entries"])) == (["A"], 3)


def test_a_fixed_file_brings_everything_up_to_date(store):
    """What the other files and a new export brought while it was broken."""
    store_exports(store, FOOD_EXPORT)
    put_all(store, GOOD_FOOD)
    rebuild(store)
    store.put(RECIPES_KEY, BROKEN_RECIPE)
    with pytest.raises(FieldError):
        index_file(store, RECIPES_KEY)
    changed = food_files(
        {**FOODS, "Water": {"text": "water", "not_found": True}, "Test Soup": IRON}, RECIPES, {11: IRON})
    store.put(FOOD_DB_KEY, changed[FOOD_DB_KEY])
    store.put(MAPPINGS_KEY, changed[MAPPINGS_KEY])
    [export] = store_exports(store, SOUP_EXPORT)
    index_file(store, export)

    store.put(RECIPES_KEY, GOOD_FOOD[RECIPES_KEY])  # the same bytes as before
    assert index_file(store, RECIPES_KEY) == Indexed("indexed")
    assert catalog(store) == {**CATALOG, "Water": "not_in_usda", "Test Soup": "usda"}
    assert food_states(store) == dict.fromkeys(FOOD_FILES, ("ok", None))
    file_by_file = index_rows(store)
    rebuild(store)
    assert index_rows(store) == file_by_file


def test_what_sqlite_refuses_in_a_food_file_is_a_broken_file(store):
    """It can't tell which file it is, so every one that exists is."""
    store_exports(store, FOOD_EXPORT)
    put_all(store, GOOD_FOOD)
    rebuild(store)
    store.put(RECIPES_KEY, GOOD_FOOD[RECIPES_KEY].replace(b"salad:", b'"\\ud800":'))
    store._client.delete_object(Bucket="omni-pilot-data", Key=MAPPINGS_KEY)
    states = {RECIPES_KEY: ("invalid", NO_FIT), MAPPINGS_KEY: ("missing", None), FOOD_DB_KEY: ("invalid", NO_FIT)}

    [export] = store_exports(store, SOUP_EXPORT)
    assert index_file(store, export) == Indexed("indexed")
    assert (catalog(store), food_states(store)) == (CATALOG, states)
    written = versions(store, INDEX)
    for name in (RECIPES_KEY, FOOD_DB_KEY):
        with pytest.raises(FieldError, match=f"^{NO_FIT}$"):
            index_file(store, name)
    assert versions(store, INDEX) == written

    assert rebuild(store).failed == {RECIPES_KEY: NO_FIT, FOOD_DB_KEY: NO_FIT}
    assert (catalog(store), food_states(store)) == ({}, states)

    put_all(store, GOOD_FOOD)
    assert index_file(store, RECIPES_KEY) == Indexed("indexed")
    assert catalog(store) == {**CATALOG, "Test Soup": "untranslated"}


def test_after_a_conflict_the_food_files_are_read_again(store, monkeypatch):
    rebuild(store)
    put_all(store, food_files({}))
    [first] = store_exports(store, FOOD_EXPORT)

    def meanwhile():
        put_all(store, GOOD_FOOD)
        [second] = store_exports(store, SOUP_EXPORT)
        index_file(store, second)

    before_put(store, monkeypatch, meanwhile)
    index_file(store, first)
    assert catalog(store) == {**CATALOG, "Test Soup": "untranslated"}


def test_refresh_catalog_writes_the_index_only_when_a_food_file_changed(store):
    """A changed database has no event of its own."""
    store_exports(store, FOOD_EXPORT)
    put_all(store, food_files({}))
    rebuild(store)
    refresh_catalog(store)
    assert versions(store, INDEX) == 1
    put_all(store, GOOD_FOOD)
    refresh_catalog(store)
    assert (catalog(store), versions(store, INDEX)) == (CATALOG, 2)


def test_refresh_catalog_builds_a_missing_index(store):
    store_exports(store, FOOD_EXPORT)
    put_all(store, GOOD_FOOD)
    refresh_catalog(store)
    assert catalog(store) == CATALOG


def test_an_s3_error_while_reading_a_food_file_stores_nothing(store, monkeypatch):
    """So the event is delivered again, and no export is indexed with an old catalog."""
    rebuild(store)
    put_all(store, GOOD_FOOD)
    [export] = store_exports(store, FOOD_EXPORT)
    real_get = store.get

    def get(name, *arguments, **options):
        if name == FOOD_DB_KEY:
            raise ClientError({"Error": {"Code": "SlowDown"}}, "GetObject")
        return real_get(name, *arguments, **options)

    monkeypatch.setattr(store, "get", get)
    with pytest.raises(ClientError):
        index_file(store, export)
    assert versions(store, INDEX) == 1
