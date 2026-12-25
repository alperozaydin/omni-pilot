"""get_strength_progress: every exercise, its best sets in the first and the last 4 weeks of a period."""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from omni_pilot_cloud.server.answer import ReadableError
from omni_pilot_cloud.server.get_strength_progress import get_strength_progress
from omni_pilot_cloud.server.strength import linked_period
from tests_cloud.helpers import connect, export_file, lift, sample_run, strength_set, trainings

TODAY = date(2026, 1, 25)
ROW, PUSH_UP, CURL = "Test Row", "Test Push-Up", "Test Curl"

EXPECTED = """\
Strength from Mon 6 Oct 2025 to Sun 4 Jan 2026. Best sets as kg × reps @ RIR, e1RM in brackets.
First 4 weeks: Mon 6 Oct 2025 to Sun 2 Nov 2025. Last 4 weeks: Mon 8 Dec 2025 to Sun 4 Jan 2026.
Exercise     | Sessions | Best, first 4 weeks  | Best, last 4 weeks    | Change                               | \
Last done
Test Row     | 12       | 20 × 10 @2 (28.0 kg) | 22.5 × 9 @2 (30.8 kg) | +2.5 kg, −1 rep, e1RM +2.8 kg (+10%) | \
Sun 4 Jan 2026
Test Curl    | 3        | –                    | 10 × 10 @1 (13.7 kg)  | not enough data                      | \
Sat 3 Jan 2026
Test Push-Up | 9        | 12 @1                | 15 @2                 | +3 reps                              | \
Sat 3 Jan 2026

Data has arrived up to: workouts Sun 4 Jan 2026, strength sessions Sun 4 Jan 2026, no nutrition data yet."""


def sample():
    """The trainings behind the sample answer of the design (§9.1)."""
    days = {}
    for day in ("2025-10-06", "2025-10-13", "2025-10-20", "2025-10-27", "2025-11-03", "2025-11-10", "2025-11-17",
                "2025-11-24", "2025-12-01", "2025-12-15", "2025-12-29"):
        days[day] = [(ROW, 20, 9, 2)]
    days["2025-10-13"] = [(ROW, 20, 10, 2), (ROW, 17.5, 12, 0)]
    days["2025-11-17"] = [(ROW, 40, 10, 2)]  # between the two windows
    days["2026-01-04"] = [(ROW, 22.5, 9, 2)]
    for day in ("2025-10-07", "2025-10-14", "2025-10-21", "2025-10-28", "2025-11-04", "2025-11-11"):
        days[day] = [(PUSH_UP, None, 12, 1)]
    for day in ("2025-12-16", "2025-12-30", "2026-01-03"):
        days[day] = [(PUSH_UP, None, 15, 2), (CURL, 10, 10, 1)]
    return trainings(days)


def call(connection, **parameters) -> str:
    return get_strength_progress(connection, TODAY, **parameters)


def rows(answer: str) -> dict[str, dict[str, str]]:
    lines = [line for line in answer.split("\n\n")[0].split("\n") if " | " in line]
    names, *found = ([cell.strip() for cell in line.split(" | ")] for line in lines)
    return {row[0]: dict(zip(names, row, strict=True)) for row in found}


def test_the_whole_answer(tmp_path):
    assert call(connect(tmp_path, *sample())) == EXPECTED


def on(first: str, *offsets: int) -> list[str]:
    return [(date.fromisoformat(first) + timedelta(days=offset)).isoformat() for offset in offsets]


def test_the_default_period_ends_at_the_last_linked_session(tmp_path):
    """The last session was 3 weeks ago, and 91 days up to it are the period."""
    before, first, last = on("2025-10-05", 0, 1, 91)
    answer = call(connect(tmp_path, *trainings({day: [(ROW, 20, 10, 2)] for day in (before, first, last)})))
    assert answer.startswith("Strength from Mon 6 Oct 2025 to Sun 4 Jan 2026.")
    assert rows(answer)[ROW]["Sessions"] == "2"


