"""The Ingest Check as a whole: what it stores in index/status.json and when it sends an email."""
import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

from omni_pilot_cloud import FOOD_DB_KEY, GEMINI_KEY_PARAMETER, USDA_KEY_PARAMETER
from omni_pilot_cloud.errors import IngestError
from omni_pilot_cloud.food_lookup import Lookups
from omni_pilot_cloud.ingest_check import Topic, check
from omni_pilot_cloud.open_problems import read_status
from tests_cloud.food_services import usda_food
from tests_cloud.helpers import (
    FakeSns,
    archive,
    export_file,
    food,
    food_files,
    index_rows,
    quick_day,
    refuse_puts,
    s3_error,
    simple_document,
    store_config,
    store_exports,
    upload,
)

NOW = datetime(2026, 1, 12, 7, tzinfo=UTC)
TODAY = date(2026, 1, 12)
STATUS = "index/status.json"
ARN = "arn:aws:sns:eu-central-1:123456789012:made-up"


@pytest.fixture
def sns() -> FakeSns:
    return FakeSns()


@pytest.fixture
def run(store, sns):
    """Run the check some days after the first one. The bucket has valid supplements and targets."""
    store_config(store)
    return lambda days=0: check(store, Topic(sns, ARN), NOW + timedelta(days=days))


def nutrition(store, holes: tuple[str, ...] = ()) -> None:
    """An export with every day from October to the end of January."""
    days = [f"{date(2025, 10, 1) + timedelta(days=n)}" for n in range(123)]
    store_exports(store, export_file([quick_day(day, 2000) for day in days if day not in holes],
                                     made="2026-01-31T12:00:00"))


def workout(store, day: str) -> None:
    archive(store, simple_document(f"ON-{day}", start=f"{day}T07:00:00+01:00", activityType="running"))


def status(store):
    return read_status(store.get(STATUS).body)


def test_a_healthy_bucket_gets_no_email(store, run, sns):
    nutrition(store)
    workout(store, "2026-01-11")
    checked = run()
    assert (checked.repaired, checked.problems, checked.emailed) == (4, (), False)
    assert (status(store).checked_at, status(store).problems) == (NOW, ())
    assert sns.sent == []


def test_the_first_run_on_an_empty_bucket(store, run, sns):
    checked = run()
    assert [problem.id for problem in checked.problems] == ["no_workouts", "missing_data"]
    assert index_rows(store)["watch_workouts"] == []
    assert (checked.repaired, checked.emailed) == (2, True)
    [email] = sns.sent
    assert email["TopicArn"] == ARN
    assert email["Subject"] == "Omni Pilot: 2 new problems"
    assert email["Message"].startswith("NEW\n\nNo Watch Workout has arrived yet.\n")


def test_two_runs_on_one_day_send_one_email(store, run, sns):
    nutrition(store)
    first = run()
    assert first.emailed
    [problem] = status(store).problems
    assert (problem.since, problem.emailed) == ("2026-01-12", "2026-01-12")
    assert first.problems == status(store).problems
    again = run()
    assert again.emailed is False and again.problems == (problem,)
    assert status(store).problems == (problem,)
    assert len(sns.sent) == 1


def test_a_weekly_problem_comes_again_after_7_days(store, run, sns):
    nutrition(store)
    assert [run(day).emailed for day in (0, 6, 7, 8, 14)] == [True, False, True, False, True]
    assert sns.sent[1]["Subject"] == "Omni Pilot: 1 problem still open"
    [problem] = status(store).problems
    assert (problem.since, problem.emailed) == ("2026-01-12", "2026-01-26")


def test_a_problem_that_comes_back_is_new(store, run, sns):
    nutrition(store)
    run(0)
    workout(store, "2026-01-13")
    assert run(1).problems == ()
    back = run(6)  # the workout is 5 days old, and the first email 6
    assert back.emailed
    assert [(problem.since, problem.emailed) for problem in back.problems] == [("2026-01-18", "2026-01-18")]
    assert [email["Subject"] for email in sns.sent] == ["Omni Pilot: 1 new problem"] * 2


