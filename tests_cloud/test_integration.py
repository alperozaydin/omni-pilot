"""The whole chain: files land in the bucket, and the function runs for every event S3 would send."""
import itertools
import json
import socket
from datetime import UTC, date, datetime, timedelta
from unittest.mock import Mock

import pytest
import requests

from omni_pilot.enricher import MATCH_VERSION
from omni_pilot_cloud import FOOD_DB_KEY, FOOD_FILES, MAPPINGS_KEY, TOKEN_PATH
from omni_pilot_cloud.errors import IngestError
from omni_pilot_cloud.food_catalog import read_food_files
from omni_pilot_cloud.food_lookup import Lookups
from omni_pilot_cloud.handler import run
from omni_pilot_cloud.ingest_check import Topic
from omni_pilot_cloud.server.app import start
from omni_pilot_cloud.server.login import Tokens, fingerprint
from tests_cloud.food_services import usda_food
from tests_cloud.helpers import (
    VALID_CONFIG,
    FakeSns,
    call,
    deliver,
    export_file,
    food,
    food_files,
    index_rows,
    lift,
    muscle_sheets,
    quick_day,
    s3_error,
    s3_event,
    sample_run,
    simple_document,
    store_config,
    strength_set,
    upload,
    uploaded,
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


def share(store, *exports: bytes, lookups: Lookups | None = None) -> None:
    """Share exports from the phone, one after the other. The phone always uses the same name."""
    for body in exports:
        upload(store, "macrofactor/macrofactor.xlsx", body)
        deliver(store, lookups)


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


def test_config_files_in_any_order_equal_a_rebuild(store):
    files = {"workouts/a.json": watch_file(lift("LIFT")), "macrofactor/a.xlsx": OLDER_EXPORT, **VALID_CONFIG}
    found = []
    for order in itertools.permutations(files):
        for name in store.list_keys(""):
            store._client.delete_object(Bucket="omni-pilot-data", Key=name)
        for name in order:
            upload(store, name, files[name])
            deliver(store)
        rows = index_rows(store)
        assert run({"command": "rebuild"}, store) == {"workouts": 1, "exports": 1, "failed": {}}
        assert index_rows(store) == rows
        rows["macrofactor_exports"][0].pop("rank")  # it has the time of the upload
        found.append(rows)
    assert [row["state"] for row in found[0]["config_files"]] == ["ok", "ok"]
    assert all(rows == found[0] for rows in found)


IRON = {"nutrients": {"iron_mg": 2.5}}
FOOD = food_files({"Test Porridge": {"text": "oats", **IRON}},
                  {"salad": {"foods": ["Test Salad"], "ingredients": {11: 1}}}, {11: IRON})
FOOD_EXPORT = export_file(foods=[food("2026-01-03"), food("2026-01-03", "Test Salad")])


def catalog(store) -> dict[str, str]:
    return {row["food_name"]: row["state"] for row in index_rows(store)["food_catalog"]}


def food_states(store) -> dict[str, str]:
    return {row["source_key"]: row["state"] for row in index_rows(store)["food_files"]}


def test_the_catalog_in_any_order_equals_a_rebuild(store, clock):
    """The database has no event of its own: every writer uploads it right before the mappings."""
    store_config(store)
    found = []
    for order in itertools.permutations(("macrofactor/a.xlsx", "custom_foods.yaml", "food_mappings.yaml")):
        for prefix in ("macrofactor/", "exports/", "index/", *FOOD):
            for name in store.list_keys(prefix):
                store._client.delete_object(Bucket="omni-pilot-data", Key=name)
        for name in order:
            if name == "food_mappings.yaml":
                upload(store, "food_db.json", FOOD["food_db.json"])
            upload(store, name, {**FOOD, "macrofactor/a.xlsx": FOOD_EXPORT}[name])
            deliver(store)
        run({"command": "check"}, store, Topic(FakeSns(), "arn"), clock.now)
        rows = index_rows(store)
        assert run({"command": "rebuild"}, store) == {"workouts": 0, "exports": 1, "failed": {}}
        assert index_rows(store) == rows
        found.append([rows[name] for name in ("food_files", "food_catalog", "recipe_ingredients")])
    assert catalog(store) == {"Test Porridge": "usda", "Test Salad": "recipe"}
    assert set(food_states(store).values()) == {"ok"}
    assert len(found) == 6 and all(rows == found[0] for rows in found)


def test_no_food_file_is_written(store, clock):
    share(store, FOOD_EXPORT)
    for name in reversed(FOOD_FILES):
        upload(store, name, FOOD[name])
        deliver(store)
    run({"command": "check"}, store, Topic(FakeSns(), "arn"), clock.now)
    run({"command": "rebuild"}, store)
    assert catalog(store) == {"Test Porridge": "usda", "Test Salad": "recipe"}
    assert {name: versions(store, name) for name in FOOD_FILES} == dict.fromkeys(FOOD_FILES, 1)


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


class Clock:
    """The time for both functions: noon on Tue 6 Jan 2026, until a test moves it on."""

    now = datetime(2026, 1, 6, 12, tzinfo=UTC)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def new_server(store, ssm, tmp_path, keep_running, clock):
    """new_server(name, …) starts a server with these options and returns its `ask`.

    ask(tool, …) → the answer over HTTP. With is_error=True it has to be an error.
    """
    ssm.put_parameter(Name=f"{TOKEN_PATH}/claude", Value=fingerprint("GOOD"), Type="SecureString")

    def started(name: str, **options):
        server = keep_running(start(store, Tokens(ssm), "mcp.example.com", folder=tmp_path / name,
                                    now=lambda: clock.now, **options))

        def answer(tool: str, *, is_error: bool = False, **arguments) -> str:
            status, body = call(server, tool, arguments, token="GOOD", version="2026-07-28")
            assert (status, body["result"]["isError"]) == (200, is_error), body
            return body["result"]["content"][0]["text"]

        return answer

    return started


@pytest.fixture
def ask(new_server):
    """`ask` of a server as it runs today, without get_micronutrients."""
    return new_server("server")


@pytest.fixture
def ask_micronutrients(new_server):
    """`ask` of a server with get_micronutrients, which is the tool it asks unless told otherwise."""
    ask = new_server("switched-on", micronutrients=True)
    return lambda tool="get_micronutrients", **arguments: ask(tool, **arguments)


def nine_answers(ask) -> list[str]:
    """The answers of all tools but get_micronutrients, for the workouts of `watch_the_day`."""
    return [
        ask("get_workout"), ask("list_workouts"), ask("get_workout_series", workout_id=sample_run()["workout"]["id"]),
        ask("get_nutrition"), ask("list_meals"), ask("get_fitness_trend"), ask("get_strength_progress"),
        ask("get_exercise_history", exercise="Test Squat"), ask("get_training_summary")]


def watch_the_day(store) -> None:
    """A run with a heart rate series and a strength workout, both on Mon 5 Jan 2026."""
    curve = {"heartRate": {"fields": ["t", "value"], "data": [[t, 140] for t in range(1200)]}}
    arrive(store, ("workouts/run.json", sample_run(series=curve)), ("workouts/lift.json", lift("LIFT")))


def test_a_workout_and_an_export_of_the_day_give_one_entry(store, ask):
    arrive(store, ("workouts/2026-01-05/a.json", lift("LIFT")))
    alone = ask("get_workout")
    assert "Average heart rate: 128 bpm" in alone
    assert "Sets, reps and load are missing: no MacroFactor export for this day yet." in alone
    assert "| no export yet | LIFT" in ask("list_workouts")

    share(store, export_file([quick_day("2026-01-05", 2000)],
                             sessions=[strength_set("2026-01-05", "Test Row", 20, 10)]))
    both = ask("get_workout")
    assert "Average heart rate: 128 bpm" in both and "Test Row | 20 × 10 @2" in both and "missing" not in both
    listed = ask("list_workouts")
    assert listed.startswith("1 workout from ") and "Strength training: Lower A" in listed and "Note" not in listed


def test_any_order_gives_the_same_strength_answers(store, ask):
    older = export_file([quick_day("2026-01-03")], made="2026-01-03T12:00:00", sessions=[
        strength_set("2026-01-02", "Old Test Row", 20, 10), strength_set("2026-01-02", "Test Dip", None, 8)],
        sheets=muscle_sheets(("2026-01-02", {"Lats": 2})))
    newer = export_file([quick_day("2026-01-05")], made="2026-01-05T12:00:00", sessions=[
        strength_set("2026-01-02", "Old Test Row", 20, 10, workout="New Program (Pull)"),
        strength_set("2026-01-05", "Test Row", 22.5, 9)])
    files = {
        "workouts/a.json": watch_file(lift("A", "2026-01-02T09:00:00+01:00")),
        "workouts/b.json": watch_file(lift("B", "2026-01-05T09:00:00+01:00")),
        "macrofactor/older.xlsx": older, "macrofactor/newer.xlsx": newer,
        "exercise_aliases.yaml": b"Test Row: [Old Test Row]",
    }

    def answers() -> list[str]:
        return [ask("get_workout"), ask("list_workouts"), ask("get_strength_progress"),
                ask("get_exercise_history", exercise="test row"), ask("get_training_summary")]

    found = []
    for order in itertools.islice(itertools.permutations(files), 0, None, 11):
        for name in store.list_keys(""):
            store._client.delete_object(Bucket="omni-pilot-data", Key=name)
        for name in order:
            upload(store, name, files[name])
            deliver(store)
        found.append(answers())
    assert len(found) == 11
    run({"command": "rebuild"}, store)
    assert all(texts == answers() for texts in found)
    workout, _, progress, history, summary = found[0]
    assert "Fri 2 Jan 2026: 20 × 10 @2" in workout and "+2.5 kg, −1 rep" in workout
    assert "22.5 × 9 @2 (30.8 kg)" in progress and "Test Dip" in progress
    assert "Also logged as: Old Test Row." in history and "Lats" in summary


def test_a_strength_only_export_updates_strength_and_leaves_nutrition_alone(store, ask):
    arrive(store, ("workouts/a.json", lift("LIFT")))
    share(store, OLDER_EXPORT)
    before = ask("get_nutrition", start_date="2026-01-02", end_date="2026-01-04")
    assert "missing: no MacroFactor export for this day yet" in ask("get_workout")
    share(store, STRENGTH_ONLY)
    after = ask("get_nutrition", start_date="2026-01-02", end_date="2026-01-04")
    assert after.rpartition("\n\n")[0] == before.rpartition("\n\n")[0]
    assert "Test Squat | 50 × 8 @2" in ask("get_workout")


@pytest.fixture
def check(store, clock):
    """check() runs the Ingest Check and returns the emails it sent so far. With `lookups`, the switch is on.

    The bucket has valid supplements.yaml and reference_ranges.yaml, which arrive with the first `deliver` or check.
    """
    store_config(store)
    sns = FakeSns()

    def run_check(lookups: Lookups | None = None) -> list[dict]:
        run({"command": "check"}, store, Topic(sns, "arn"), clock.now, lookups)
        return sns.sent

    return run_check


# Every day since November, so that no nutrition is missing.
TWO_MONTHS = export_file([quick_day(f"{date(2025, 11, 1) + timedelta(days=n)}", 2000) for n in range(67)],
                         made="2026-01-06T11:00:00")


def test_a_broken_file_is_emailed_once_and_named_only_where_it_matters(store, monkeypatch, clock, ask, check):
    share(store, TWO_MONTHS)
    arrive(store, ("workouts/a.json", sample_run()),
           ("workouts/b.json", simple_document("DECEMBER", start="2025-12-10T07:00:00+01:00")))
    upload(store, "workouts/broken.json", b"broken")
    deliver(store)
    [unreadable] = store.list_keys("archive/unreadable/")
    uploaded(store, monkeypatch, {unreadable: datetime(2026, 1, 5, 9, tzinfo=UTC)})

    [email] = check()
    assert email["Subject"] == "Omni Pilot: 1 new problem"
    assert "A Watch Workout uploaded on Mon 5 Jan 2026 can't be read." in email["Message"]
    clock.now += timedelta(days=1)
    assert len(check()) == 1

    line = "\nOpen problem: a Watch Workout uploaded on Mon 5 Jan 2026 can't be read, so it may be missing here.\nData"
    assert line in ask("get_workout", date="2026-01-05")
    assert "Open problem" not in ask("get_nutrition", start_date="2026-01-05", end_date="2026-01-05")
    assert "Open problem" not in ask("list_workouts", start_date="2025-12-01", end_date="2025-12-31")
    clock.now += timedelta(days=3)  # no check has run since
    assert "Open problem" not in ask("get_workout", date="2026-01-05")


def test_a_file_whose_event_got_lost_is_picked_up(store, ask, check):
    share(store, TWO_MONTHS)
    upload(store, "workouts/a.json", watch_file(sample_run()))
    assert check() == []
    assert "Average heart rate: 150 bpm" in ask("get_workout")
    before = versions(store, INDEX)
    deliver(store)  # the event of the upload after all, and those of the check's own copies
    assert versions(store, INDEX) == before


def test_a_strength_only_export_causes_no_email(store, ask, check):
    share(store, TWO_MONTHS, STRENGTH_ONLY)
    arrive(store, ("workouts/a.json", lift("LIFT")))
    assert check() == []
    answer = ask("get_workout")
    assert "Test Squat | 50 × 8 @2" in answer and "Open problem" not in answer


def config_states(store) -> dict[str, str]:
    return {row["source_key"]: row["state"] for row in index_rows(store)["config_files"]}


def test_config_files_arrive_change_break_and_disappear(store, ask, check, clock):
    share(store, TWO_MONTHS)
    watch_the_day(store)
    assert config_states(store) == {"supplements.yaml": "ok", "reference_ranges.yaml": "ok"}
    assert check() == []

    clock.now += timedelta(days=1)  # Wed 7 Jan
    upload(store, "supplements.yaml", b"zinc_mg: 7.5")  # its event gets lost
    assert check() == []
    [supplements] = [row for row in index_rows(store)["config_files"] if row["source_key"] == "supplements.yaml"]
    assert json.loads(supplements["content_json"]) == {"zinc_mg": 7.5}
    deliver(store)

    clock.now += timedelta(days=1)  # Thu 8 Jan
    upload(store, "supplements.yaml", b"zinc_mg: 7.5\nSECRET: 1")
    with pytest.raises(IngestError):
        deliver(store)
    assert config_states(store) == {"supplements.yaml": "invalid", "reference_ranges.yaml": "ok"}
    share(store, export_file([quick_day("2026-01-07", 2100, trend=80)], [food("2026-01-07")],
                             [strength_set("2026-01-05")], made="2026-01-08T11:00:00"))
    arrive(store, ("workouts/next.json", simple_document("NEXT", start="2026-01-08T07:00:00+01:00")))
    assert calories(store)["2026-01-07"] == 2100
    [email] = check()
    assert email["Subject"] == "Omni Pilot: 1 new problem"
    assert "supplements.yaml can't be used: line 2: unknown nutrient.\n" in email["Message"]
    assert "Run `make edit-config NAME=supplements` in the omni-pilot repo." in email["Message"]
    status = store.get("index/status.json").body.decode()
    assert "config_file:supplements.yaml" in status
    assert "SECRET" not in email["Message"] + status
    assert [text for text in nine_answers(ask) if "Open problem" in text or "supplements" in text] == []

    clock.now += timedelta(days=1)  # Fri 9 Jan
    assert len(check()) == 1
    clock.now += timedelta(days=6)  # Thu 15 Jan
    arrive(store, ("workouts/later.json", simple_document("LATER", start="2026-01-15T07:00:00+01:00")))
    assert [sent["Subject"] for sent in check()[1:]] == ["Omni Pilot: 1 problem still open"]

    clock.now += timedelta(days=1)  # Fri 16 Jan
    upload(store, "supplements.yaml", b"{}")
    deliver(store)
    assert config_states(store) == {"supplements.yaml": "ok", "reference_ranges.yaml": "ok"}
    assert len(check()) == 2
    assert json.loads(store.get("index/status.json").body)["problems"] == []

    clock.now += timedelta(days=1)  # Sat 17 Jan
    store._client.delete_object(Bucket="omni-pilot-data", Key="supplements.yaml")
    assert "supplements.yaml is missing in S3.\n" in check()[-1]["Message"]
    assert len(check()) == 3
    assert config_states(store) == {"supplements.yaml": "missing", "reference_ranges.yaml": "ok"}


@pytest.mark.parametrize("body", [b"SECRET: 1", b'"\\ud800": {foods: [A], ingredients: [{fdc_id: 1, amount: 1}]}'])
def test_with_the_switch_off_a_broken_food_file_is_no_problem_of_the_email(store, clock, check, body):
    share(store, TWO_MONTHS, FOOD_EXPORT)
    arrive(store, ("workouts/a.json", sample_run()))
    for name, content in {**FOOD, "custom_foods.yaml": body}.items():
        upload(store, name, content)
    with pytest.raises(IngestError):
        deliver(store)
    assert food_states(store)["custom_foods.yaml"] == "invalid"
    for _ in range(2):
        assert check() == []
        assert json.loads(store.get("index/status.json").body)["problems"] == []
        clock.now += timedelta(days=1)


# From the food files to the answer of get_micronutrients: 250 g of each food on Mon 5 Jan 2026, so 10 mg per 100 g are
# 25 mg a day.


def vitamin_c(mg: float) -> dict:
    return {"nutrients": {"vitamin_c_mg": mg}}


OATS = {"Test Porridge": {"text": "oats", **vitamin_c(10)}, "Test Salad": {"text": "salad"}}
PEPPERS = {11: vitamin_c(20)}  # in the database, but in no recipe yet
SALAD = {"SECRET salad": {"foods": ["Test Salad"], "ingredients": {11: 1}}}
BROKEN_RECIPES = b"SECRET salad:\n  foods: [Test Salad]\n"


def eaten(*names: str, sets: tuple[dict, ...] = (), made: str = "2026-01-06T09:00:00") -> bytes:
    """An export with one serving of each food on Mon 5 Jan 2026."""
    return export_file([quick_day("2026-01-05", 2000, trend=80)], [food("2026-01-05", name) for name in names], sets,
                       made=made)


def arrive_foods(store, foods: dict, recipes: dict | None = None, lookups: Lookups | None = None) -> None:
    """The food files as a device pushes them: the database first, and only the files that changed."""
    for name, body in reversed(food_files(foods, recipes, PEPPERS).items()):
        held = store.get(name)
        if held is None or held.body != body:
            upload(store, name, body)
            deliver(store, lookups)


def shown(answer: str, nutrient: str = "Vitamin C") -> list[str]:
    """Amount, target, share and status of a nutrient."""
    [line] = [line for line in answer.splitlines() if line.startswith(f"{nutrient} ") and "|" in line]
    return [cell.strip() for cell in line.split("|")][1:5]


def not_counted(answer: str) -> str | None:
    """The foods that the first period doesn't count, None when it has all."""
    return next((line for line in answer.splitlines() if line.startswith("Not counted: ")), None)


def test_from_the_food_files_to_the_answer(store, ask_micronutrients):
    store_config(store)
    share(store, eaten("Test Porridge", "Test Salad"))
    assert "Mon 5 Jan 2026 (none of its foods could be counted)" in ask_micronutrients(is_error=True)

    arrive_foods(store, OATS)
    answer = ask_micronutrients()
    assert shown(answer) == ["at least 25 mg (USDA data: 50%)", "110 mg", "22%", "far below target"]
    assert not_counted(answer) == "Not counted: Test Salad (lookup failed), 50% of the food by weight."

    # From here on without an export: each of the user's changes is in the next answer.
    arrive_foods(store, OATS, SALAD)
    answer = ask_micronutrients()
    assert shown(answer) == ["75 mg", "110 mg", "68%", "below target"]
    assert not_counted(answer) is None
    day = {"start_date": "2026-01-05", "end_date": "2026-01-05"}
    answer = ask_micronutrients(nutrients=["vitamin c"], **day)
    assert answer.startswith("1 nutrient from food and supplements, per day, on Mon 5 Jan 2026.\n")
    assert shown(answer) == ["75 mg", "110 mg", "68%", "too few days"]
    assert "Vitamin C: most from Test Salad 67%, Test Porridge 33%." in answer.splitlines()
    assert shown(ask_micronutrients(**day)) == shown(answer)

    arrive_foods(store, {**OATS, "Test Porridge": {"text": "oat bran", **vitamin_c(18)}}, SALAD)
    assert shown(ask_micronutrients()) == ["95 mg", "110 mg", "86%", "below target"]

    ranges = VALID_CONFIG["reference_ranges.yaml"]
    assert ranges.count(b"rda: 110\n") == 1
    upload(store, "reference_ranges.yaml", ranges.replace(b"rda: 110\n", b"rda: 95\n"))
    deliver(store)
    assert shown(ask_micronutrients()) == ["95 mg", "95 mg", "100%", "ok"]
    assert len(store.list_keys("exports/")) == 1


def test_a_new_food_is_named_as_not_counted(store, ask_micronutrients, check, clock):
    share(store, eaten("Test Porridge"))
    arrive_foods(store, OATS)
    before = ask_micronutrients()
    assert (shown(before)[0], not_counted(before)) == ("25 mg", None)

    share(store, eaten("Test Porridge", "Test Cake", made="2026-01-06T10:00:00"))
    named = ask_micronutrients()
    assert not_counted(named) == "Not counted: Test Cake (not translated), 50% of the food by weight."
    assert shown(named)[0] == "at least 25 mg (USDA data: 50%)"

    # The database alone has no event. The next check picks it up.
    upload(store, "food_db.json", food_files({**OATS, "Test Cake": {"text": "cake", **vitamin_c(2)}})["food_db.json"])
    deliver(store)
    assert ask_micronutrients() == named
    check()
    after = ask_micronutrients()
    assert (shown(after)[0], not_counted(after)) == ("30 mg", None)


def test_a_broken_recipe_file_changes_no_answer(store, ask_micronutrients):
    store_config(store)
    watch_the_day(store)
    share(store, eaten("Test Porridge", "Test Salad", sets=(strength_set("2026-01-05"),)))
    arrive_foods(store, OATS, SALAD)
    answer, others = ask_micronutrients(), nine_answers(ask_micronutrients)
    assert shown(answer)[0] == "75 mg"

    upload(store, "custom_foods.yaml", BROKEN_RECIPES)
    with pytest.raises(IngestError):
        deliver(store)
    assert food_states(store)["custom_foods.yaml"] == "invalid"
    assert (ask_micronutrients(), nine_answers(ask_micronutrients)) == (answer, others)

    reason = "custom_foods.yaml: recipe 1 isn't valid"
    assert run({"command": "rebuild"}, store) == {"workouts": 2, "exports": 1, "failed": {"custom_foods.yaml": reason}}
    error = ask_micronutrients(is_error=True)
    assert error.startswith(f"The foods can't be looked at until a file is fixed: {reason}.\nData has arrived up to: ")
    assert "SECRET" not in error
    assert nine_answers(ask_micronutrients) == others

    arrive_foods(store, OATS, SALAD)
    assert (ask_micronutrients(), nine_answers(ask_micronutrients)) == (answer, others)


def test_the_nine_other_tools_do_not_change(store, ask, ask_micronutrients):
    store_config(store)
    watch_the_day(store)
    share(store, eaten("Test Porridge", "Test Salad", sets=(strength_set("2026-01-05"),)))
    before = nine_answers(ask)
    assert nine_answers(ask_micronutrients) == before
    arrive_foods(store, OATS, SALAD)
    assert nine_answers(ask) == nine_answers(ask_micronutrients) == before
    assert shown(ask_micronutrients())[0] == "75 mg"
    assert ask("get_micronutrients", is_error=True) == "Unknown tool."


def test_nothing_is_looked_up(store, ask_micronutrients, check, monkeypatch):
    """Neither by a run nor by a question, although no food but one has nutrients. moto answers without a connection."""
    request, connect = (Mock(side_effect=AssertionError("a request")) for _ in range(2))
    monkeypatch.setattr(requests.Session, "request", request)
    monkeypatch.setattr(socket.socket, "connect", connect)
    foods = {**OATS, "Test Shake": {"text": "shake", "not_found": True}, "Water": {"text": "skip"}}
    unknown = {"stew": {"foods": ["Test Stew"], "ingredients": {99: 1}}}
    share(store, eaten(*foods, "Test Cake", "Test Stew"))
    arrive_foods(store, foods, unknown)
    check()
    run({"command": "rebuild"}, store)
    assert not_counted(ask_micronutrients()) == (
        "Not counted: Test Salad (lookup failed), Test Stew (lookup failed), Test Cake (not translated), "
        "Test Shake (not in USDA), 80% of the food by weight.")
    assert (request.mock_calls, connect.mock_calls) == ([], [])


# With the switch on: `lookups` answers from the fakes of USDA and Gemini.


@pytest.fixture
def usda_foods(services):
    """What both services know about two foods, one with 10 mg of vitamin C per 100 g and one with 20."""
    services.texts = {"Test Beans": "beans, raw", "Test Corn": "corn, raw"}
    services.foods = {501: usda_food("Beans, raw", vitamin_c_mg=10), 502: usda_food("Corn, raw", vitamin_c_mg=20),
                      503: usda_food("Maize, raw", vitamin_c_mg=30)}


def matches(store) -> dict[str, dict]:
    return read_food_files({FOOD_DB_KEY: store.get(FOOD_DB_KEY).body}).matches


def event_of(store, *keys: str) -> dict:
    """The event for the files as they are now, as AWS sends it again after a failed run."""
    listed = store._client.list_object_versions(Bucket="omni-pilot-data")["Versions"]
    latest = {version["Key"]: version["VersionId"] for version in listed if version["IsLatest"]}
    return s3_event(*((key, latest[key]) for key in keys))


def test_a_shared_export_is_enough(store, lookups, services, usda_foods, ask_micronutrients):
    store_config(store)
    share(store, eaten("Test Beans"), lookups=lookups)
    answer = ask_micronutrients()
    assert not_counted(answer) is None and shown(answer)[0] == "25 mg"

    services.requests.clear()
    share(store, eaten("Test Beans", "Test Corn", made="2026-01-06T10:00:00"), lookups=lookups)
    answer = ask_micronutrients()
    assert not_counted(answer) is None and shown(answer)[0] == "75 mg"
    assert services.requests == [("gemini", ["Test Corn"]), ("search", "corn, raw"), ("search", "corn")]


@pytest.mark.parametrize(("service", "status", "state"), [
    ("usda", "timeout", "lookup_failed"), ("gemini", "timeout", "untranslated"), ("gemini", 500, "untranslated")])
def test_calories_arrive_during_an_outage_and_the_retry_completes_the_figures(
        store, lookups, services, usda_foods, ask_micronutrients, service, status, state):
    """So do the sets of a Strength Session."""
    store_config(store)
    setattr(services, service, status)
    with pytest.raises(IngestError, match="lookups failed"):
        share(store, eaten("Test Beans", sets=(strength_set("2026-01-05", "Test Row", 20, 10),)), lookups=lookups)
    assert calories(store) == {"2026-01-05": 2000}
    [one] = index_rows(store)["strength_sets"]
    assert (one["exercise"], one["weight_kg"], one["reps"]) == ("Test Row", 20, 10)
    assert catalog(store) == {"Test Beans": state}

    [export] = store.list_keys("exports/")
    event = event_of(store, export)
    with pytest.raises(IngestError, match="lookups failed"):
        run(event, store, lookups=lookups)
    setattr(services, service, 200)
    assert run(event, store, lookups=lookups) == {"processed": 1}  # the export itself is "unchanged"
    assert catalog(store) == {"Test Beans": "usda"}
    assert shown(ask_micronutrients())[0] == "25 mg"


def test_a_limit_keeps_what_worked(store, lookups, services, usda_foods):
    services.statuses["corn, raw"] = 429
    with pytest.raises(IngestError, match="lookups failed"):
        share(store, eaten("Test Beans", "Test Corn"), lookups=lookups)
    assert calories(store) == {"2026-01-05": 2000}
    assert catalog(store) == {"Test Beans": "usda", "Test Corn": "lookup_failed"}

    services.statuses.clear()
    services.requests.clear()
    run(event_of(store, *store.list_keys("exports/")), store, lookups=lookups)
    assert catalog(store) == {"Test Beans": "usda", "Test Corn": "usda"}
    assert services.requests == [("search", "corn, raw"), ("search", "corn")]


@pytest.fixture
def morning(store, clock, check, lookups):
    """morning() runs the next day's check with the switch on, and returns the emails it sent. Only foods can be a
    problem."""
    share(store, TWO_MONTHS)
    watch_the_day(store)
    arrive(store, *((f"workouts/{day}.json", simple_document(f"ON-{day}", start=f"2026-01-{day}T07:00:00+01:00"))
                    for day in (10, 14, 18)))

    seen: list[str] = []

    def run_check() -> list[str]:
        clock.now += timedelta(days=1)
        new = [email["Message"] for email in check(lookups)][len(seen):]
        seen.extend(new)
        return new

    return run_check


def test_a_broken_recipe_file_is_emailed_until_it_is_corrected(store, lookups, services, usda_foods, morning,
                                                               ask_micronutrients):
    services.texts["Test Salad"] = "salad"  # not in USDA
    share(store, eaten("Test Beans", "Test Salad"), lookups=lookups)
    upload(store, "custom_foods.yaml", BROKEN_RECIPES)
    [email] = morning()
    assert email.startswith("NEW\n\ncustom_foods.yaml can't be used: recipe 1 isn't valid.\n")
    assert "`make push`" in email
    assert ("\nOpen problem: custom_foods.yaml can't be used, so changes to foods don't count yet.\n"
            in ask_micronutrients())
    assert [len(morning()) for _ in range(7)] == [0] * 6 + [1]

    upload(store, "custom_foods.yaml", food_files({}, {"SECRET salad": {
        "foods": ["Test Salad"], "ingredients": {502: 1}}})["custom_foods.yaml"])
    assert morning() == []
    assert json.loads(store.get("index/status.json").body)["problems"] == []
    assert shown(ask_micronutrients())[0] == "75 mg"


def test_a_missing_id_in_a_recipe_that_was_never_logged(store, lookups, services, usda_foods, morning,
                                                        ask_micronutrients):
    """It is in the email, but in no answer."""
    share(store, eaten("Test Beans"), lookups=lookups)
    upload(store, "custom_foods.yaml", food_files({}, {"SECRET stew": {
        "foods": ["Test Stew"], "ingredients": {7777: 1}}})["custom_foods.yaml"])
    [email] = morning()
    assert "Recipe 1 in custom_foods.yaml uses a USDA food that no longer exists.\n" in email
    answer = ask_micronutrients()
    assert shown(answer)[0] == "25 mg" and "Open problem" not in answer
    assert "7777" not in email and "SECRET" not in email


@pytest.mark.parametrize(("cause", "mornings", "email_text", "note"), [
    ("missing ID", 1, "Recipe 1 in custom_foods.yaml uses a USDA food that no longer exists.",
     "a recipe uses a USDA food that no longer exists, so its foods aren't counted"),
    ("outage", 3, "1 food still can't be looked up or translated after 3 mornings or more.",
     "1 food still can't be looked up, so it isn't counted"),
    ("crash", 3, "The food lookups haven't worked for 3 mornings: ClientError AccessDenied.",
     "the food lookups don't work at the moment, so new foods aren't counted"),
])
def test_a_food_problem_is_emailed_weekly_and_named_in_answers(
        store, services, usda_foods, morning, ask_micronutrients, monkeypatch, cause, mornings, email_text, note):
    recipe = {"SECRET salad": {"foods": ["Test Corn"], "ingredients": {7777: 1}}} if cause == "missing ID" else None
    arrive_foods(store, OATS, recipe)
    share(store, eaten("Test Porridge", "Test Corn", sets=(strength_set("2026-01-05"),)))
    services.usda = "timeout" if cause == "outage" else 200
    if cause == "crash":
        monkeypatch.setattr(Lookups, "keys", Mock(side_effect=s3_error("AccessDenied")))

    *quiet, [email] = [morning() for _ in range(mornings)]
    assert quiet == [[]] * (mornings - 1)
    assert email.startswith(f"NEW\n\n{email_text}\n")
    assert f"\nOpen problem: {note}.\nData has arrived" in ask_micronutrients()
    assert [text for text in nine_answers(ask_micronutrients) if "Open problem" in text] == []
    *quiet, [reminder] = [morning() for _ in range(7)]
    assert quiet == [[]] * 6 and reminder.startswith("STILL OPEN\n\n")
    assert "SECRET" not in email + reminder and "Test Corn" not in email + reminder


def test_a_problem_solved_after_the_check_is_not_named(store, lookups, services, usda_foods, morning,
                                                       ask_micronutrients):
    services.gemini = "wrong key"
    with pytest.raises(IngestError):
        share(store, eaten("Test Beans", "Test Porridge", sets=(strength_set("2026-01-05"),)), lookups=lookups)
    upload(store, FOOD_DB_KEY, food_files(OATS)[FOOD_DB_KEY])
    [email] = morning()
    assert "Gemini rejects the API key, so new foods can't be translated.\n" in email
    line = "\nOpen problem: Gemini rejects the API key, so new foods aren't counted.\nData has arrived"
    assert line in ask_micronutrients()
    assert [text for text in nine_answers(ask_micronutrients) if "Open problem" in text] == []

    services.gemini = 200
    share(store, eaten("Test Beans", "Test Porridge", made="2026-01-06T10:00:00"), lookups=lookups)
    assert "Open problem" not in ask_micronutrients()
    assert "api_key:gemini" in store.get("index/status.json").body.decode()


def test_a_changed_recipe_or_text_needs_no_export(store, lookups, services, usda_foods, ask_micronutrients):
    store_config(store)
    services.texts["Test Salad"] = "salad"  # not in USDA
    share(store, eaten("Test Beans", "Test Salad"), lookups=lookups)
    assert not_counted(ask_micronutrients()) == "Not counted: Test Salad (not in USDA), 50% of the food by weight."

    recipe = {"SECRET salad": {"foods": ["Test Salad"], "ingredients": {502: 1}}}
    upload(store, "custom_foods.yaml", food_files({}, recipe)["custom_foods.yaml"])
    deliver(store, lookups)
    answer = ask_micronutrients()
    assert not_counted(answer) is None and shown(answer)[0] == "75 mg"

    # As `make update-mapping` does it: the new text goes into both files, and the match to the old one goes away.
    whole = json.loads(store.get(FOOD_DB_KEY).body)
    whole["_default"] = {row: entry for row, entry in whole["_default"].items()
                         if entry["original_name"] != "Test Beans"}
    [text] = [entry for entry in whole["translations"].values() if entry["german"] == "Test Beans"]
    text["english"] = "maize, raw"
    upload(store, FOOD_DB_KEY, json.dumps(whole).encode())
    upload(store, MAPPINGS_KEY, store.get(MAPPINGS_KEY).body.replace(b"beans, raw", b"maize, raw"))
    deliver(store, lookups)
    assert matches(store)["Test Beans"]["usda_fdc_id"] == 503
    assert shown(ask_micronutrients())[0] == "125 mg"
    assert len(store.list_keys("exports/")) == 1


def test_the_functions_own_write_starts_no_lookup(store, lookups, services, usda_foods, capsys):
    share(store, eaten("Test Beans"), lookups=lookups)
    assert versions(store, MAPPINGS_KEY) == 1
    assert services.requests == [("gemini", ["Test Beans"]), ("search", "beans, raw"), ("search", "bean")]
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [line["job"] for line in lines if line.get("key") == MAPPINGS_KEY] == ["index"]
    assert [line["job"] for line in lines].count("lookup") == 1


def test_the_retry_of_a_persons_change_after_an_own_write(store, lookups, services, usda_foods):
    """The file has the person's text for one food. The other one gets its text from the function, which writes the
    file again, and only that food's match works."""
    share(store, eaten("Test Beans", "Test Corn"))
    services.statuses["corn, raw"] = 500
    store.put(MAPPINGS_KEY, food_files({"Test Corn": {"text": "corn, raw"}})[MAPPINGS_KEY])
    event = event_of(store, MAPPINGS_KEY)
    with pytest.raises(IngestError, match="lookups failed"):
        run(event, store, lookups=lookups)
    assert catalog(store) == {"Test Beans": "usda", "Test Corn": "lookup_failed"}
    own = event_of(store, MAPPINGS_KEY)
    assert own != event

    services.requests.clear()
    assert run(own, store, lookups=lookups) == {"processed": 1}
    assert services.requests == []
    services.statuses.clear()
    assert run(event, store, lookups=lookups) == {"processed": 1}
    assert services.requests == [("search", "corn, raw"), ("search", "corn")]
    assert catalog(store) == {"Test Beans": "usda", "Test Corn": "usda"}


def test_a_person_approves_a_match_while_the_function_looks_up(store, lookups, services, usda_foods):
    """Neither the approval nor what the function found is lost."""
    corn = {"text": "corn, raw", "usda_id": 77, "nutrients": {}}
    share(store, eaten("Test Beans", "Test Corn"))
    arrive_foods(store, {"Test Corn": corn})

    def approve() -> None:
        services.on_request = None
        upload(store, FOOD_DB_KEY, food_files({"Test Corn": {**corn, "reviewed_fdc_id": 77}})[FOOD_DB_KEY])

    services.on_request = approve
    run(event_of(store, *store.list_keys("exports/")), store, lookups=lookups)
    found = matches(store)
    assert (found["Test Corn"]["usda_fdc_id"], found["Test Corn"]["reviewed_fdc_id"]) == (77, 77)
    assert found["Test Beans"]["usda_fdc_id"] == 501
    assert catalog(store) == {"Test Beans": "usda", "Test Corn": "usda"}


def test_a_newer_match_version_leaves_approved_matches_alone(store, lookups, services, usda_foods, monkeypatch):
    foods = {"Test Beans": {"text": "beans, raw", "usda_id": 77, "reviewed_fdc_id": 77, "nutrients": {}},
             "Test Corn": {"text": "corn, raw", "usda_id": 78, "nutrients": {}}}
    share(store, eaten(*foods))
    arrive_foods(store, foods, lookups=lookups)
    assert services.requests == []
    approved = matches(store)["Test Beans"]

    monkeypatch.setattr("omni_pilot.enricher.MATCH_VERSION", MATCH_VERSION + 1)
    run(event_of(store, *store.list_keys("exports/")), store, lookups=lookups)
    assert services.requests == [("search", "corn, raw"), ("search", "corn")]
    assert matches(store)["Test Beans"] == approved
    assert matches(store)["Test Corn"]["usda_fdc_id"] == 502
