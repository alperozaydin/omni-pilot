"""The function's entry point: which job an event starts, what is logged and when a run fails."""
import json
import traceback
from datetime import UTC, date, datetime, timedelta

import pytest
from botocore.exceptions import ClientError

from omni_pilot_cloud import handler as handler_module
from omni_pilot_cloud.errors import IngestError
from omni_pilot_cloud.handler import handler, run
from omni_pilot_cloud.ingest_check import Topic
from tests_cloud.helpers import (
    VALID_CONFIG,
    FakeSns,
    archive,
    export_file,
    food,
    food_files,
    index_rows,
    quick_day,
    s3_event,
    simple_document,
    store_config,
    store_exports,
    upload,
    watch_file,
)

GOOD_ID = "00000000-0000-4000-8000-00000000000A"
BAD_ID = "00000000-0000-4000-8000-00000000000B"
GOOD = simple_document(GOOD_ID)
BAD = simple_document(BAD_ID, durationSeconds="SECRET-VALUE")
ARCHIVED = f"archive/workouts/{GOOD_ID}.json"
BAD_KEY = f"archive/workouts/{BAD_ID}.json"


@pytest.fixture
def log(capsys):
    """Return the lines logged since the last call."""
    return lambda: [json.loads(line) for line in capsys.readouterr().out.splitlines()]


def without_duration(line: dict) -> dict:
    assert isinstance(line["duration_ms"], int)
    return {key: value for key, value in line.items() if key != "duration_ms"}


@pytest.mark.parametrize("folder", ["workouts/2026-01-05", "manual/2026-01-05", "manual"])
def test_an_upload_is_archived(store, log, folder):
    version = upload(store, f"{folder}/a.json", watch_file(GOOD))
    assert run(s3_event((f"{folder}/a.json", version)), store) == {"processed": 1}
    assert store.get(ARCHIVED).body == watch_file(GOOD)
    [line] = log()
    assert len(line.pop("content")) == 8
    assert without_duration(line) == {
        "job": "archive", "outcome": "archived", "folder": folder, "workout_id": GOOD_ID,
    }


def test_an_archived_file_is_indexed(store, log):
    run({"command": "rebuild"}, store)
    archive(store, GOOD)
    log()
    assert run(s3_event((ARCHIVED, None)), store) == {"processed": 1}
    assert len(index_rows(store)["watch_workouts"]) == 1
    assert [without_duration(line) for line in log()] == [{"job": "index", "outcome": "indexed", "key": ARCHIVED}]


def test_the_command_rebuilds(store, log):
    archive(store, GOOD, BAD)
    result = run({"command": "rebuild"}, store)
    assert (result["workouts"], result["exports"]) == (1, 0)
    assert list(result["failed"]) == [BAD_KEY]
    bad, summary = [without_duration(line) for line in log()]
    assert bad == {"job": "rebuild", "outcome": "failed", "key": BAD_KEY, "error": result["failed"][BAD_KEY]}
    assert summary == {"job": "rebuild", "outcome": "rebuilt", "workouts": 1, "exports": 0, "failed": 1}


@pytest.mark.parametrize("key", ["workouts/.check", "workouts/", "manual/2026-01-05/", "archive/workouts/", "exports/",
                                 "macrofactor/", "macrofactor/.check"])
def test_ignores_what_is_no_workout(store, log, key):
    version = upload(store, key, b"")
    assert run(s3_event((key, version)), store) == {"processed": 0}
    assert [name for name in store.list_keys("") if name != key] == []
    assert [line["outcome"] for line in log()] == ["ignored"]


def test_finds_a_key_with_special_characters(store):
    key = "manual/2026-01-05/Läufe + mehr.json"
    run(s3_event((key, upload(store, key, watch_file(GOOD)))), store)
    assert store.head(ARCHIVED) is not None


