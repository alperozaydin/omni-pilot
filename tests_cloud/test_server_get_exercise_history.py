"""get_exercise_history: which exercise a name means, and its sessions."""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from omni_pilot_cloud.server.answer import ReadableError
from omni_pilot_cloud.server.get_exercise_history import get_exercise_history
from tests_cloud.helpers import connect, export_file, lift, strength_set, trainings

TODAY = date(2026, 1, 25)
ROW, OLD_ROW = "Test Row", "Old Test Row"

EXPECTED = """\
Test Row, 3 sessions from Mon 6 Oct 2025 to Sun 4 Jan 2026. Sets as kg × reps @ RIR.
Date            | Session | Working Sets          | Reps | Best set    | e1RM    | ID
Mon 6 Oct 2025  | Lower A | 20 × 10 @2, 20 × 9 @1 | 19   | 20 × 10 @2  | 28.0 kg | ON-2025-10-06
Mon 15 Dec 2025 | Lower A | 20 × 14 @2            | 14   | 20 × 14 @2  | –       | ON-2025-12-15
Sun 4 Jan 2026  | Lower A | 22.5 × 9 @2           | 9    | 22.5 × 9 @2 | 30.8 kg | ON-2026-01-04

Also logged as: Old Test Row.

Data has arrived up to: workouts Mon 5 Jan 2026, strength sessions Mon 5 Jan 2026, no nutrition data yet."""


def sample(tmp_path):
    connection = connect(tmp_path, *trainings({
        "2025-10-06": [(OLD_ROW, 20, 10, 2), (OLD_ROW, 20, 9, 1)], "2025-12-15": [(ROW, 20, 14, 2)],
        "2026-01-04": [(ROW, 22.5, 9, 2)], "2026-01-05": [("Test Curl", 10, 10, 1)]}))
    connection.execute("INSERT INTO exercise_aliases VALUES ('old test row', 'Test Row')")
    return connection


def call(connection, exercise: str = ROW, **parameters) -> str:
    return get_exercise_history(connection, TODAY, exercise, **parameters)


def error(connection, exercise: str = ROW, **parameters) -> str:
    with pytest.raises(ReadableError) as raised:
        call(connection, exercise, **parameters)
    return str(raised.value)


def test_the_whole_history(tmp_path):
    assert call(sample(tmp_path)) == EXPECTED


@pytest.mark.parametrize("name", ["test row", "TEST-ROW", "Old Test Row", " old  test (row) "])
def test_full_names_are_found(tmp_path, name):
    assert call(sample(tmp_path), name) == EXPECTED


def test_a_name_that_only_the_alias_file_has_is_found(tmp_path):
    connection = sample(tmp_path)
    connection.execute("INSERT INTO exercise_aliases VALUES ('test cable thing', 'Test Row')")
    assert call(connection, "Test Cable Thing") == EXPECTED


def test_an_unclear_name_gives_the_closest_ones_and_no_figure(tmp_path):
    text = error(sample(tmp_path), "row")
    assert text.startswith('No exercise is called "row". Closest: Test Row (last done Sun 4 Jan 2026).\nData has')
    assert " × " not in text
    assert error(sample(tmp_path), "Tst Crl").startswith(
        'No exercise is called "Tst Crl". Closest: Test Curl (last done Mon 5 Jan 2026)')


def test_the_closest_names_come_best_first_and_are_at_most_ten(tmp_path):
    names = [("Cable Row", 20, 10, 2), ("Seated Cable Row", 20, 10, 2), ("Row", 20, 10, 2),
             *((f"Cable {number:02d}", 20, 10, 2) for number in range(12)), ("Unlike", 20, 10, 2)]
    closest = error(connect(tmp_path, *trainings({"2026-01-04": names})), "row cable").split("Closest: ")[1]
    assert closest.startswith("Cable Row (last") and closest.index("Seated Cable Row") < closest.index("Cable 0")
    assert closest.count("last done") == 10 and "Unlike" not in closest


def test_a_name_like_no_other_gives_the_last_done_ones(tmp_path):
    days = {f"2026-01-{day:02d}": [(f"Test {day:02d}", 20, 10, 2)] for day in range(1, 13)}
    text = error(connect(tmp_path, *trainings(days)), "zzz" * 40)
    first, last = text.split("\n")[0].split(", and none is close. Last done: ")
    assert first == f'No exercise is called "{("zzz" * 40)[:59]}…"'
    assert last.startswith("Test 12 (Mon 12 Jan 2026), Test 11 (") and last.count("(") == 10


@pytest.mark.parametrize("name", ["|", "…", "\n"])
def test_a_name_without_a_letter_finds_nothing(tmp_path, name):
    connection = connect(tmp_path, *trainings({"2026-01-04": [("|", 20, 10, 2), (ROW, 20, 10, 2)]}))
    assert "No exercise is called" in error(connection, name)


