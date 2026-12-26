"""Open problems in answers: which questions they affect, and the server's copy of index/status.json."""
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import NamedTuple

import pytest
from botocore.exceptions import EndpointConnectionError

from omni_pilot_cloud import INDEX_KEY, STATUS_KEY
from omni_pilot_cloud.open_problems import Affected, Data, Problem, Status, write_status
from omni_pilot_cloud.server.answer import MAX_CHARACTERS, ReadableError
from omni_pilot_cloud.server.data_age import data_age, data_age_line
from omni_pilot_cloud.server.get_exercise_history import get_exercise_history
from omni_pilot_cloud.server.get_fitness_trend import get_fitness_trend
from omni_pilot_cloud.server.get_micronutrients import get_micronutrients
from omni_pilot_cloud.server.get_nutrition import get_nutrition
from omni_pilot_cloud.server.get_strength_progress import get_strength_progress
from omni_pilot_cloud.server.get_training_summary import get_training_summary
from omni_pilot_cloud.server.get_workout import get_workout
from omni_pilot_cloud.server.get_workout_series import get_workout_series
from omni_pilot_cloud.server.index_copy import IndexCopy
from omni_pilot_cloud.server.list_meals import list_meals
from omni_pilot_cloud.server.list_workouts import list_workouts
from omni_pilot_cloud.server.open_problems_copy import OpenProblems
from tests_cloud.helpers import (
    connect,
    export_file,
    food,
    food_files,
    index_file_of,
    lift,
    quick_day,
    s3_error,
    simple_document,
    strength_set,
    watch_file,
)

TODAY = date(2026, 1, 7)  # a Wednesday
KINDS: tuple[Data, ...] = ("workouts", "nutrition", "strength", "recordings", "micronutrients")
RUN = {
    **simple_document("RUN", start="2026-01-05T07:00:00+01:00", activityType="running", durationSeconds=1200,
                      elapsedSeconds=1200, statistics={"heartRate": {"average": 140}}),
    "athlete": {"vo2Max": 42, "restingHeartRate": 50},
    "series": {"heartRate": {"fields": ["t", "value"], "data": [[t, 140] for t in range(1200)]}},
}
LIFT = lift("LIFT", "2026-01-03T09:00:00+01:00")
EXPORT = export_file(
    [quick_day(f"2026-01-0{day}", 2000, trend=80) for day in (1, 2, 3, 4)], [food("2026-01-03"), food("2026-01-04")],
    [strength_set("2026-01-03")])
FOODS = food_files({"Test Porridge": {"nutrients": {"iron_mg": 1}}})


def problem(data: Data, first: str | None, last: str | None, note: str = "a made-up note") -> Problem:
    return Problem(f"made-up:{note}", "made-up", True, "Text.", "Advice.", note, (Affected(data, first, last),))


class Case(NamedTuple):
    ask: Callable  # gets the connection and the store
    data: set[Data]
    first: str
    last: str | None  # None: no end


def tool(function, *arguments, **options) -> Callable:
    return lambda connection, store: function(connection, *arguments, **options)