def test_one_failed_file_does_not_stop_the_others(store, log):
    objects = []
    for name in ("A", "B", "C"):
        key = f"workouts/2026-01-05/{name}.json"
        objects.append((key, upload(store, key, watch_file(simple_document(name)))))
    store._client.delete_object(Bucket="omni-pilot-data", Key=objects[1][0], VersionId=objects[1][1])
    with pytest.raises(IngestError, match="^1 of 3 files failed, see the log$"):
        run(s3_event(*objects), store)
    assert store.list_keys("archive/") == ["archive/workouts/A.json", "archive/workouts/C.json"]
    lines = log()
    assert [line["outcome"] for line in lines] == ["archived", "failed", "archived"]
    assert lines[1]["error"] == "the uploaded file no longer exists"
    assert lines[1]["at"][-1].startswith("archiver.py:")


def test_a_rebuild_started_by_a_file_fails_only_for_that_file(store, log):
    archive(store, GOOD, BAD)
    assert run(s3_event((ARCHIVED, None)), store) == {"processed": 1}
    lines = log()
    assert [(line["job"], line["outcome"]) for line in lines] == [
        ("rebuild", "failed"), ("rebuild", "rebuilt"), ("index", "rebuilt"),
    ]
    assert lines[0]["key"] == BAD_KEY

    store.put("index/health.sqlite", b"broken")
    with pytest.raises(IngestError, match="1 of 1 files failed"):
        run(s3_event((BAD_KEY, None)), store)
    assert len(index_rows(store)["watch_workouts"]) == 1
    last = log()[-1]
    assert (last["job"], last["outcome"], last["key"]) == ("index", "failed", BAD_KEY)
    assert "workout.durationSeconds" in last["error"]


@pytest.mark.parametrize("event", [
    {},
    {"command": "other"},
    {"Records": []},
    {"Records": [{"Sns": {"Message": "hello"}}]},
    s3_event(("other/x.xlsx", None)),
])
def test_an_unknown_event_fails(store, event):
    with pytest.raises(IngestError, match="^unknown event$"):
        run(event, store)


def test_a_failed_rebuild_names_the_kind_of_error(store, log, monkeypatch):
    def get(*_):
        raise ClientError({"Error": {"Code": "SlowDown", "Message": "SECRET-VALUE"}}, "GetObject")

    monkeypatch.setattr(store, "get", get)
    with pytest.raises(IngestError, match="^the rebuild failed: ClientError SlowDown$"):
        run({"command": "rebuild"}, store)
    [line] = log()
    assert (line["outcome"], line["error"]) == ("failed", "ClientError SlowDown")


def _fail_with(error: Exception):
    def fail(*_, **__):
        raise error

    return fail


def _secret(**workout) -> bytes:
    secret = {"activityType": "running", "weather": {"condition": "SECRET-VALUE"}}
    return watch_file(simple_document(GOOD_ID, **secret, **workout))


@pytest.mark.parametrize(("body", "patched", "outcomes"), [
    (_secret(), {}, ["archived", "indexed"]),
    (b'{"exportedAt": "SECRET-VALUE", "workout": {"id": "running 7.77 km"}}', {}, ["unreadable"]),
    (_secret(durationSeconds="SECRET-VALUE"), {}, ["archived", "failed"]),
    (_secret(timeZone="SECRET-VALUE", activityTypeRaw=2**80), {}, ["archived", "failed"]),
    (
        _secret(),
        {"omni_pilot_cloud.store.Store.put": ClientError({"Error": {"Code": "X", "Message": "SECRET-VALUE"}}, "Put")},
        ["failed"],
    ),
    (_secret(), {"omni_pilot_cloud.indexer.read_workout": ValueError("SECRET-VALUE")}, ["archived", "failed"]),
])
def test_logs_and_errors_hold_no_health_data(store, capsys, monkeypatch, body, patched, outcomes):
    key = "workouts/2026-01-05/2026-01-05_0700_running_7.77km.json"
    version = upload(store, key, body)
    run({"command": "rebuild"}, store)
    capsys.readouterr()
    for target, error in patched.items():
        monkeypatch.setattr(target, _fail_with(error))

    raised = []
    for event in (s3_event((key, version)), s3_event((ARCHIVED, None))):
        if event == s3_event((ARCHIVED, None)) and store.head(ARCHIVED) is None:
            continue
        try:
            run(event, store)
        except IngestError as error:
            raised.append(error)

    output = capsys.readouterr()
    assert [json.loads(line)["outcome"] for line in output.out.splitlines()] == outcomes
    assert len(raised) == outcomes.count("failed")
    assert all(error.__cause__ is None and error.__context__ is None for error in raised)
    text = output.out + output.err + "".join("".join(traceback.format_exception(error)) for error in raised)
    for private in ("running", "7.77", "SECRET-VALUE"):
        assert private not in text


