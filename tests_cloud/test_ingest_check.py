"""The Ingest Check as a whole: what it stores in index/status.json and when it sends an email."""
from datetime import UTC, date, datetime, timedelta

import pytest
from botocore.exceptions import ClientError

from omni_pilot_cloud.errors import IngestError
from omni_pilot_cloud.ingest_check import Topic, check
from omni_pilot_cloud.open_problems import read_status
from tests_cloud.helpers import (
    FakeSns,
    archive,
    export_file,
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
