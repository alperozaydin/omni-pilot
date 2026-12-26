"""The repair of the Ingest Check: what is in the bucket afterwards, and what it says still fails."""
import hashlib
from datetime import UTC, date, datetime, timedelta

import pytest
from botocore.exceptions import ClientError

from omni_pilot_cloud import CONFIG_KEYS, FOOD_DB_KEY, FOOD_FILES, MAPPINGS_KEY, RECIPES_KEY, indexer
from omni_pilot_cloud.repair import FailedFile, repair
from tests_cloud.helpers import (
    VALID_CONFIG,
    archive,
    deliver,
    export_file,
    food,
    food_files,
    index_file_of,
    index_rows,
    quick_day,
    refuse_puts,
    s3_error,
    simple_document,
    store_config,
    store_exports,
    upload,
    uploaded,
    versions,
    watch_file,
)

TODAY = date(2026, 1, 10)
NOON = datetime(2026, 1, 10, 12, tzinfo=UTC)
INDEX = "index/health.sqlite"
EXPORT_KEY = "macrofactor/macrofactor.xlsx"
EXPORT = export_file([quick_day("2026-01-03", 2000)], [food("2026-01-03")])
NEXT_EXPORT = export_file([quick_day("2026-01-04", 1900)], [food("2026-01-04")])
BAD = simple_document("BAD", durationSeconds="SECRET-VALUE")
BAD_KEY = "archive/workouts/BAD.json"
BROKEN = hashlib.sha256(b"broken").hexdigest()


def workout(name: str) -> bytes:
    return watch_file(simple_document(name))


def workout_ids(store) -> list[str]:
    return sorted(row["workout_id"] for row in index_rows(store)["watch_workouts"])


def written(store) -> int:
    return len(store.list_versions(""))


@pytest.fixture
def rebuilds(monkeypatch) -> list:
    """Counts the full rebuilds that `repair` asks for."""
    calls = []
    real = indexer.rebuild

    def rebuild(store):
        calls.append(1)
        return real(store)

    monkeypatch.setattr("omni_pilot_cloud.jobs.rebuild", rebuild)
    return calls


@pytest.mark.parametrize("with_index", [True, False])
def test_a_lost_event_is_made_up_for(store, with_index):
    """Files that no event was run for."""
    if with_index:
        indexer.rebuild(store)
    upload(store, "workouts/2026-01-05/a.json", workout("A"))
    upload(store, "manual/2026-01-05/b.json", workout("B"))
    upload(store, EXPORT_KEY, EXPORT)
    found = repair(store, TODAY)
    assert (found.count, found.not_archived, found.not_indexed, found.unreadable, found.index_error) == (
        3, [], [], [], None)
    assert workout_ids(store) == ["A", "B"]
    assert [row["date"] for row in index_rows(store)["daily_nutrition_logs"]] == ["2026-01-03"]
    assert repair(store, TODAY).count == 0


def test_a_newer_copy_counts_as_repaired(store):
    archive(store, simple_document("A"))
    repair(store, TODAY)
    archive(store, simple_document("A", durationSeconds=60))
    assert repair(store, TODAY).count == 1
    assert index_rows(store)["watch_workouts"][0]["duration_s"] == 60


def test_overwritten_and_deleted_uploads_are_found(store):
    upload(store, EXPORT_KEY, EXPORT)
    upload(store, EXPORT_KEY, NEXT_EXPORT)
    upload(store, "workouts/2026-01-05/a.json", workout("A"))
    store._client.delete_object(Bucket="omni-pilot-data", Key="workouts/2026-01-05/a.json")
    assert repair(store, TODAY).count == 3
    assert len(store.list_keys("exports/")) == 2
    assert workout_ids(store) == ["A"]


def test_nothing_to_do_downloads_nothing(store, monkeypatch):
    upload(store, "workouts/2026-01-05/a.json", workout("A"))
    upload(store, "manual/2026-01-05/broken.json", b"broken")
    upload(store, EXPORT_KEY, EXPORT)
    deliver(store)
    before = written(store)
    read = []
    real_get = store.get

    def get(key, *args, **options):
        read.append(key)
        return real_get(key, *args, **options)

    monkeypatch.setattr(store, "get", get)
    found = repair(store, TODAY)
    assert found.count == 0
    assert [file.key for file in found.unreadable] == [f"archive/unreadable/{BROKEN}.json"]
    assert set(read) == {INDEX, f"archive/unreadable/{BROKEN}.json"}
    assert written(store) == before