def _secret_export(kcal: object = 7777) -> bytes:
    day = quick_day("2026-01-03", kcal)
    return export_file([day], [food("2026-01-03", "SECRET-VALUE", 7777)], rename={"Steps": "SECRET-VALUE"},
                       sheets={"SECRET-VALUE": [["SECRET-VALUE"]]})


@pytest.mark.parametrize(("key", "body", "outcome"), [
    (None, _secret_export(), "indexed"),
    ("exports/SECRET-VALUE.xlsx", _secret_export("SECRET-VALUE"), "failed"),
])
def test_logs_and_errors_hold_nothing_from_an_export(store, capsys, key, body, outcome):
    run({"command": "rebuild"}, store)
    if key is None:
        [key] = store_exports(store, body)
    else:
        store.put(key, body)
    capsys.readouterr()
    raised = None
    try:
        run(s3_event((key, None)), store)
    except IngestError as error:
        raised = error
    assert (raised is not None) == (outcome == "failed")
    assert raised is None or (raised.__cause__ is None and raised.__context__ is None)
    run({"command": "rebuild"}, store)
    output = capsys.readouterr()
    assert json.loads(output.out.splitlines()[0])["outcome"] == outcome
    for private in ("SECRET-VALUE", "7777"):
        assert private not in output.out + output.err + str(raised)


def test_an_export_from_the_phone_is_archived(store, log):
    body = export_file([quick_day("2026-01-03", 2000)])
    key = "macrofactor/macrofactor.xlsx"
    assert run(s3_event((key, upload(store, key, body))), store) == {"processed": 1}
    [archived] = store.list_keys("exports/")
    [line] = log()
    assert len(line.pop("content")) == 8
    assert without_duration(line) == {
        "job": "archive", "outcome": "archived", "folder": "macrofactor", "export": archived}


def test_an_export_is_indexed(store, log):
    run({"command": "rebuild"}, store)
    [key] = store_exports(store, export_file([quick_day("2026-01-03", 2000)], [food("2026-01-03")]))
    log()
    assert run(s3_event((key, None)), store) == {"processed": 1}
    assert [without_duration(line) for line in log()] == [{"job": "index", "outcome": "indexed", "key": key}]
    assert [row["calories_kcal"] for row in index_rows(store)["daily_nutrition_logs"]] == [2000]
    assert run({"command": "rebuild"}, store) == {"workouts": 0, "exports": 1, "failed": {}}
    assert without_duration(log()[-1]) == {
        "job": "rebuild", "outcome": "rebuilt", "workouts": 0, "exports": 1, "failed": 0}


def test_a_changed_export_is_logged_by_our_names_only(store, log):
    run({"command": "rebuild"}, store)
    [key] = store_exports(store, export_file(
        [quick_day("2026-01-03", 2000)], [food("2026-01-03")], rename={"Protein (g)": "SECRET-VALUE"}))
    log()
    run(s3_event((key, None)), store)
    assert [without_duration(line) for line in log()] == [{
        "job": "index", "outcome": "indexed", "key": key, "unknown_columns": 2,
        "missing_columns": ["Food Log: Protein (g)", "Quick Export: Protein (g)"],
    }]


def test_the_alias_file_is_indexed(store, log):
    run({"command": "rebuild"}, store)
    store.put("exercise_aliases.yaml", b"Test Row: [Old Test Row]")
    log()
    event = s3_event(("exercise_aliases.yaml", None))
    assert run(event, store) == {"processed": 1}
    assert [without_duration(line) for line in log()] == [
        {"job": "index", "outcome": "indexed", "key": "exercise_aliases.yaml"}]


