"""get_training_summary: what a week or month had, with every training counted once."""
from __future__ import annotations

from datetime import date

import pytest

from omni_pilot_cloud.server.answer import ReadableError
from omni_pilot_cloud.server.get_training_summary import get_training_summary
from tests_cloud.helpers import (
    connect,
    dive,
    export_file,
    heart_rate_zones,
    lift,
    muscle_sheets,
    quick_day,
    simple_document,
    strength_set,
    triathlon,
)

TODAY = date(2026, 1, 5)

EXPECTED = """\
Training from Mon 15 Dec 2025 to Mon 5 Jan 2026, by week
Week of                 | Workouts | By type                                   | Active time | Zone 3+
Mon 15 Dec 2025         | 5        | Strength training 3, Running 2 (14.20 km) | 4:20:00     | 1:02:00
Mon 22 Dec 2025         | 1        | Climbing 1                                | 30:00       | –
Mon 29 Dec 2025         | 2        | Strength training 2                       | 1:40:00     | 30:00
Mon 5 Jan 2026 (so far) | 1        | Strength training 1                       | 47:00       | 15:00

Working Sets per muscle group, as MacroFactor counts them (a secondary muscle gets half a set)
Muscle group | 15 Dec | 22 Dec | 29 Dec | 5 Jan
Quads        | 10     | 0      | 11     | –
Glutes       | 1.5    | 0      | 0.5    | –

Zone 3+ Time may be higher: 1 workout has no or only partly recorded heart rate zones.
No muscle-group figures for the strength workouts on Fri 2 Jan 2026, Mon 5 Jan 2026, so their sets are missing above.

Data has arrived up to: workouts Mon 5 Jan 2026, strength sessions Mon 5 Jan 2026, no nutrition data yet."""


def lift_on(day: str, workout_id: str | None = None, seconds: float = 3000, time: str = "09:00", **options) -> dict:
    return lift(workout_id or f"LIFT-{day}", f"{day}T{time}:00+01:00", seconds, **options)


def run_on(day: str, meters: float | None = 7000, *zones: float) -> dict:
    statistics = {} if meters is None else {"distanceWalkingRunning": {"sum": meters}}
    run = simple_document(f"RUN-{day}", start=f"{day}T07:00:00+01:00", activityType="running", durationSeconds=3600,
                          statistics=statistics)
    return {**run, "zones": heart_rate_zones(*(zones or (0, 3090, 510)))}


def sets_of(muscles: dict[str, dict[str, float]], *more_days: str, **options) -> bytes:
    """An export with a session on each day, and muscle groups for the days in `muscles`."""
    return export_file(sessions=[strength_set(day, **options) for day in (*muscles, *more_days)],
                       sheets=muscle_sheets(*muscles.items()))


def call(connection, today: date = TODAY, **parameters) -> str:
    return get_training_summary(connection, today, **parameters)


def table(answer: str, first_column: str) -> dict[str, dict[str, str]]:
    """The table whose first column has this name, as rows by their first cell."""
    part = next(part for part in answer.split("\n\n") if f"\n{first_column}" in part)
    names, *rows = ([cell.strip() for cell in line.split(" | ")] for line in part.split("\n")[1:])
    return {row[0]: dict(zip(names, row, strict=True)) for row in rows}


def test_the_whole_answer(tmp_path):
    days = ("2025-12-15", "2025-12-17", "2025-12-19")
    export = sets_of({"2025-12-15": {"Quads": 3, "Glutes": 1.5}, "2025-12-17": {"Quads": 3}, "2025-12-19": {"Quads": 4},
                      "2025-12-30": {"Quads": 11, "Glutes": 0.5}}, "2026-01-02", "2026-01-05")
    climb = simple_document("CLIMB", start="2025-12-23T18:00:00+01:00", activityType="climbing", durationSeconds=1800)
    documents = [*(lift_on(day, seconds=2800) for day in days), run_on("2025-12-16"), run_on("2025-12-18", 7200),
                 climb, lift_on("2025-12-30"), lift_on("2026-01-02"), lift_on("2026-01-05", seconds=2820)]
    assert call(connect(tmp_path, *documents, export)) == EXPECTED