def test_uploads_older_than_60_days_are_left_alone(store, monkeypatch):
    for name in ("A", "B"):
        upload(store, f"workouts/2025-11-01/{name}.json", workout(name))
    uploaded(store, monkeypatch, {
        "workouts/2025-11-01/A.json": NOON - timedelta(days=60),
        "workouts/2025-11-01/B.json": NOON - timedelta(days=61),
    })
    repair(store, TODAY)
    assert workout_ids(store) == ["A"]


def test_a_folder_and_the_connection_check_are_ignored(store, capsys):
    for key in ("workouts/", "workouts/.check", "macrofactor/.check", "archive/workouts/", "exports/"):
        upload(store, key, b"")
    found = repair(store, TODAY)
    assert (found.count, found.not_archived, found.not_indexed, found.unreadable) == (0, [], [], [])
    assert store.list_keys("archive/") == ["archive/workouts/"]
    assert "ignored" not in capsys.readouterr().out


@pytest.mark.parametrize("stored", ["missing", "broken", "outdated"])
def test_an_unusable_index_is_rebuilt(store, tmp_path, monkeypatch, rebuilds, stored):
    archive(store, simple_document("A"))
    if stored == "broken":
        store.put(INDEX, b"broken")
    if stored == "outdated":
        with monkeypatch.context() as patched:
            patched.setattr("omni_pilot_cloud.health_index.SCHEMA_VERSION", 0)
            store.put(INDEX, index_file_of(tmp_path, simple_document("OLD")))
    found = repair(store, TODAY)
    assert (found.count, found.index_error, len(rebuilds)) == (1, None, 1)
    assert workout_ids(store) == ["A"]


def test_an_empty_bucket_gets_an_empty_index(store):
    found = repair(store, TODAY)
    assert (found.count, found.index_error) == (0, None)
    assert workout_ids(store) == []


def test_a_deleted_alias_file_takes_effect(store):
    store.put("exercise_aliases.yaml", b"Test Row: [Old Test Row]")
    assert repair(store, TODAY).count == 1
    assert len(index_rows(store)["exercise_aliases"]) == 1
    store._client.delete_object(Bucket="omni-pilot-data", Key="exercise_aliases.yaml")
    assert repair(store, TODAY).count == 0
    assert index_rows(store)["exercise_aliases"] == []


def states(store) -> dict[str, str]:
    return {row["source_key"]: row["state"] for row in index_rows(store)["config_files"]}


def test_config_files_cause_no_rebuild_every_morning(store, rebuilds, capsys):
    store_config(store)
    for name in CONFIG_KEYS:
        store.put(f"{name}.bak", b"broken: [")
    assert repair(store, TODAY).count == 2
    before = (len(rebuilds), versions(store, INDEX))
    capsys.readouterr()
    for _ in range(2):
        assert repair(store, TODAY).count == 0
    assert capsys.readouterr().out == ""  # nothing was tried, not even the similar names
    assert (len(rebuilds), versions(store, INDEX)) == before

    store.put("supplements.yaml", b"SECRET-VALUE: 1")
    failed = [("supplements.yaml", "line 1: unknown nutrient")]
    found = repair(store, TODAY)
    assert (found.count, [(one.key, one.reason) for one in found.not_indexed]) == (0, failed)
    assert states(store) == {"supplements.yaml": "invalid", "reference_ranges.yaml": "ok"}
    before = (len(rebuilds), versions(store, INDEX))
    for _ in range(2):
        found = repair(store, TODAY)
        assert (found.count, [(one.key, one.reason) for one in found.not_indexed]) == (0, failed)
    assert (len(rebuilds), versions(store, INDEX)) == before