WORKOUTS, STRENGTH_WORKOUTS = {"workouts", "recordings"}, {"workouts", "recordings", "strength"}
ANSWERS = {
    "workout by date": Case(tool(get_workout, date="2026-01-05"), WORKOUTS, "2026-01-05", "2026-01-05"),
    "strength workout by date": Case(
        tool(get_workout, date="2026-01-03"), STRENGTH_WORKOUTS, "2026-01-03", "2026-01-03"),
    "workout by ID": Case(tool(get_workout, workout_id="RUN"), WORKOUTS, "2026-01-05", "2026-01-05"),
    "strength workout by ID": Case(
        tool(get_workout, workout_id="LIFT"), STRENGTH_WORKOUTS, "2026-01-03", "2026-01-03"),
    "latest workout": Case(tool(get_workout), WORKOUTS, "2026-01-05", None),
    "latest strength workout": Case(tool(get_workout, type="strength"), STRENGTH_WORKOUTS, "2026-01-03", None),
    "workouts": Case(
        tool(list_workouts, TODAY, "2026-01-04", "2026-01-06"), WORKOUTS, "2026-01-04", "2026-01-06"),
    "workouts with strength": Case(
        tool(list_workouts, TODAY, "2026-01-02", "2026-01-06"), STRENGTH_WORKOUTS, "2026-01-02", "2026-01-06"),
    "workouts of the last 4 weeks": Case(tool(list_workouts, TODAY), STRENGTH_WORKOUTS, "2025-12-11", "2026-01-07"),
    "runs": Case(
        tool(list_workouts, TODAY, "2026-01-02", "2026-01-06", "running"), WORKOUTS, "2026-01-02", "2026-01-06"),
    "series": Case(
        lambda connection, store: get_workout_series(connection, store, "RUN"), {"workouts"}, "2026-01-05",
        "2026-01-05"),
    "nutrition": Case(
        tool(get_nutrition, TODAY, "2026-01-02", "2026-01-04"), {"nutrition"}, "2026-01-02", "2026-01-04"),
    "nutrition before the first data": Case(
        tool(get_nutrition, TODAY, "2025-12-20", "2026-01-04"), {"nutrition"}, "2025-12-20", "2026-01-04"),
    "nutrition by week": Case(
        tool(get_nutrition, TODAY, "2026-01-02", "2026-01-02", "week"), {"nutrition"}, "2025-12-29", "2026-01-04"),
    "meals": Case(tool(list_meals, "2026-01-03", "2026-01-04"), {"nutrition"}, "2026-01-03", "2026-01-04"),
    "meals of a day": Case(tool(list_meals, "2026-01-03"), {"nutrition"}, "2026-01-03", "2026-01-03"),
    "latest meals": Case(tool(list_meals), {"nutrition"}, "2026-01-04", None),
    "vo2max": Case(
        tool(get_fitness_trend, TODAY, ["vo2max"], "2026-01-05", "2026-01-06"), {"workouts"}, "2026-01-05",
        "2026-01-07"),
    "trend weight": Case(
        tool(get_fitness_trend, TODAY, ["trend_weight"], "2025-12-30", "2025-12-30"), {"nutrition"}, "2025-12-29",
        "2026-01-04"),
    "all trends": Case(tool(get_fitness_trend, TODAY), {"workouts", "nutrition"}, "2025-07-14", "2026-01-07"),
    "strength progress": Case(
        tool(get_strength_progress, TODAY, "2026-01-01", "2026-01-05"), {"strength"}, "2026-01-01", "2026-01-05"),
    "strength progress until now": Case(tool(get_strength_progress, TODAY), {"strength"}, "2025-10-05", None),
    "exercise history": Case(
        tool(get_exercise_history, TODAY, "Test Squat", "2026-01-01", "2026-01-05"), {"strength"}, "2026-01-01",
        "2026-01-05"),
    "exercise history until now": Case(
        tool(get_exercise_history, TODAY, "Test Squat", "2026-01-02"), {"strength"}, "2026-01-02", None),
    "training summary": Case(
        tool(get_training_summary, TODAY, "2025-12-30", "2026-01-02"), {"workouts", "strength"}, "2025-12-29",
        "2026-01-04"),
    # The export has data from 1 Jan on.
    "micronutrients": Case(
        tool(get_micronutrients, TODAY), {"nutrition", "micronutrients"}, "2026-01-01", "2026-01-07"),
    "micronutrients up to a day": Case(
        tool(get_micronutrients, TODAY, end_date="2026-01-05"), {"nutrition", "micronutrients"}, "2026-01-01",
        "2026-01-05"),
    "micronutrients of certain days": Case(
        tool(get_micronutrients, TODAY, None, "2026-01-02", "2026-01-04"), {"nutrition", "micronutrients"},
        "2026-01-02", "2026-01-04"),
    "micronutrients before the first data": Case(
        tool(get_micronutrients, TODAY, ["Iron"], "2025-12-20", "2026-01-04"), {"nutrition", "micronutrients"},
        "2025-12-20", "2026-01-04"),
}
NOTHING_FOUND = {
    "workout by date": Case(tool(get_workout, date="2026-01-04"), WORKOUTS, "2026-01-04", "2026-01-04"),
    "strength workout by date": Case(
        tool(get_workout, date="2026-01-05", type="strength"), STRENGTH_WORKOUTS, "2026-01-05", "2026-01-05"),
    "workouts": Case(
        tool(list_workouts, TODAY, "2026-01-06", "2026-01-06"), WORKOUTS, "2026-01-06", "2026-01-06"),
    "strength workouts": Case(
        tool(list_workouts, TODAY, "2026-01-05", "2026-01-06", "strength"), STRENGTH_WORKOUTS, "2026-01-05",
        "2026-01-06"),
    "series": Case(
        lambda connection, store: get_workout_series(connection, store, "LIFT"), {"workouts"}, "2026-01-03",
        "2026-01-03"),  # its archived file is missing
    "nutrition": Case(
        tool(get_nutrition, TODAY, "2026-01-05", "2026-01-06"), {"nutrition"}, "2026-01-05", "2026-01-06"),
    "meals": Case(tool(list_meals, "2026-01-01", "2026-01-02"), {"nutrition"}, "2026-01-01", "2026-01-02"),
    "trend": Case(
        tool(get_fitness_trend, TODAY, ["resting_heart_rate"], "2025-12-01", "2025-12-07"), {"workouts"},
        "2025-12-01", "2025-12-07"),
    "strength progress": Case(
        tool(get_strength_progress, TODAY, "2026-01-04", "2026-01-05"), {"strength"}, "2026-01-04", "2026-01-05"),
    "exercise history": Case(
        tool(get_exercise_history, TODAY, "Test Squat", "2026-01-04"), {"strength"}, "2026-01-04", None),
    "training summary": Case(
        tool(get_training_summary, TODAY, "2025-12-01", "2025-12-02"), {"workouts", "strength"}, "2025-12-01",
        "2025-12-07"),
    "micronutrients": Case(  # neither day with food is in the stretch, which ends 56 days back
        tool(get_micronutrients, date(2026, 3, 1)), {"nutrition", "micronutrients"}, "2026-01-05", "2026-03-01"),
    "micronutrients of certain days": Case(
        tool(get_micronutrients, TODAY, None, "2026-01-05", "2026-01-06"), {"nutrition", "micronutrients"},
        "2026-01-05", "2026-01-06"),
}