def test_a_linked_pair_counts_once(tmp_path):
    """One workout with two sessions, and two workouts with one."""
    export = export_file(sessions=[
        strength_set("2026-01-05", duration=1800), strength_set("2026-01-05", "Test Row", duration=1200),
        strength_set("2026-01-06", duration=2400)],
        sheets=muscle_sheets(("2026-01-05", {"Quads": 4}), ("2026-01-06", {"Quads": 1})))
    connection = connect(tmp_path, lift_on("2026-01-05"), lift_on("2026-01-06", "A", 1200),
                         lift_on("2026-01-06", "B", 1200, "09:30"), export)
    answer = call(connection, date(2026, 1, 6))
    [week] = table(answer, "Week of").values()
    assert (week["Workouts"], week["By type"], week["Active time"], week["Zone 3+"]) == (
        "2", "Strength training 2", "1:30:00", "45:00")
    assert table(answer, "Muscle group") == {"Quads": {"Muscle group": "Quads", "5 Jan": "5"}}


def test_a_session_without_a_workout_counts_nowhere(tmp_path):
    export = sets_of({"2026-01-05": {"Quads": 4}, "2026-01-06": {"Quads": 100, "Abs": 3}})
    answer = call(connect(tmp_path, lift_on("2026-01-05"), export), date(2026, 1, 7))
    assert [week["Workouts"] for week in table(answer, "Week of").values()] == ["1"]
    assert table(answer, "Muscle group") == {"Quads": {"Muscle group": "Quads", "5 Jan": "4"}}
    assert ("1 session in MacroFactor has no linked Watch Workout and doesn't count here: Tue 6 Jan 2026."
            in answer)


def test_missing_muscle_groups_are_named(tmp_path):
    """The sheet lags behind the log on the 6th, the 7th has no export, and the week still has a sum."""
    export = sets_of({"2026-01-05": {"Quads": 4}}, "2026-01-06")
    connection = connect(tmp_path, *(lift_on(f"2026-01-0{day}") for day in (5, 6, 7)), export)
    answer = call(connection, date(2026, 1, 7))
    assert table(answer, "Muscle group")["Quads"]["5 Jan"] == "4"
    assert ("No muscle-group figures for the strength workouts on Tue 6 Jan 2026 to Wed 7 Jan 2026, "
            "so their sets are missing above.") in answer


def test_no_muscle_table_without_a_set(tmp_path):
    answer = call(connect(tmp_path, lift_on("2026-01-05")))
    assert "Muscle group |" not in answer and "Working Sets per muscle group" not in answer
    assert "No muscle-group figures for the strength workout on Mon 5 Jan 2026." in answer
    answer = call(connect(tmp_path, run_on("2026-01-05")))
    assert "uscle" not in answer


def test_a_week_without_strength_has_zero_sets(tmp_path):
    connection = connect(tmp_path, lift_on("2025-12-30"), run_on("2026-01-05"), sets_of({"2025-12-30": {"Quads": 2}}))
    assert table(call(connection), "Muscle group")["Quads"] == {
        "Muscle group": "Quads", "29 Dec": "2", "5 Jan": "0"}


def test_a_week_without_a_workout_is_shown(tmp_path):
    weeks = table(call(connect(tmp_path, run_on("2025-12-24"), run_on("2026-01-05"))), "Week of")
    assert weeks["Mon 29 Dec 2025"] == {
        "Week of": "Mon 29 Dec 2025", "Workouts": "0", "By type": "–", "Active time": "0:00", "Zone 3+": "0:00"}


def test_so_far_on_a_monday_and_a_sunday(tmp_path):
    connection = connect(tmp_path, run_on("2025-12-30"), run_on("2026-01-05"), run_on("2026-01-11"))
    assert list(table(call(connection, date(2026, 1, 12)), "Week of")) == [
        "Mon 29 Dec 2025", "Mon 5 Jan 2026", "Mon 12 Jan 2026 (so far)"]
    assert "Mon 5 Jan 2026 (so far)" in table(call(connection, date(2026, 1, 11)), "Week of")