@pytest.mark.parametrize("body", [VALID_CONFIG["supplements.yaml"], b"SECRET-VALUE: 1"])
def test_a_deleted_config_file_takes_effect(store, rebuilds, body):
    """Also one that was broken, although the index never held it."""
    store_config(store)
    store.put("supplements.yaml", body)
    repair(store, TODAY)
    before = len(rebuilds)
    store._client.delete_object(Bucket="omni-pilot-data", Key="supplements.yaml")
    for _ in range(2):
        found = repair(store, TODAY)
        assert (found.count, found.not_indexed) == (0, [])
        assert states(store) == {"supplements.yaml": "missing", "reference_ranges.yaml": "ok"}
        assert len(rebuilds) == before + 1


@pytest.mark.parametrize(("missing", "expected"), [(20, 0), (21, 1)])
def test_many_missing_files_lead_to_one_rebuild(store, rebuilds, missing, expected):
    indexer.rebuild(store)
    archive(store, *(simple_document(f"W-{n}") for n in range(missing)))
    assert repair(store, TODAY).count == missing
    assert len(rebuilds) == expected
    assert len(workout_ids(store)) == missing


@pytest.mark.parametrize("others", [1, 22])
def test_a_file_that_fails_stops_no_other(store, others):
    """One by one, and through the rebuild for many missing files."""
    indexer.rebuild(store)
    archive(store, BAD, *(simple_document(f"W-{n}") for n in range(others)))
    found = repair(store, TODAY)
    assert found.count == others
    assert len(workout_ids(store)) == others
    [failed] = found.not_indexed
    assert failed.key == BAD_KEY
    assert "workout.durationSeconds" in failed.reason and "SECRET-VALUE" not in failed.reason
    [stored] = store.list_files(BAD_KEY)
    assert failed == FailedFile(BAD_KEY, failed.reason, stored.uploaded_at)


def test_a_file_that_fails_in_a_rebuild_a_file_started_is_known_too(store, monkeypatch):
    """The index is lost after `repair` looked at it, so indexing one file builds it again from all."""
    archive(store, simple_document("A"))
    indexer.rebuild(store)
    archive(store, BAD, simple_document("B"))
    real = indexer.index_file

    def index_file(store, key):
        store._client.delete_object(Bucket="omni-pilot-data", Key=INDEX)
        return real(store, key)

    monkeypatch.setattr("omni_pilot_cloud.jobs.index_file", index_file)
    found = repair(store, TODAY)
    assert [failed.key for failed in found.not_indexed] == [BAD_KEY]
    assert workout_ids(store) == ["A", "B"]


def test_a_broken_alias_file_is_a_failed_file(store):
    store.put("exercise_aliases.yaml", b"SECRET-VALUE: [secret-value]")
    for _ in range(2):
        found = repair(store, TODAY)
        assert [(failed.key, failed.reason) for failed in found.not_indexed] == [
            ("exercise_aliases.yaml", "the alias file uses a current name as an old one")]
        assert (found.count, found.index_error) == (0, None)


def test_an_upload_that_cannot_be_archived(store, monkeypatch):
    now, before = "workouts/2026-01-05/now.json", "workouts/2026-01-05/before.json"
    latest = upload(store, now, workout("A"))
    replaced = upload(store, before, workout("B"))
    store._client.delete_object(Bucket="omni-pilot-data", Key=before)
    export = upload(store, EXPORT_KEY, EXPORT)
    uploaded(store, monkeypatch, {
        now: datetime(2026, 1, 5, 12, tzinfo=UTC), before: datetime(2026, 1, 6, 12, tzinfo=UTC),
        EXPORT_KEY: datetime(2026, 1, 7, 23, 30, tzinfo=UTC),  # already the 8th in Berlin
    })
    refuse_puts(store, monkeypatch, "archive/", "exports/")
    found = repair(store, TODAY)
    assert {failed.key: (failed.version_id, failed.reason, failed.gone_on) for failed in found.not_archived} == {
        now: (latest, "ClientError SlowDown", date(2026, 3, 6)),
        before: (replaced, "ClientError SlowDown", date(2026, 2, 5)),
        EXPORT_KEY: (export, "ClientError SlowDown", None),
    }
    assert (found.count, found.not_indexed) == (0, [])