def next_day(day: str, days: int = 1) -> str:
    return (date.fromisoformat(day) + timedelta(days=days)).isoformat()


def last_lines(text: str) -> list[str]:
    return text.splitlines()[-2:]


def check_case(tmp_path, store, case: Case, text_of: Callable[[Callable], str]) -> None:
    store.put("archive/workouts/RUN.json", watch_file(RUN))

    def answer(*problems: Problem) -> str:
        connection = connect(tmp_path, RUN, LIFT, EXPORT, problems=problems, food=FOODS)
        return text_of(lambda: case.ask(connection, store))

    plain = answer()
    assert "Open problem" not in plain
    before, last = plain.rsplit("\n", 1)
    named = f"{before}\nOpen problem: a made-up note.\n{last}"
    for data in KINDS:
        expected = named if data in case.data else plain
        assert answer(problem(data, case.first, case.first)) == expected, data
        assert answer(problem(data, None, next_day(case.first, -1))) == plain
        if case.last is None:
            assert answer(problem(data, "2030-01-01", None)) == expected, data
        else:
            assert answer(problem(data, case.last, None)) == expected, data
            assert answer(problem(data, next_day(case.last), None)) == plain, data


@pytest.mark.parametrize("name", ANSWERS)
def test_every_tool_names_a_problem_that_touches_its_period(tmp_path, store, name):
    check_case(tmp_path, store, ANSWERS[name], lambda ask: ask())


def readable_error(ask: Callable) -> str:
    with pytest.raises(ReadableError) as raised:
        ask()
    return str(raised.value)


@pytest.mark.parametrize("name", NOTHING_FOUND)
def test_nothing_found_names_it_too(tmp_path, store, name):
    check_case(tmp_path, store, NOTHING_FOUND[name], readable_error)