def test_a_broken_alias_file_is_logged_without_its_names(store, capsys):
    run({"command": "rebuild"}, store)
    store.put("exercise_aliases.yaml", b"SECRET-VALUE: [secret-value]")
    with pytest.raises(IngestError) as raised:
        run(s3_event(("exercise_aliases.yaml", None)), store)
    assert run({"command": "rebuild"}, store)["failed"] == {
        "exercise_aliases.yaml": "the alias file uses a current name as an old one"}
    output = capsys.readouterr()
    assert output.out.count('"the alias file uses a current name as an old one"') == 2
    assert "secret-value" not in (output.out + output.err + str(raised.value)).casefold()


@pytest.mark.parametrize("key", ["supplements.yaml", "reference_ranges.yaml"])
def test_a_config_file_is_indexed(store, log, key):
    run({"command": "rebuild"}, store)
    store.put(key, VALID_CONFIG[key])
    log()
    assert run(s3_event((key, None)), store) == {"processed": 1}
    assert [without_duration(line) for line in log()] == [{"job": "index", "outcome": "indexed", "key": key}]


@pytest.mark.parametrize(("key", "body", "reason"), [
    ("supplements.yaml", b"iron_mg: 7777\nSECRET-VALUE: 1", "line 2: unknown nutrient"),
    ("supplements.yaml", b"iron_mg: SECRET-VALUE: 7777", "line 1: not valid YAML"),
    ("reference_ranges.yaml", b"SECRET-VALUE: 7777", "line 1: unknown entry"),
])
def test_a_broken_config_file_is_logged_without_what_is_in_it(store, capsys, key, body, reason):
    run({"command": "rebuild"}, store)
    store.put(key, body)
    capsys.readouterr()
    with pytest.raises(IngestError) as raised:
        run(s3_event((key, None)), store)
    assert raised.value.__cause__ is None and raised.value.__context__ is None
    [line] = capsys.readouterr().out.splitlines()
    assert {"job": "index", "outcome": "failed", "key": key, "error": reason}.items() <= json.loads(line).items()
    assert run({"command": "rebuild"}, store)["failed"] == {key: reason}
    output = capsys.readouterr()
    for private in ("SECRET-VALUE", "7777"):
        assert private not in line + output.out + output.err + "".join(traceback.format_exception(raised.value))


SECRET_FOOD = food_files(
    {"SECRET-VALUE": {"text": "SECRET-VALUE", "nutrients": {"iron_mg": 7777}}},
    {"SECRET-VALUE": {"foods": ["SECRET-VALUE 2"], "ingredients": {7777: 1}}}, {7777: {}})
BROKEN_RECIPE = b"SECRET-VALUE:\n  foods: [SECRET-VALUE]\n  ingredients: 7777\n"


@pytest.mark.parametrize("key", ["food_mappings.yaml", "custom_foods.yaml"])
def test_a_food_file_is_indexed(store, log, key):
    run({"command": "rebuild"}, store)
    store.put(key, SECRET_FOOD[key])
    log()
    assert run(s3_event((key, None)), store) == {"processed": 1}
    assert [without_duration(line) for line in log()] == [{"job": "index", "outcome": "indexed", "key": key}]