def test_a_failed_email_is_sent_by_the_next_run(store, run, sns):
    nutrition(store)
    sns.error = s3_error("Throttling")
    with pytest.raises(ClientError):
        run()
    [problem] = status(store).problems
    assert (problem.since, problem.emailed) == ("2026-01-12", None)
    sns.error = None
    assert run(1).emailed
    [problem] = status(store).problems
    assert (problem.since, problem.emailed) == ("2026-01-12", "2026-01-13")
    assert sns.sent[0]["Subject"] == "Omni Pilot: 1 new problem"


def test_an_address_that_is_not_confirmed_counts_as_not_sent(store, run, sns):
    """SNS would accept the message anyway."""
    sns.confirmed = 0
    with pytest.raises(IngestError, match="^no email address is confirmed for the alerts$"):
        run()
    assert sns.sent == []
    assert [problem.emailed for problem in status(store).problems] == [None, None]


def test_nothing_to_send_needs_no_confirmed_address(store, run, sns):
    nutrition(store)
    workout(store, "2026-01-11")
    sns.confirmed = 0
    assert run().emailed is False


def test_a_broken_status_starts_empty(store, run, sns):
    nutrition(store)
    store.put(STATUS, b"broken")
    assert run().emailed
    assert len(sns.sent) == len(status(store).problems) == 1
    assert run().emailed is False


def test_problems_of_the_index_stay_when_it_cannot_be_built(store, run, sns, monkeypatch):
    workout(store, "2026-01-11")
    nutrition(store, holes=("2025-12-01",))
    [before] = run().problems
    assert before.id == "missing_data"
    store._client.delete_object(Bucket="omni-pilot-data", Key="index/health.sqlite")
    with monkeypatch.context() as patched:
        refuse_puts(store, patched, "index/health.sqlite")
        broken = run(1)
    assert [problem.kind for problem in broken.problems] == ["index", "missing_data"]
    assert broken.problems[1].since == before.since
    assert (broken.problems[1].text, sns.sent[1]["Subject"]) == (
        before.text, "Omni Pilot: 1 new problem, 1 still open")
    assert [problem.kind for problem in run(2).problems] == ["missing_data"]


def test_the_old_index_is_not_read_when_it_cannot_be_replaced(store, run, monkeypatch):
    """It lacks the files that are there now, so what it says would be wrong."""
    nutrition(store)
    run()
    archive(store, *(simple_document(f"W-{n}", start="2026-01-12T07:00:00+01:00") for n in range(21)))
    refuse_puts(store, monkeypatch, "index/health.sqlite")
    assert [problem.kind for problem in run(1).problems] == ["index", "no_workouts"]


def test_a_repaired_file_is_no_problem(store, run, sns):
    nutrition(store)
    upload(store, "workouts/2026-01-11/a.json", b"broken")
    workout(store, "2026-01-11")
    checked = run()
    assert [problem.kind for problem in checked.problems] == ["unreadable"]
    assert checked.repaired == 4


# With the switch on, the check looks up foods too.

BEANS, SALAD = "Test Beans", "Test Salad"
KEYS = {"usda": USDA_KEY_PARAMETER, "gemini": GEMINI_KEY_PARAMETER}


@pytest.fixture
def run_on(store, sns, lookups, services):
    """Run the check with the switch on, some days after the first one. The only problems are those with foods.

    Both services work and know the beans, which were eaten and have no match yet.
    """
    services.texts = {BEANS: "beans, raw"}
    services.foods = {501: usda_food("Beans, raw", protein=8, carbs=20)}
    store_config(store)
    nutrition(store)
    eat(store, BEANS)
    for day in ("2026-01-11", "2026-01-15", "2026-01-19"):
        workout(store, day)
    return lambda days=0, lookups=lookups: check(store, Topic(sns, ARN), NOW + timedelta(days=days), lookups)