def test_the_same_content_twice_is_archived_once(store, capsys):
    for name in ("a", "b"):
        upload(store, f"manual/2026-01-05/{name}.json", workout("A"))
    repair(store, TODAY)
    assert versions(store, "archive/workouts/A.json") == 1
    assert capsys.readouterr().out.count('"job": "archive"') == 1


def test_an_unreadable_file_is_tried_again(store, capsys):
    """However old it is. The copy stays, but it isn't unreadable any more."""
    readable = f"archive/unreadable/{hashlib.sha256(workout('A')).hexdigest()}.json"
    store.put(readable, workout("A"))
    store.put(f"archive/unreadable/{BROKEN}.json", b"broken")
    found = repair(store, TODAY)
    assert found.count == 1
    assert [file.key for file in found.unreadable] == [f"archive/unreadable/{BROKEN}.json"]
    assert workout_ids(store) == ["A"]
    assert store.head(readable) is not None
    assert capsys.readouterr().out.count('"job": "archive", "outcome": "archived"') == 1
    assert repair(store, TODAY).count == 0
    assert '"job": "archive"' not in capsys.readouterr().out


def test_an_upload_that_cannot_be_read_is_unreadable_at_once(store):
    upload(store, "manual/2026-01-05/broken.json", b"broken")
    found = repair(store, TODAY)
    assert (found.not_archived, [file.key for file in found.unreadable]) == (
        [], [f"archive/unreadable/{BROKEN}.json"])


def test_an_error_while_an_unreadable_file_is_tried_leaves_it_unreadable(store, monkeypatch, capsys):
    key = f"archive/unreadable/{BROKEN}.json"
    store.put(key, workout("A"))
    refuse_puts(store, monkeypatch, "archive/workouts/")
    assert [file.key for file in repair(store, TODAY).unreadable] == [key]
    assert '"outcome": "failed"' in capsys.readouterr().out


def test_an_index_that_cannot_be_built(store, monkeypatch):
    archive(store, simple_document("A"))
    refuse_puts(store, monkeypatch, "index/")
    found = repair(store, TODAY)
    assert (found.count, found.index_error, found.not_indexed) == (0, "ClientError SlowDown", [])


def test_an_error_while_listing_stops_the_check(store, monkeypatch):
    def list_versions(prefix):
        raise s3_error("SlowDown")

    monkeypatch.setattr(store, "list_versions", list_versions)
    with pytest.raises(ClientError):
        repair(store, TODAY)


def test_an_export_the_app_stored_itself_is_indexed(store):
    [key] = store_exports(store, EXPORT)
    assert repair(store, TODAY).count == 1
    assert [row["source_key"] for row in index_rows(store)["macrofactor_exports"]] == [key]


IRON = {"nutrients": {"iron_mg": 2.5}}
FOOD = food_files({"Test Porridge": {"text": "oats", **IRON}},
                  {"salad": {"foods": ["Test Salad"], "ingredients": {11: 1}}}, {11: IRON})
BROKEN_FOOD = {
    RECIPES_KEY: (b"SECRET-VALUE: 1", "custom_foods.yaml: recipe 1 isn't valid"),
    MAPPINGS_KEY: (b"[SECRET-VALUE]", "food_mappings.yaml: not valid"),
    FOOD_DB_KEY: (b"SECRET-VALUE", "food_db.json: the food database is no JSON object"),
}


def catalog(store) -> dict[str, str]:
    return {row["food_name"]: row["state"] for row in index_rows(store)["food_catalog"]}


def food_states(store) -> dict[str, str]:
    return {row["source_key"]: row["state"] for row in index_rows(store)["food_files"]}


def delete(store, key: str) -> None:
    store._client.delete_object(Bucket="omni-pilot-data", Key=key)