@pytest.mark.parametrize(("changes", "crash", "reason"), [
    ({}, None, None),
    ({"custom_foods.yaml": BROKEN_RECIPE}, None, "custom_foods.yaml: recipe 1 isn't valid"),
    ({"custom_foods.yaml": b"SECRET-VALUE: ["}, None, "custom_foods.yaml: not valid"),
    ({"food_mappings.yaml": b"SECRET-VALUE: ["}, None, "food_mappings.yaml: not valid"),
    ({"food_db.json": b'{"SECRET-VALUE": 7777}'}, None, "food_db.json: the food database has an unknown table"),
    ({"food_db.json": SECRET_FOOD["food_db.json"].replace(b"USDA SECRET", b"\\ud800 SECRET")}, None,
     "the food files have a text or number that doesn't fit the index"),
    ({}, ValueError("SECRET-VALUE 7777"), "ValueError"),
], ids=["valid", "recipe", "recipes", "mappings", "database", "no fit", "crash"])
def test_no_name_of_a_food_or_recipe_is_logged(store, capsys, monkeypatch, changes, crash, reason):
    run({"command": "rebuild"}, store)
    [export] = store_exports(store, export_file(foods=[
        food("2026-01-03", "SECRET-VALUE"), food("2026-01-03", "SECRET-VALUE 2")]))
    for key, body in {**SECRET_FOOD, **changes}.items():
        store.put(key, body)
    if crash:
        monkeypatch.setattr("omni_pilot_cloud.food_catalog._write", _fail_with(crash))
    capsys.readouterr()
    raised, sns = [], FakeSns()
    events = [s3_event((key, None)) for key in (export, "custom_foods.yaml", "food_mappings.yaml")]
    for event in (*events, {"command": "rebuild"}, CHECK):
        try:
            answer = run(event, store, Topic(sns, "arn"), NOW)
        except IngestError as error:
            raised.append(error)
        else:
            assert "SECRET-VALUE" not in str(answer)
    # A broken file fails the runs of the food files, a crash every run but the check.
    assert len(raised) == (0 if reason is None else 4 if crash else 2)
    assert all(error.__cause__ is None and error.__context__ is None for error in raised)
    output = capsys.readouterr()
    errors = {json.loads(line).get("error") for line in output.out.splitlines()} - {None}
    assert errors == ({reason} if reason else set())
    text = output.out + output.err + str(sns.sent) + store.get("index/status.json").body.decode()
    text += "".join("".join(traceback.format_exception(error)) for error in raised)
    for private in ("SECRET-VALUE", "7777"):
        assert private not in text


@pytest.mark.parametrize("name", ["exercise_aliases.yaml", "supplements.yaml", "reference_ranges.yaml",
                                  "custom_foods.yaml", "food_mappings.yaml"])
def test_a_similar_key_is_ignored(store, log, name):
    store.put(f"{name}.bak", b"SECRET-VALUE: [a]")
    assert run(s3_event((f"{name}.bak", None)), store) == {"processed": 0}
    assert store.head("index/health.sqlite") is None
    [line] = log()
    assert (line["job"], line["outcome"], len(line["key_hash"])) == ("index", "ignored", 8)


def test_an_export_with_another_name_is_logged_as_a_hash(store, log):
    run({"command": "rebuild"}, store)
    store.put("exports/SECRET-VALUE.xlsx", export_file([quick_day("2026-01-03", 2000)]))
    log()
    run(s3_event(("exports/SECRET-VALUE.xlsx", None)), store)
    [line] = log()
    assert (line["outcome"], len(line["key_hash"]), "key" in line) == ("indexed", 8, False)


@pytest.mark.parametrize("with_index", [True, False])
@pytest.mark.parametrize("body", [watch_file(GOOD), b"broken"])
def test_a_phone_file_name_in_the_archive_is_not_logged(store, capsys, with_index, body):
    """Someone copied a file straight into the archive instead of the Upload Inbox."""
    if with_index:
        run({"command": "rebuild"}, store)
    key = "archive/workouts/2026-01-05_0700_running_7.77km.json"
    store.put(key, body)
    with pytest.raises(IngestError) as raised:
        run(s3_event((key, None)), store)
    result = run({"command": "rebuild"}, store)
    output = capsys.readouterr()
    assert "running" not in output.out + output.err + str(raised.value)
    failed = [line for line in map(json.loads, output.out.splitlines()) if line["outcome"] == "failed"]
    assert len({line["key_hash"] for line in failed}) == 1
    assert list(result["failed"]) == [key]  # the command's answer isn't logged and tells the user which file it is


def test_the_entry_point_uses_the_bucket_from_its_settings(store, monkeypatch):
    monkeypatch.setenv("BUCKET", "omni-pilot-data")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-central-1")
    handler_module._store.cache_clear()
    archive(store, GOOD)
    assert handler({"command": "rebuild"}, None) == {"workouts": 1, "exports": 0, "failed": {}}
    handler_module._store.cache_clear()