def test_a_long_past_start_begins_at_the_first_session(tmp_path):
    answer = call(connect(tmp_path, *sample()), start_date="2000-01-01")
    assert answer.startswith("Strength from Mon 6 Oct 2025 to Sun 4 Jan 2026.")


@pytest.mark.parametrize(("start", "end", "expected"), [
    (None, None, ("2025-10-10", "2026-01-04")),
    ("2025-10-02", None, ("2025-10-10", "2026-01-04")),
    ("2025-10-01", None, ("2025-10-01", "2026-01-04")),
    (None, "2025-12-31", ("2025-10-10", "2025-12-20")),
    ("2025-10-11", "2025-12-31", ("2025-12-20", "2025-12-20")),
    ("2026-01-05", None, None), ("2025-10-11", "2025-10-20", None), (None, "0001-01-05", None),
])
def test_the_period_is_cut_to_the_days_there_are(start, end, expected):
    days = [date.fromisoformat(day) for day in ("2025-10-01", "2025-10-10", "2025-12-20", "2026-01-04")]
    found = linked_period(days, start, end, TODAY, 91)
    assert found == (None if expected is None else tuple(map(date.fromisoformat, expected)))


@pytest.mark.parametrize(("days", "compares"), [(56, True), (55, False)])
def test_eight_weeks_are_needed(tmp_path, days, compares):
    first, last = on("2025-11-01", 0, days - 1)
    answer = call(connect(tmp_path, *trainings({first: [(ROW, 20, 10, 2)], last: [(ROW, 22.5, 9, 2)]})))
    if compares:
        assert rows(answer)[ROW]["Change"] == "+2.5 kg, −1 rep, e1RM +2.8 kg (+10%)"
        assert "First 4 weeks: Sat 1 Nov 2025 to Fri 28 Nov 2025. Last 4 weeks: Sat 29 Nov 2025 to" in answer
        assert "The period has" not in answer
    else:
        assert rows(answer) == {ROW: {"Exercise": ROW, "Sessions": "2", "Best set": "22.5 × 9 @2 (30.8 kg)",
                                      "Last done": "Thu 25 Dec 2025"}}
        assert "4 weeks:" not in answer
        assert ("\n\nThe period has 55 days. Comparing the first with the last 4 weeks needs at least 56.\n\n"
                in answer)


def test_a_period_of_one_day(tmp_path):
    answer = call(connect(tmp_path, *trainings({"2026-01-04": [(ROW, 20, 10, 2)]})))
    assert "The period has 1 day." in answer


def test_not_enough_data(tmp_path):
    start, middle, end = on("2025-10-06", 0, 40, 90)
    answer = call(connect(tmp_path, *trainings({
        start: [("First", 10, 10, 1), ("Both", 10, 10, 1)], middle: [("Between", 10, 10, 1)],
        end: [("Last", 10, 10, 1), ("Both", 10, 10, 1)]})))
    found = {name: (row["Best, first 4 weeks"] == "–", row["Best, last 4 weeks"] == "–", row["Change"])
             for name, row in rows(answer).items()}
    assert found == {
        "First": (False, True, "not enough data"), "Between": (True, True, "not enough data"),
        "Last": (True, False, "not enough data"), "Both": (False, False, "same load, same reps, same e1RM")}


def test_warm_ups_never_count(tmp_path):
    export = export_file(sessions=[
        strength_set("2026-01-04", ROW, 20, 10, 2), strength_set("2026-01-04", ROW, 100, 5, 2, kind="Warm-Up Set"),
        strength_set("2026-01-04", CURL, 100, 5, 2, kind="Warm-Up Set")])
    found = rows(call(connect(tmp_path, lift("A", "2026-01-04T09:00:00+01:00"), export)))
    assert {name: row["Best set"] for name, row in found.items()} == {ROW: "20 × 10 @2 (28.0 kg)"}