def test_an_exercise_of_unlinked_sessions_only(tmp_path):
    connection = connect(tmp_path, *trainings(
        {"2026-01-03": [("Test Dip", None, 10, 2)], "2026-01-04": [(ROW, 20, 10, 2)]},
        watched=lambda day: day == "2026-01-04"))
    text = error(connection, "test dip")
    assert text.startswith("Test Dip was only done in sessions without a linked Watch Workout, "
                           "and those don't count: Sat 3 Jan 2026.\nData has")


def test_two_exercises_that_differ_in_punctuation(tmp_path):
    connection = connect(tmp_path, *trainings({"2026-01-04": [("Test Row", 20, 10, 2), ("Test-Row", 30, 10, 2)]}))
    assert call(connection, "test-row").startswith("Test-Row, 1 session on Sun 4 Jan 2026.")
    text = error(connection, "testrow")
    assert "Test Row (last done" in text and "Test-Row (last done" in text


@pytest.mark.parametrize(("exercise", "sets", "line"), [
    (ROW, [(None, 10, 2), (None, 12, None)], "No e1RM: done without load."),
    ("Weighted Test Dip", [(10, 8, 2), (5, 8, 2)], "No e1RM: the load is added to body weight."),
    (ROW, [(20, 11, 2), (20, 15, 0)], "No e1RM: every set has more than 12 reps including RIR."),
    (ROW, [(20, 10, None)], "No e1RM: no set has all it needs."),
    (ROW, [(20, 11, 2), (None, 10, 2)], "No e1RM: no set has all it needs."),
    (ROW, [(20, None, 2)], "No e1RM: no set has all it needs."),
    (ROW, [(20, 11, 2), (20, 10, 2)], None),
])
def test_why_there_is_no_e1rm(tmp_path, exercise, sets, line):
    answer = call(connect(tmp_path, *trainings({"2026-01-04": [(exercise, *one) for one in sets]})), exercise)
    assert [part for part in answer.split("\n\n") if part.startswith("No e1RM")] == ([line] if line else [])


def history_of(tmp_path, count: int):
    days = [(date(2026, 1, 4) - timedelta(days=offset)).isoformat() for offset in range(count)]
    return connect(tmp_path, *trainings({day: [(ROW, 20, 10, 2)] for day in sorted(days)}))


def ids(answer: str) -> list[str]:
    return [line.rpartition("| ")[2] for line in answer.split("\n\n")[0].split("\n")[2:]]


def test_fifty_sessions_fit(tmp_path):
    answer = call(history_of(tmp_path, 50))
    assert len(ids(answer)) == 50 and "left out" not in answer
    longer = history_of(tmp_path, 53)
    answer = call(longer)
    assert answer.startswith("Test Row, 53 sessions from Thu 13 Nov 2025 to Sun 4 Jan 2026.")
    assert (len(ids(answer)), ids(answer)[-1]) == (50, "ON-2026-01-04")
    assert ("\n\n3 earlier sessions are left out. For them, call again with exercise=Test Row, start_date=2025-11-13, "
            "end_date=2025-11-15\n\n") in answer
    earlier = call(longer, start_date="2025-11-13", end_date="2025-11-15")
    assert ids(earlier) == ["ON-2025-11-13", "ON-2025-11-14", "ON-2025-11-15"]


def test_the_default_period_is_26_weeks_up_to_its_last_session(tmp_path):
    last = date(2026, 1, 4)
    days = [last - timedelta(days=182), last - timedelta(days=181), last]
    documents = trainings({**{day.isoformat(): [(ROW, 20, 10, 2)] for day in days},
                           "2026-01-20": [("Test Curl", 10, 10, 1)]})
    assert call(connect(tmp_path, *documents)).startswith("Test Row, 2 sessions from Mon 7 Jul 2025 to Sun 4 Jan 2026.")


def test_unlinked_sessions_are_named(tmp_path):
    connection = connect(tmp_path, *trainings(
        {day: [(ROW, 20, 10, 2)] for day in ("2026-01-03", "2026-01-04")}, watched=lambda day: day == "2026-01-04"))
    answer = call(connection)
    assert answer.startswith("Test Row, 1 session on Sun 4 Jan 2026.")
    assert "1 session in MacroFactor has no linked Watch Workout and doesn't count here: Sat 3 Jan 2026." in answer


def test_not_done_in_the_period(tmp_path):
    text = error(sample(tmp_path), start_date="2025-11-01", end_date="2025-11-30")
    assert text.startswith("No linked strength sessions with Test Row from Sat 1 Nov 2025 to Sun 30 Nov 2025. "
                           "Nearest days with one: Mon 6 Oct 2025 and Mon 15 Dec 2025.\nData")


def test_no_linked_session_at_all(tmp_path):
    export = export_file(sessions=[strength_set("2026-01-04")])
    assert error(connect(tmp_path, lift("A"), export)).startswith(
        "There are no strength workouts with sets in the Health Index yet.\n1 session")


def test_names_stay_one_cell(tmp_path):
    connection = connect(tmp_path, *trainings({"2026-01-04": [("Test\nRow | wide", 20, 10, 2)]}))
    assert call(connection, "test row wide").startswith("Test Row wide, 1 session on Sun 4 Jan 2026.")