NOW = datetime(2026, 1, 12, 7, tzinfo=UTC)
CHECK = {"command": "check"}


def _two_months() -> bytes:
    return export_file([quick_day(f"{date(2025, 11, 1) + timedelta(days=n)}", 2000) for n in range(80)],
                       made="2026-01-19T12:00:00")


def test_the_check(store, log):
    store_config(store)
    store_exports(store, _two_months())
    run({"command": "rebuild"}, store)
    log()
    answer = run(CHECK, store, Topic(FakeSns(), "arn"), NOW)
    assert answer == {"repaired": 0, "emailed": True, "problems": [{
        "text": "No Watch Workout has arrived yet.",
        "advice": "Nothing, if it was a rest week. Otherwise open My Workouts on the phone and check its upload.",
    }]}
    [line] = log()
    assert without_duration(line) == {
        "job": "check", "outcome": "finished", "repaired": 0, "open": {"no_workouts": 1}, "emailed": True}


def test_the_last_line_of_a_check_says_that_it_finished(store, log):
    """The alarm counts these lines."""
    store_config(store)
    archive(store, GOOD, BAD)
    run(CHECK, store, Topic(FakeSns(), "arn"), NOW)
    lines = log()
    assert [(line["job"], line["outcome"]) for line in lines] == [
        ("rebuild", "failed"), ("rebuild", "rebuilt"), ("check", "finished")]
    assert lines[-1]["open"] == {"not_indexed": 1, "no_workouts": 1, "missing_data": 1}


def test_a_failed_check(store, log):
    sns = FakeSns()
    sns.confirmed = 0
    with pytest.raises(IngestError, match="^the check failed: no email address is confirmed for the alerts$") as raised:
        run(CHECK, store, Topic(sns, "arn"), NOW)
    assert raised.value.__cause__ is None and raised.value.__context__ is None
    last = log()[-1]
    assert (last["job"], last["outcome"], last["error"]) == (
        "check", "failed", "no email address is confirmed for the alerts")
    assert last["at"][-1].startswith("ingest_check.py:")


@pytest.mark.parametrize("error", [None, ValueError("SECRET-VALUE")])
def test_a_check_logs_and_emails_nothing_from_a_file(store, capsys, error):
    phone_file = "workouts/2026-01-05/2026-01-05_0700_running_7.77km.json"
    upload(store, phone_file, _secret(durationSeconds="SECRET-VALUE"))
    upload(store, "manual/2026-01-05/running_7.77.json", b"SECRET-VALUE")
    store.put("archive/workouts/2026-01-05_0700_running_7.77km.json", b"SECRET-VALUE")
    store_exports(store, _secret_export())
    store.put("exercise_aliases.yaml", b"SECRET-VALUE: [SECRET-VALUE]")
    store.put("supplements.yaml", b"SECRET-VALUE: 7777")
    store.put("reference_ranges.yaml", b"SECRET-VALUE")
    sns = FakeSns()
    sns.error = error
    raised = None
    try:
        run(CHECK, store, Topic(sns, "arn"), NOW)
    except IngestError as failure:
        raised = failure
    assert (raised is None) == (error is None)
    output = capsys.readouterr()
    text = output.out + output.err + str(raised) + str(sns.sent) + store.get("index/status.json").body.decode()
    for private in ("running", "7.77", "7777", "SECRET-VALUE"):
        assert private not in text


def test_the_entry_point_uses_the_topic_from_its_settings(store, monkeypatch):
    sns = FakeSns()
    clients = {"s3": store._client, "sns": sns}
    monkeypatch.setattr(handler_module.boto3, "client", lambda name: clients[name])
    monkeypatch.setenv("BUCKET", "omni-pilot-data")
    monkeypatch.setenv("TOPIC_ARN", "arn:made-up")
    handler_module._store.cache_clear()
    handler_module._topic.cache_clear()
    assert handler(CHECK, None)["emailed"] is True
    assert sns.sent[0]["TopicArn"] == "arn:made-up"
    handler_module._store.cache_clear()
    handler_module._topic.cache_clear()