def test_sessions_without_a_workout_are_named_and_do_not_count(tmp_path):
    """Also the one after the last linked session, whose workout may still arrive."""
    days = {day: [(ROW, 99 if day in ("2026-01-02", "2026-01-06") else 20, 10, 2)]
            for day in ("2026-01-01", "2026-01-02", "2026-01-04", "2026-01-06")}
    connection = connect(tmp_path, *trainings(days, watched=lambda day: day in ("2026-01-01", "2026-01-04")))
    answer = call(connection)
    assert answer.startswith("Strength from Thu 1 Jan 2026 to Sun 4 Jan 2026.")
    assert (rows(answer)[ROW]["Sessions"], rows(answer)[ROW]["Best set"]) == ("2", "20 × 10 @2 (28.0 kg)")
    assert ("2 sessions in MacroFactor have no linked Watch Workout and don't count here: "
            "Fri 2 Jan 2026, Tue 6 Jan 2026.") in answer
    until = call(connection, start_date="2026-01-01", end_date="2026-01-04")
    assert "1 session in MacroFactor has no linked" in until and "Fri 2 Jan 2026." in until


@pytest.mark.parametrize("count", [50, 51])
def test_fifty_exercises_fit(tmp_path, count):
    names = [(f"Test {number:02d}", 20, 10, 2) for number in range(count)]
    answer = call(connect(tmp_path, *trainings({"2026-01-03": names[49:], "2026-01-04": names[:49]})))
    assert len(rows(answer)) == 50
    line = "1 more exercise, last done on Sat 3 Jan 2026 or earlier. get_exercise_history shows any of them."
    assert (line in answer) == (count == 51)


def test_two_workouts_of_one_session_count_it_once(tmp_path):
    connection = connect(
        tmp_path, lift("A", "2026-01-04T09:00:00+01:00", 1200), lift("B", "2026-01-04T09:30:00+01:00", 1200),
        export_file(sessions=[strength_set("2026-01-04", ROW, duration=2400)]))
    assert rows(call(connection))[ROW]["Sessions"] == "1"


def test_nothing_in_the_period(tmp_path):
    connection = connect(tmp_path, *trainings(
        {day: [(ROW, 20, 10, 2)] for day in ("2025-10-06", "2025-12-15", "2026-01-04")},
        watched=lambda day: day != "2025-12-15"))
    with pytest.raises(ReadableError) as error:
        call(connection, start_date="2025-12-01", end_date="2025-12-31")
    assert str(error.value) == (
        "No linked strength sessions from Mon 1 Dec 2025 to Wed 31 Dec 2025. "
        "Nearest days with one: Mon 6 Oct 2025 and Sun 4 Jan 2026.\n"
        "1 session in MacroFactor has no linked Watch Workout and doesn't count here: Mon 15 Dec 2025.\n"
        "Data has arrived up to: workouts Sun 4 Jan 2026, strength sessions Sun 4 Jan 2026, no nutrition data yet.")


def test_no_linked_session_at_all(tmp_path):
    with pytest.raises(ReadableError, match="^There are no strength workouts with sets in the Health Index yet.\nData"):
        call(connect(tmp_path, sample_run()))
    with pytest.raises(ReadableError, match="yet.\n1 session in MacroFactor has no linked .*: Sun 4 Jan 2026.\nData"):
        call(connect(tmp_path, *trainings({"2026-01-04": [(ROW, 20, 10, 2)]}, watched=lambda day: False)))


@pytest.mark.parametrize(("parameters", "message"), [
    ({"start_date": "2026-01-06", "end_date": "2026-01-05"}, "start_date 2026-01-06 is after end_date 2026-01-05"),
    ({"start_date": "2027-01-01"}, "in the future"), ({"end_date": "yesterday"}, "end_date has to be a day")])
def test_wrong_dates_are_readable_errors(tmp_path, parameters, message):
    with pytest.raises(ReadableError, match=message):
        call(connect(tmp_path, *sample()), **parameters)