@pytest.mark.parametrize(("ask", "data", "files"), [
    (tool(get_workout), WORKOUTS, ()),
    (tool(get_workout, type="strength"), STRENGTH_WORKOUTS, ()),
    (tool(get_workout, type="swimming"), WORKOUTS, (RUN,)),
    (tool(get_workout, type="strength"), STRENGTH_WORKOUTS, (RUN,)),
    (tool(list_workouts, TODAY), WORKOUTS, ()),
    (tool(list_workouts, TODAY, type="swimming"), WORKOUTS, (RUN,)),
    (lambda connection, store: get_workout_series(connection, store, "RUN"), {"workouts"}, ()),
    (tool(get_nutrition, TODAY), {"nutrition"}, ()),
    (tool(list_meals), {"nutrition"}, ()),
    (tool(get_micronutrients, TODAY), {"nutrition", "micronutrients"}, ()),
    (tool(get_strength_progress, TODAY), {"strength"}, ()),
    (tool(get_exercise_history, TODAY, "Test Squat"), {"strength"}, ()),
    (tool(get_exercise_history, TODAY, "Something else"), {"strength"}, (LIFT, EXPORT)),
    (tool(get_exercise_history, TODAY, "Test Squa"), {"strength"}, (LIFT, EXPORT)),
    (tool(get_training_summary, TODAY), {"workouts", "strength"}, ()),
])
def test_without_any_data_every_day_counts(tmp_path, store, ask, data, files):
    """Also for an unknown type and an unknown exercise."""
    for kind in KINDS:
        text = readable_error(lambda: ask(
            connect(tmp_path, *files, problems=(problem(kind, "2020-01-01", "2020-01-01"),)), store))
        assert ("Open problem: a made-up note." in text) is (kind in data), kind


@pytest.mark.parametrize("nutrients", [None, ["Iron"]])
def test_missing_targets_name_only_problems_of_the_asked_days(tmp_path, nutrients):
    for first, named in (("2026-01-03", True), ("2026-01-05", False)):
        index = connect(tmp_path, EXPORT, food=FOODS, problems=(problem("nutrition", first, first),))
        index.execute("UPDATE config_files SET state = 'missing', content_json = NULL")
        text = readable_error(lambda: get_micronutrients(index, TODAY, nutrients, "2026-01-02", "2026-01-04"))
        assert text.startswith("reference_ranges.yaml is missing") and ("Open problem" in text) is named


def test_an_exercise_that_was_never_linked(tmp_path, store):
    export = export_file(sessions=[strength_set("2026-01-03"), strength_set("2025-12-20", "Test Curl")])
    index = connect(tmp_path, LIFT, export, problems=(problem("strength", "2020-01-01", "2020-01-01"),))
    text = readable_error(lambda: get_exercise_history(index, TODAY, "Test Curl"))
    assert "without a linked Watch Workout" in text and "Open problem" in text


@pytest.mark.parametrize("ask", [
    tool(get_workout, workout_id="NOPE"),
    lambda connection, store: get_workout_series(connection, store, "NOPE"),
    tool(list_workouts, TODAY, cursor="2020-01-05T06:00:00Z/TEST-1"),
    tool(get_micronutrients, TODAY, start_date="2026-01-08"),
])
def test_an_error_about_a_wrong_parameter_names_none(tmp_path, store, ask):
    problems = tuple(problem(kind, None, None) for kind in KINDS)
    text = readable_error(lambda: ask(connect(tmp_path, RUN, problems=problems), store))
    assert "Open problem" not in text


def test_the_latest_workout_and_no_uploads_since(tmp_path):
    index = connect(tmp_path, RUN, LIFT, problems=(problem("workouts", "2026-01-06", None),))
    assert "Open problem" in get_workout(index)
    assert "Open problem" in get_workout(index, type="running")
    assert "Open problem" not in get_workout(index, date="2026-01-05")
    assert "Open problem" not in get_workout(index, date="2026-01-03")


@pytest.mark.parametrize(("count", "line"), [
    (1, "Open problem: note 0."),
    (2, "Open problems: note 0; note 1."),
    (3, "Open problems: note 0; note 1; note 2."),
    (4, "Open problems: note 0; note 1; note 2; and 1 more."),
    (5, "Open problems: note 0; note 1; note 2; and 2 more."),
])
def test_several_problems_share_a_line(tmp_path, count, line):
    problems = tuple(problem("workouts", None, None, f"note {n}") for n in range(count))
    others = (problem("nutrition", None, None, "another"),)
    age = data_age(connect(tmp_path, RUN, problems=others + problems), ("workouts",))
    assert data_age_line(age) == (
        f"{line}\nData has arrived up to: workouts Mon 5 Jan 2026, no nutrition data yet, no strength sessions yet.")