def eat(store, *names: str) -> None:
    """The export with more foods is the later one."""
    store_exports(store, export_file(foods=[food("2026-01-05", name) for name in names],
                                     made=f"2026-01-05T{12 + len(names)}:00:00"))


def put_foods(store, *files: dict) -> None:
    for key, body in food_files(*files).items():
        store.put(key, body)


def catalog(store) -> dict[str, str]:
    return {row["food_name"]: row["state"] for row in index_rows(store)["food_catalog"]}


def refusing_ssm() -> Lookups:
    def get_parameters(**_):
        raise s3_error("AccessDenied")

    return Lookups(SimpleNamespace(get_parameters=get_parameters), "test-model")


def _remove_the_match(store, run_on) -> None:
    """As a direct change to the database, which has no event."""
    run_on()
    whole = json.loads(store.get(FOOD_DB_KEY).body)
    store.put(FOOD_DB_KEY, json.dumps({**whole, "_default": {}}).encode())


@pytest.mark.parametrize("prepare", [
    lambda store, run_on: None,
    lambda store, run_on: put_foods(store, {BEANS: {"text": "beans, raw", "not_found": True,
                                                    "last_updated": "2020-01-01"}}),
    lambda store, run_on: put_foods(store, {BEANS: {"text": "beans, raw", "macros": {}, "match_version": 0}}),
    _remove_the_match,
], ids=["new", "old not found", "outdated", "database changed"])
def test_the_check_looks_up_what_is_missing(store, run_on, sns, services, prepare):
    prepare(store, run_on)
    services.requests.clear()
    checked = run_on()
    assert ("search", "beans, raw") in services.requests
    assert catalog(store) == {BEANS: "usda"}
    assert (checked.problems, status(store).failing, sns.sent) == ((), {}, [])


@pytest.mark.parametrize("trouble", ["timeout", 500, 429, "wrong key"])
@pytest.mark.parametrize("service", ["usda", "gemini"])
def test_failed_lookups_never_fail_the_check(store, run_on, services, service, trouble):
    setattr(services, service, trouble)
    run_on()
    assert status(store).checked_at == NOW
    assert catalog(store) == {BEANS: "lookup_failed" if service == "usda" else "untranslated"}


def test_a_crash_of_the_lookups_never_fails_the_check(store, run_on):
    assert run_on(lookups=refusing_ssm()).problems == ()
    assert status(store).crashed.count == 1


@pytest.mark.parametrize("trouble", ["wrong key", "no key"])
@pytest.mark.parametrize("service", ["usda", "gemini"])
def test_a_rejected_key_is_emailed_the_first_morning_and_weekly(run_on, sns, ssm, services, service, trouble):
    if trouble == "no key":
        ssm.delete_parameter(Name=KEYS[service])
    else:
        setattr(services, service, trouble)
    assert [day for day in range(9) if run_on(day).emailed] == [0, 7]
    assert [email["Subject"] for email in sns.sent] == [
        "Omni Pilot: 1 new problem", "Omni Pilot: 1 problem still open"]
    assert "Run `make set-api-keys` in the omni-pilot repo." in sns.sent[0]["Message"]


def test_failing_foods_are_emailed_on_the_third_morning_and_weekly(run_on, sns, services):
    services.usda = 500
    assert [day for day in range(11) if run_on(day).emailed] == [2, 9]
    assert "1 food still can't be looked up or translated after 3 mornings or more." in sns.sent[0]["Message"]


def test_a_crash_is_emailed_on_the_third_morning_and_weekly(run_on, sns):
    assert [day for day in range(11) if run_on(day, lookups=refusing_ssm()).emailed] == [2, 9]
    assert "The food lookups haven't worked for 3 mornings: ClientError AccessDenied." in sns.sent[0]["Message"]