@pytest.mark.parametrize("broken", [None, *FOOD_FILES])
def test_food_files_cause_no_rebuild_every_morning(store, rebuilds, capsys, broken):
    store_exports(store, EXPORT)
    repair(store, TODAY)
    for name, body in FOOD.items():
        store.put(name, body)
        store.put(f"{name}.bak", b"broken: [")
    assert repair(store, TODAY).count == 3
    failed, held = {}, [name for name in FOOD_FILES if name != broken]
    if broken:
        body, reason = BROKEN_FOOD[broken]
        store.put(broken, body)
        failed = {broken: reason}
        repair(store, TODAY)
    before = (len(rebuilds), versions(store, INDEX))
    capsys.readouterr()
    for _ in range(2):
        found = repair(store, TODAY)
        assert (found.count, {one.key: one.reason for one in found.not_indexed}) == (0, failed)
    assert capsys.readouterr().out.count("\n") == 2 * len(failed)  # nothing else was tried
    assert (len(rebuilds), versions(store, INDEX)) == before == (1, 2 if broken is None else 3)
    assert catalog(store) == {"Test Porridge": "usda"}

    if broken:  # after a rebuild none of the files is held
        indexer.rebuild(store)
        before = versions(store, INDEX)
        for _ in range(2):
            found = repair(store, TODAY)
            assert {one.key: one.reason for one in found.not_indexed} == dict.fromkeys([broken, *held], failed[broken])
        assert (len(rebuilds), versions(store, INDEX)) == (1, before)


def test_missing_food_files_cause_no_rebuild(store, rebuilds):
    store_exports(store, EXPORT)
    for _ in range(3):
        assert repair(store, TODAY).not_indexed == []
    assert (len(rebuilds), versions(store, INDEX)) == (1, 1)
    assert catalog(store) == {"Test Porridge": "untranslated"}


def test_a_text_that_does_not_fit_causes_no_rebuild(store, rebuilds):
    store_exports(store, EXPORT)
    for name, body in FOOD.items():
        store.put(name, body)
    repair(store, TODAY)
    store.put(RECIPES_KEY, FOOD[RECIPES_KEY].replace(b"salad:", b'"\\ud800":'))
    repair(store, TODAY)
    before = versions(store, INDEX)
    for _ in range(2):
        assert {one.key for one in repair(store, TODAY).not_indexed} == set(FOOD_FILES)
    assert (len(rebuilds), versions(store, INDEX)) == (1, before)


def test_a_changed_database_is_picked_up_by_the_check(store, rebuilds):
    store_exports(store, EXPORT)
    for name, body in FOOD.items():
        store.put(name, body)
    repair(store, TODAY)
    store.put(FOOD_DB_KEY, food_files({"Test Porridge": {"text": "oats", "not_found": True}})[FOOD_DB_KEY])
    deliver(store)  # there is no event for it
    assert catalog(store) == {"Test Porridge": "usda"}
    assert repair(store, TODAY).count == 1
    assert catalog(store) == {"Test Porridge": "not_in_usda"}
    assert len(rebuilds) == 1


@pytest.mark.parametrize("broken", [False, True])
@pytest.mark.parametrize("name", FOOD_FILES)
def test_a_deleted_food_file_takes_effect(store, rebuilds, name, broken):
    store_exports(store, export_file(foods=[food("2026-01-03", "Test Salad"), food("2026-01-03")]))
    for key, body in FOOD.items():
        store.put(key, body)
    repair(store, TODAY)
    if broken:
        store.put(name, BROKEN_FOOD[name][0])
        repair(store, TODAY)
    assert (len(rebuilds), catalog(store)["Test Salad"]) == (1, "recipe")
    delete(store, name)
    for _ in range(2):
        found = repair(store, TODAY)
        assert (found.count, found.not_indexed) == (0, [])
        assert food_states(store) == {**dict.fromkeys(FOOD_FILES, "ok"), name: "missing"}
        assert len(rebuilds) == 2
    expected = {RECIPES_KEY: "untranslated", MAPPINGS_KEY: "recipe", FOOD_DB_KEY: "lookup_failed"}
    assert catalog(store)["Test Salad"] == expected[name]


def test_a_file_deleted_while_another_is_broken_leads_to_one_rebuild(store, rebuilds):
    store_exports(store, EXPORT)
    for name, body in FOOD.items():
        store.put(name, body)
    repair(store, TODAY)
    store.put(RECIPES_KEY, BROKEN_FOOD[RECIPES_KEY][0])
    delete(store, MAPPINGS_KEY)
    for _ in range(3):
        repair(store, TODAY)
        assert len(rebuilds) == 2
    assert food_states(store) == {RECIPES_KEY: "invalid", MAPPINGS_KEY: "missing", FOOD_DB_KEY: "ok"}