def test_a_problem_without_a_note_is_not_named(tmp_path):
    silent = Problem("a", "a", True, "Text.", "Advice.", None, (Affected("workouts"),))
    assert data_age(connect(tmp_path, RUN, problems=(silent,)), ("workouts",)).problem is None


def test_an_answer_with_a_problem_keeps_the_limit(tmp_path):
    foods = [food("2026-01-04", f"Test Food {n} " + "x" * 60) for n in range(600)]
    index = connect(tmp_path, export_file([quick_day("2026-01-04", 2000)], foods),
                    problems=(problem("nutrition", None, None, "n" * 500),))
    text = list_meals(index)
    assert MAX_CHARACTERS - 200 < len(text) <= MAX_CHARACTERS
    assert last_lines(text) == [
        f"Open problem: {'n' * 500}.",
        "Data has arrived up to: nutrition Sun 4 Jan 2026, no workouts yet, no strength sessions yet."]


NOW = datetime(2026, 1, 12, 7, tzinfo=UTC)
FOUND = problem("workouts", None, None)


def status(checked_at: datetime = NOW, *problems: Problem) -> bytes:
    return write_status(Status(checked_at, problems or (FOUND,)))


def test_the_copy_of_the_open_problems(store):
    copy = OpenProblems(store, lambda: NOW)
    assert copy.current() == ()  # no file yet
    store.put(STATUS_KEY, status())
    assert copy.current() == (FOUND,)
    other = problem("nutrition", None, None)
    store.put(STATUS_KEY, status(NOW, other))
    assert copy.current() == (other,)
    store.put(STATUS_KEY, b"broken")
    assert copy.current() == ()
    store.put(STATUS_KEY, status())
    assert copy.current() == (FOUND,)
    store._client.delete_object(Bucket="omni-pilot-data", Key=STATUS_KEY)
    assert copy.current() == ()


def test_an_unchanged_file_is_not_downloaded_again(store, monkeypatch):
    store.put(STATUS_KEY, status())
    copy = OpenProblems(store, lambda: NOW)
    downloads = []
    real_get = store.get

    def get(*args, **options):
        found = real_get(*args, **options)  # raises NotChanged when there is nothing new
        downloads.append(found)
        return found

    monkeypatch.setattr(store, "get", get)
    assert [copy.current() for _ in range(3)] == [(FOUND,)] * 3
    assert len(downloads) == 1


@pytest.mark.parametrize(("age", "is_used"), [
    (timedelta(0), True), (timedelta(hours=48), True), (timedelta(hours=48, minutes=1), False),
])
def test_an_old_status_is_ignored(store, age, is_used):
    store.put(STATUS_KEY, status(NOW - age))
    assert OpenProblems(store, lambda: NOW).current() == ((FOUND,) if is_used else ())


def test_a_status_gets_old_while_the_copy_stays(store):
    store.put(STATUS_KEY, status())
    times = iter([NOW, NOW + timedelta(hours=49)])
    copy = OpenProblems(store, lambda: next(times))
    assert (copy.current(), copy.current()) == ((FOUND,), ())


@pytest.mark.parametrize("error", [
    s3_error("AccessDenied"), s3_error("403"), s3_error("SlowDown"), EndpointConnectionError(endpoint_url="x")])
def test_when_the_status_cannot_be_read_there_is_no_line(store, monkeypatch, error):
    store.put(STATUS_KEY, status())
    copy = OpenProblems(store, lambda: NOW)
    assert copy.current() == (FOUND,)

    def get(*args, **options):
        raise error

    with monkeypatch.context() as patched:
        patched.setattr(store, "get", get)
        assert copy.current() == ()
    assert copy.current() == (FOUND,)


def test_every_connection_has_the_problems_of_its_call(store, tmp_path):
    store.put(INDEX_KEY, index_file_of(tmp_path, RUN))
    current = [(), (FOUND,)]
    copy = IndexCopy(store, tmp_path / "copy", lambda: current.pop())
    with copy.open() as first, copy.open() as second:
        assert (first.problems, second.problems) == ((FOUND,), ())
    with IndexCopy(store, tmp_path / "copy").open() as connection:
        assert connection.problems == ()