@pytest.mark.parametrize("cause", [200, "wrong key"], ids=["missing ID", "rejected key"])
def test_an_outage_causes_no_second_email(store, run_on, sns, services, cause):
    """A recipe has an ID that USDA doesn't have. While USDA is down, nobody knows whether that is still so."""
    if cause == 200:
        eat(store, BEANS, SALAD)
        put_foods(store, {}, {"salad": {"foods": [SALAD], "ingredients": {999: 1}}})
    services.usda = cause
    [reported] = run_on(0).problems
    services.usda = "timeout"
    assert [problem.id for problem in run_on(1).problems] == [reported.id]
    services.usda = cause
    assert [problem.id for problem in run_on(2).problems] == [reported.id]
    assert len(sns.sent) == 1


def test_a_flaky_usda_causes_no_email_while_an_id_is_missing(store, run_on, sns, services):
    """Only the weekly emails about the recipe come."""
    eat(store, BEANS, SALAD)
    put_foods(store, {}, {"salad": {"foods": [SALAD], "ingredients": {999: 1}}})
    emailed = []
    for day in range(12):
        services.usda = 500 if day % 2 else 200
        emailed += [day] if run_on(day).emailed else []
        assert [problem.kind for problem in status(store).problems] == ["missing_id"]
    assert emailed == [0, 7]


def test_a_failed_email_on_the_third_morning(store, run_on, sns, services):
    """Lambda runs the check again. The morning counts once, and the email still arrives."""
    services.usda = 500
    run_on(0), run_on(1)
    sns.error = s3_error("Throttling")
    with pytest.raises(ClientError):
        run_on(2)
    sns.error = None
    assert run_on(2).emailed and len(sns.sent) == 1
    assert [mornings.count for mornings in status(store).failing.values()] == [3]


def test_the_counts_stay_when_the_index_cannot_be_built(store, run_on, services, monkeypatch):
    services.gemini = "wrong key"
    put_foods(store, {SALAD: {"text": "salad, raw"}})
    services.statuses = {"salad, raw": 500}
    eat(store, BEANS, SALAD)
    run_on(0)
    before = run_on(1)
    counted = status(store)
    assert [problem.kind for problem in before.problems] == ["api_key"]
    assert [mornings.count for mornings in counted.failing.values()] == [2]

    store._client.delete_object(Bucket="omni-pilot-data", Key="index/health.sqlite")
    services.requests.clear()
    with monkeypatch.context() as patched:
        refuse_puts(store, patched, "index/health.sqlite")
        broken = run_on(2)
    assert [problem.kind for problem in broken.problems] == ["index", "api_key"]
    # The email about the index names it again.
    assert broken.problems[1:] == tuple(replace(one, emailed="2026-01-14") for one in before.problems)
    assert services.requests == []
    assert (status(store).failing, status(store).crashed) == (counted.failing, None)

    assert [problem.kind for problem in run_on(3).problems] == ["api_key", "failing_foods"]


def test_nothing_is_looked_up_when_only_an_old_index_is_left(store, run_on, services, monkeypatch):
    """The lookups could still read it, but it doesn't have what is in the archive now."""
    services.usda = 500
    run_on(0)
    counted = status(store).failing
    store._client.delete_object(Bucket="omni-pilot-data", Key="supplements.yaml")  # so the index is built again
    refuse_puts(store, monkeypatch, "index/health.sqlite")
    services.requests.clear()
    assert [problem.kind for problem in run_on(1).problems][0] == "index"
    assert store.get("index/health.sqlite") is not None
    assert (services.requests, status(store).failing) == ([], counted)


def test_the_crashes_stay_counted_when_the_index_cannot_be_built(store, run_on, monkeypatch):
    run_on(0, lookups=refusing_ssm())
    store._client.delete_object(Bucket="omni-pilot-data", Key="index/health.sqlite")
    refuse_puts(store, monkeypatch, "index/health.sqlite")
    run_on(1)
    assert status(store).crashed.count == 1


def test_the_switch_turned_off_drops_the_problems_and_counts(store, run_on, services):
    services.usda = 500
    for day in (0, 1, 2):
        run_on(day)
    assert [problem.kind for problem in status(store).problems] == ["failing_foods"]
    services.requests.clear()
    run_on(3, lookups=None)
    assert (status(store).problems, status(store).failing, services.requests) == ((), {}, [])