def test_by_month(tmp_path):
    connection = connect(tmp_path, run_on("2025-07-20"), run_on("2025-11-03"), run_on("2025-11-30"),
                         lift_on("2026-01-05"), sets_of({"2026-01-05": {"Quads": 2}}))
    answer = call(connection, group_by="month")
    assert answer.startswith("Training from Fri 1 Aug 2025 to Mon 5 Jan 2026, by month\n")
    months = table(answer, "Month")
    assert list(months) == ["Aug 2025", "Sep 2025", "Oct 2025", "Nov 2025", "Dec 2025", "Jan 2026 (so far)"]
    assert months["Nov 2025"]["By type"] == "Running 2 (14.00 km)"
    assert table(answer, "Muscle group")["Quads"]["Jan 2026"] == "2"


def test_types(tmp_path):
    """Most frequent first, then by name. A distance only where one is recorded, and never for multisport."""
    functional = lift_on("2026-01-05", "F", time="18:00", activityType="functionalStrengthTraining")
    connection = connect(tmp_path, run_on("2026-01-05", None), triathlon(), dive(), lift_on("2026-01-05"), functional)
    assert table(call(connection), "Week of")["Mon 5 Jan 2026 (so far)"]["By type"] == (
        "Strength training 2, Running 1, Swim bike run 1, Underwater diving 1")


def test_zone_3_time_that_may_be_too_low(tmp_path):
    partly = {**run_on("2026-01-05"), "zones": heart_rate_zones(100, 0, 60)}
    none = {**run_on("2026-01-04"), "zones": []}
    connection = connect(tmp_path, partly, none, run_on("2026-01-03"))
    answer = call(connection)
    assert [week["Zone 3+"] for week in table(answer, "Week of").values()] == ["8:30", "1:00"]
    assert ("\nZone 3+ Time may be higher: 2 workouts have no or only partly recorded heart rate zones."
            in f"\n{answer}".replace("\n\n", "\n"))
    assert "may be higher" not in call(connect(tmp_path, run_on("2026-01-05")))


def test_a_missing_active_time_is_named(tmp_path):
    bare = run_on("2026-01-05")
    del bare["workout"]["durationSeconds"]
    answer = call(connect(tmp_path, bare, run_on("2026-01-04")))
    assert [week["Active time"] for week in table(answer, "Week of").values()] == ["1:00:00", "–"]
    assert "Active time may be higher: 1 workout has none recorded." in answer


def test_the_start_of_the_data(tmp_path):
    answer = call(connect(tmp_path, run_on("2025-12-30")), start_date="2000-01-01")
    assert answer.startswith("Training from Mon 29 Dec 2025 to Mon 5 Jan 2026, by week\n")
    assert "No workouts before Tue 30 Dec 2025." in answer


def test_at_most_fifty_rows(tmp_path):
    connection = connect(tmp_path, run_on("2025-01-06"), run_on("2026-01-05"))
    answer = call(connection, start_date="2025-01-06")
    assert len(table(answer, "Week of")) == 50
    assert ("3 earlier weeks are left out. For them, call again with start_date=2025-01-06, end_date=2025-01-26, "
            "group_by=week") in answer
    assert "Mon 27 Jan 2025" in table(answer, "Week of")


def test_a_period_without_workouts_is_a_readable_error(tmp_path):
    connection = connect(tmp_path, run_on("2025-11-03"), run_on("2026-01-05"))
    with pytest.raises(ReadableError) as error:
        call(connection, start_date="2025-12-01", end_date="2025-12-10")
    assert str(error.value).split("\n")[0] == ("No workouts from Mon 1 Dec 2025 to Sun 14 Dec 2025. "
                                               "Nearest days with one: Mon 3 Nov 2025 and Mon 5 Jan 2026.")
    with pytest.raises(ReadableError, match="There are no workouts in the Health Index yet."):
        call(connect(tmp_path, export_file([quick_day("2026-01-05", 2000)])))


def test_never_shows_volume(tmp_path):
    answer = call(connect(tmp_path, lift_on("2026-01-05"), sets_of({"2026-01-05": {"Quads": 7.5}})))
    assert "7.5" in answer and "750" not in answer
