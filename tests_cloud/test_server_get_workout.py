"""get_workout: which workout it picks, and what its answer says about it."""
import re

import pytest

from omni_pilot_cloud.server.answer import ReadableError
from omni_pilot_cloud.server.get_workout import get_workout
from omni_pilot_cloud.server.periods import parse_day
from omni_pilot_cloud.server.workouts import number
from tests_cloud.helpers import (
    connect,
    dive,
    export_file,
    heart_rate_zones,
    interval_run,
    lift,
    muscle_sheets,
    quick_day,
    sample_past,
    sample_run,
    sample_week,
    simple_document,
    strength_set,
    triathlon,
)

EXPECTED = """\
Running (2 steps), Mon 5 Jan 2026, 07:00 to 07:41
ID: TEST-1

Average heart rate: 150 bpm
Zone 3+ Time: 21:30
Duration: 40:00 active, 41:00 from start to end
Effort: 7 of 10, your rating
Distance: 7.00 km, average pace 5:43 /km
Elevation gain: 32 m
Weather: 4 °C, 83% humidity

Heart rate zones (limits Apple used)
Zone | bpm              | Time
1    | under 120        | 4:00
2    | 120 to under 140 | 14:30
3    | 140 to under 155 | 10:00
4    | 155 to under 170 | 8:30
5    | 170 and up       | 3:00

Splits
km      | Time | Pace     | Avg HR | Max HR | Power | Cadence | Up  | Down
1       | 6:05 | 6:05 /km | 131    | 142    | 215 W | 160     | 6 m | 4 m
0.42 km | 2:27 | 5:50 /km | 148    | 155    | 232 W | 166     | 2 m | 3 m

Steps (3.2.1 = block 3, repeat 2, step 1; the file doesn't name warm-ups or recoveries; Start counts pauses, \
Time doesn't)
Step  | Start | Time  | Distance | Pace     | Avg HR | Max HR | Power
1.1.1 | 0:00  | 10:00 | 1.60 km  | 6:15 /km | 130    | 141    | 210 W
3.2.1 | 11:00 | 1:00  | 0.25 km  | 4:00 /km | 165    | 171    | 310 W

Last 5 before this one, same type
Date            | Duration | Avg HR | Zone 3+ | Effort | Distance | Pace     | ID
Sat 3 Jan 2026  | 35:10    | 141    | 6:20    | 4      | 5.80 km  | 6:04 /km | TEST-0
Thu 1 Jan 2026  | 1:02:00  | 145    | 25:00   | 6      | 10.00 km | 6:12 /km | PAST-2
Tue 30 Dec 2025 | 30:00    | 128    | 0:00    | 2      | 4.50 km  | 6:40 /km | PAST-3
Sat 27 Dec 2025 | 45:00    | 152    | 32:15   | 8      | 8.00 km  | 5:38 /km | PAST-4
Tue 23 Dec 2025 | 40:00    | 140    | 10:00   | 5      | 6.40 km  | 6:15 /km | PAST-5

Data has arrived up to: workouts Mon 5 Jan 2026, no nutrition data yet, no strength sessions yet."""


def some_workouts(tmp_path):
    """Two runs, a climb and both strength types on four days, stored in no order."""
    return connect(
        tmp_path,
        simple_document("CLIMB", start="2026-01-03T18:00:00+01:00", activityType="climbing"),
        simple_document("RUN-2", start="2026-01-05T07:00:00+01:00", activityType="running"),
        simple_document("LIFT-1", start="2025-12-30T17:00:00+01:00", activityType="traditionalStrengthTraining"),
        simple_document("RUN-1", start="2026-01-03T08:00:00+01:00", activityType="running"),
        simple_document("LIFT-2", start="2026-01-02T17:00:00+01:00", activityType="functionalStrengthTraining"),
    )


def shown_ids(answer):
    return re.findall(r"^ID: (.+)$", answer, flags=re.MULTILINE)


def table(answer, title):
    """The rows below the title that starts like this, as {column: cell}."""
    lines = next(part for part in answer.split("\n\n") if part.startswith(title)).split("\n")[1:]
    names, *rows = ([cell.strip() for cell in line.split(" | ")] for line in lines)
    return [dict(zip(names, row, strict=True)) for row in rows]


def test_the_whole_answer(tmp_path):
    connection = connect(tmp_path, sample_run(), *sample_past(6))
    assert get_workout(connection) == EXPECTED


@pytest.mark.parametrize(("question", "shown"), [
    ({}, ["RUN-2"]), ({"type": "Climbing"}, ["CLIMB"]), ({"type": "STRENGTH"}, ["LIFT-2"]),
    ({"type": "traditional strength training"}, ["LIFT-1"]), ({"date": "2026-01-03"}, ["RUN-1", "CLIMB"]),
    ({"date": "2026-01-03", "type": "running"}, ["RUN-1"]), ({"workout_id": "RUN-1"}, ["RUN-1"]),
])
def test_picks_the_workout(tmp_path, question, shown):
    assert shown_ids(get_workout(some_workouts(tmp_path), **question)) == shown


@pytest.mark.parametrize(("question", "texts"), [
    ({"workout_id": "NOPE"}, ["NOPE", "list_workouts"]),
    ({"workout_id": "RUN-1", "type": "running"}, ["workout_id", "alone"]),
    ({"type": "chess"}, ["chess", "Running", "Climbing", "Traditional strength training"]),
    ({"date": "5.1.2026"}, ["date", "2026-01-05"]),
    ({"date": "2026-01-04"}, ["Sun 4 Jan 2026", "Sat 3 Jan 2026", "Mon 5 Jan 2026", "Data has arrived up to"]),
])
def test_readable_errors(tmp_path, question, texts):
    with pytest.raises(ReadableError) as caught:
        get_workout(some_workouts(tmp_path), **question)
    assert [text for text in texts if text not in str(caught.value)] == []


@pytest.mark.parametrize("question", [{"workout_id": "NOPE"}, {"type": "chess"}, {"date": "2026-01-04"}])
def test_nothing_found_ends_with_the_age_of_the_data(tmp_path, question):
    with pytest.raises(ReadableError) as caught:
        get_workout(some_workouts(tmp_path), **question)
    assert str(caught.value).split("\n")[1:] == [
        "Data has arrived up to: workouts Mon 5 Jan 2026, no nutrition data yet, no strength sessions yet."]


def test_the_nearest_days_are_those_of_the_type(tmp_path):
    with pytest.raises(ReadableError) as caught:
        get_workout(some_workouts(tmp_path), date="2026-01-05", type="climbing")
    text = str(caught.value)
    assert "Climbing" in text and "Sat 3 Jan 2026" in text and "2 Jan" not in text


def test_strength_without_any_strength_workout_is_an_unknown_type(tmp_path):
    with pytest.raises(ReadableError, match="Running"):
        get_workout(connect(tmp_path, sample_run()), type="strength")


def test_a_workout_without_a_type_can_be_asked_for(tmp_path):
    connection = connect(tmp_path, simple_document("A"), simple_document("B", start="2026-01-04T07:00:00+01:00"),
                         simple_document("RUN", start="2026-01-06T07:00:00+01:00", activityType="running"))
    answer = get_workout(connection, type="unknown type")
    assert answer.startswith("Unknown type, Mon 5 Jan 2026") and shown_ids(answer) == ["A"]
    assert [row["ID"] for row in table(answer, "Last 5")] == ["B"]


def test_the_last_five_are_the_ones_before_it(tmp_path):
    runs = [simple_document(f"RUN-{day}", start=f"2026-01-0{day}T07:00:00+01:00", activityType="running")
            for day in range(1, 10)]
    other = simple_document("CLIMB", start="2026-01-06T18:00:00+01:00", activityType="climbing")
    answer = get_workout(connect(tmp_path, *runs, other), workout_id="RUN-7")
    assert [row["ID"] for row in table(answer, "Last 5")] == ["RUN-6", "RUN-5", "RUN-4", "RUN-3", "RUN-2"]
    assert answer.endswith("Data has arrived up to: workouts Fri 9 Jan 2026, no nutrition data yet, "
                           "no strength sessions yet.")


def test_workouts_with_the_same_start_keep_their_places(tmp_path):
    connection = connect(tmp_path, *[simple_document(name, activityType="running") for name in ("B", "C", "A")])
    assert shown_ids(get_workout(connection)) == ["C"]
    assert shown_ids(get_workout(connection, date="2026-01-05")) == ["A", "B", "C"]
    assert [row["ID"] for row in table(get_workout(connection, workout_id="B"), "Last 5")] == ["A"]


def test_earlier_runs_with_steps_are_marked(tmp_path):
    later = simple_document("LATER", start="2026-01-06T07:00:00+01:00", activityType="running")
    one_step = {**sample_past(1)[0], "activities": [{"activityType": "running"}]}
    answer = get_workout(connect(tmp_path, later, sample_run(), one_step))
    assert [(row["ID"], row["Steps"]) for row in table(answer, "Last 5")] == [("TEST-1", "2"), ("TEST-0", "–")]


def test_the_pace_in_the_last_five_is_over_the_active_time(tmp_path):
    earlier = simple_document("EARLIER", start="2026-01-04T07:00:00+01:00", activityType="running",
                              durationSeconds=1500, elapsedSeconds=2000,
                              statistics={"distanceWalkingRunning": {"sum": 5000}})
    [row] = table(get_workout(connect(tmp_path, sample_run(), earlier)), "Last 5")
    assert (row["Duration"], row["Pace"]) == ("25:00", "5:00 /km")


def test_both_strength_types_are_one_kind_and_say_that_sets_are_missing(tmp_path):
    connection = some_workouts(tmp_path)
    line = "Sets, reps and load are missing: no MacroFactor export for this day yet. Share a new export to add them."
    newer, older = get_workout(connection, workout_id="LIFT-2"), get_workout(connection, workout_id="LIFT-1")
    assert line in newer and line in older and line not in get_workout(connection, type="running")
    assert [row["ID"] for row in table(newer, "Last 5")] == ["LIFT-1"]
    assert "No earlier workout of this type." in older and "Last 5" not in older


def test_gaps_are_named(tmp_path):
    run = get_workout(connect(tmp_path, simple_document(activityType="running")))
    names = ["Average heart rate", "Zone 3+ Time", "Duration", "Effort", "Heart rate zones", "Distance", "Splits"]
    assert [name for name in names if f"{name}: not recorded" not in run.split("\n")] == []
    assert not re.search("Weather|Elevation|0:00|None", run)
    climb = get_workout(connect(tmp_path, simple_document(activityType="climbing")))
    assert climb.count("not recorded") == 5 and "Distance" not in climb and "Splits" not in climb


def test_gaps_in_the_last_five_are_dashes(tmp_path):
    earlier = simple_document("EARLIER", start="2026-01-04T07:00:00+01:00", activityType="running")
    assert table(get_workout(connect(tmp_path, sample_run(), earlier)), "Last 5") == [{
        "Date": "Sun 4 Jan 2026", "Duration": "–", "Avg HR": "–", "Zone 3+": "–", "Effort": "–", "ID": "EARLIER"}]


def test_a_real_zero_stays_zero(tmp_path):
    answer = get_workout(connect(tmp_path, sample_run(zones=heart_rate_zones(600, 1800))))
    assert "Zone 3+ Time: 0:00" in answer


def test_zones_without_any_time_are_a_gap(tmp_path):
    answer = get_workout(connect(tmp_path, sample_run(zones=heart_rate_zones(0, 0, 0, 0, 0))))
    assert "Zone 3+ Time: not recorded" in answer and "Heart rate zones: not recorded" in answer
    assert "zones cover" not in answer


def test_a_high_zone_without_a_time_makes_no_too_small_figure(tmp_path):
    answer = get_workout(connect(tmp_path, sample_run(zones=heart_rate_zones(600, 1200, 300, None))))
    assert "Zone 3+ Time: not recorded" in answer
    assert [row["Time"] for row in table(answer, "Heart rate zones (")] == ["10:00", "20:00", "5:00", "–"]


def test_only_heart_rate_zones_count(tmp_path):
    power = {"metric": "power", "source": "apple", "zones": [{"index": 4, "min": 300, "seconds": 999}]}
    answer = get_workout(connect(tmp_path, sample_run(zones=[power, *heart_rate_zones(600, 1200, 600)])))
    assert "Zone 3+ Time: 10:00" in answer and "300" not in answer


def test_zones_that_cover_little(tmp_path):
    little = get_workout(connect(tmp_path, sample_run(zones=heart_rate_zones(100, 100, 88))))
    assert "Heart rate zones cover 12% of this workout." in little
    enough = get_workout(connect(tmp_path, sample_run(zones=heart_rate_zones(1000, 1000, 160))))
    assert "zones cover" not in enough


def test_the_last_five_mark_a_zone_3_time_that_zones_cover_only_in_part(tmp_path):
    earlier = [dive("LITTLE", start="2026-01-03T07:00:00+01:00"),
               dive("MOST", 2000, 430, start="2026-01-02T07:00:00+01:00")]
    connection = connect(tmp_path, dive("LAST", 1000, 1000, 700), *earlier)
    line = "* Heart rate zones cover less than 90% of this workout, so the real Zone 3+ Time may be longer."
    answer = get_workout(connection)
    assert [(row["ID"], row["Zone 3+"]) for row in table(answer, "Last 5")] == [("LITTLE", "0:00*"), ("MOST", "0:00")]
    assert answer.endswith(f" | LITTLE\nFri 2 Jan 2026 | 45:00    | 95     | 0:00    | –      | MOST\n\n{line}\n\n"
                           "Data has arrived up to: workouts Mon 5 Jan 2026, no nutrition data yet, "
                           "no strength sessions yet.")
    little = get_workout(connection, workout_id="LITTLE")
    assert "Heart rate zones cover 1% of this workout." in little and "*" not in little


def test_calculated_zones_and_estimated_effort_are_named(tmp_path):
    run = sample_run(zones=heart_rate_zones(1200, 1200, source="computed"))
    run["workout"]["effort"] = {"estimated": 5.5}
    later = simple_document("LATER", start="2026-01-06T07:00:00+01:00", activityType="running")
    connection = connect(tmp_path, run, later)
    answer = get_workout(connection, workout_id="TEST-1")
    assert "Heart rate zones (calculated by My Workouts with today's limits)\nZone | bpm" in answer
    assert "Effort: 5.5 of 10, Apple's estimate" in answer and "your rating" not in answer
    assert table(get_workout(connection), "Last 5")[0]["Effort"] == "5.5 (est.)"


def test_steps_without_a_position_are_numbered(tmp_path):
    run = sample_run()
    run["activities"][0]["metadata"] = {"WOIntervalStepKeyPath": "first"}
    del run["activities"][1]["metadata"]
    answer = get_workout(connect(tmp_path, run))
    assert "\n\nSteps (Start counts pauses, Time doesn't)\nStep | Start | Time" in answer
    assert [row["Step"] for row in table(answer, "Steps")] == ["1", "2"]

    run["activities"][0]["activityType"] = "cycling"
    answer = get_workout(connect(tmp_path, run))
    assert "\nStep | Start | Type    | Time" in answer
    assert [row["Type"] for row in table(answer, "Steps")] == ["Cycling", "Running"]


def test_steps_without_a_start_have_no_such_column(tmp_path):
    run = sample_run()
    del run["activities"][0]["startT"]
    assert [row["Start"] for row in table(get_workout(connect(tmp_path, run)), "Steps")] == ["–", "11:00"]
    del run["activities"][1]["startT"]
    assert "warm-ups or recoveries)\nStep  | Time" in get_workout(connect(tmp_path, run))


def test_a_step_after_a_pause_starts_later_than_the_times_add_up_to(tmp_path):
    steps = table(get_workout(connect(tmp_path, interval_run())), "Steps")
    assert [(step["Step"], step["Start"], step["Time"]) for step in steps] == [
        ("1.1.1", "0:00", "10:00"), ("2.1.1", "10:00", "1:00"), ("2.1.2", "11:47", "2:00"), ("2.2.1", "13:47", "1:00"),
        ("2.2.2", "14:47", "2:00"),
    ]


def test_only_a_short_last_split_shows_its_distance(tmp_path):
    run = sample_run()
    run["splits"]["items"][0]["distanceMeters"] = 998
    assert [row["km"] for row in table(get_workout(connect(tmp_path, run)), "Splits")] == ["1", "0.42 km"]
    run["splits"]["items"][1]["distanceMeters"] = 1000
    assert [row["km"] for row in table(get_workout(connect(tmp_path, run)), "Splits")] == ["1", "2"]


@pytest.mark.parametrize(("meters", "name", "pace"), [
    (4, "4 m", "–"), (9.9, "10 m", "–"), (10, "0.01 km", "5:00 /km"),
])
def test_a_last_split_of_a_few_meters_has_no_pace(tmp_path, meters, name, pace):
    run = sample_run()
    run["splits"]["items"][1].update(distanceMeters=meters, durationSeconds=3)
    last = table(get_workout(connect(tmp_path, run)), "Splits")[-1]
    assert (last["km"], last["Time"], last["Pace"], last["Avg HR"]) == (name, "0:03", pace, "148")


def test_a_single_step_is_not_shown(tmp_path):
    run = sample_run()
    del run["activities"][1]
    answer = get_workout(connect(tmp_path, run))
    assert answer.startswith("Running, Mon") and "Steps" not in answer


def test_a_step_without_movement_has_a_distance_of_zero_and_no_pace(tmp_path):
    run = sample_run()
    run["activities"][1]["statistics"] = {"distanceWalkingRunning": {"sum": 0}, "cyclingPower": {"average": 180}}
    step = table(get_workout(connect(tmp_path, run)), "Steps")[1]
    assert (step["Distance"], step["Pace"], step["Avg HR"], step["Power"]) == ("0.00 km", "–", "–", "180 W")


def test_swims_have_pace_per_100_m(tmp_path):
    statistics = {"distanceSwimming": {"sum": 1540}}
    swim = simple_document(activityType="swimming", durationSeconds=1848, statistics=statistics)
    swim["splits"] = {"splitLengthMeters": 100, "items": [
        {"index": 1, "distanceMeters": 100, "durationSeconds": 125},
        {"index": 2, "distanceMeters": 40, "durationSeconds": 44},
    ]}
    earlier = simple_document("EARLIER", start="2026-01-04T07:00:00+01:00", activityType="swimming",
                              durationSeconds=1200, statistics={"distanceSwimming": {"sum": 1000}})
    answer = get_workout(connect(tmp_path, swim, earlier))
    assert "Distance: 1.54 km, average pace 2:00 /100 m" in answer and "/km" not in answer
    assert table(answer, "Splits") == [
        {"100 m": "1", "Time": "2:05", "Pace": "2:05 /100 m", "Avg HR": "–"},
        {"100 m": "40 m", "Time": "0:44", "Pace": "1:50 /100 m", "Avg HR": "–"},
    ]
    assert table(answer, "Last 5")[0]["Pace"] == "2:00 /100 m"


def test_a_long_workout_with_marks_keeps_to_the_limit(tmp_path):
    run = interval_run()
    run["activities"] = [{**run["activities"][0], "startT": 10 * n, "metadata": {}} for n in range(2000)]
    earlier = simple_document("LITTLE", start="2026-01-03T07:00:00+01:00", activityType="running", durationSeconds=600)
    earlier["zones"] = heart_rate_zones(20, 0, 0)
    answer = get_workout(connect(tmp_path, run, earlier))
    left_out = int(re.search(r"… (\d+) more rows\. get_workout_series", answer)[1])
    shown = len(re.findall(r"^\d+ +\| [\d:]+ +\| 10:00 ", answer, flags=re.MULTILINE))
    assert 39_900 < len(answer) <= 40_000 and shown + left_out == 2000
    assert "| 0:00*" in answer and "\n\n* Heart rate zones cover less than" in answer


def test_a_multisport_workout_has_a_distance_and_pace_per_sport_only(tmp_path):
    connection = connect(tmp_path, triathlon(), triathlon("EARLIER", start="2026-01-04T07:00:00+01:00"))
    answer = get_workout(connection)
    assert "\nDistance: one per sport, see the steps\n" in answer and "average pace" not in answer
    assert [(step["Type"], step["Distance"], step["Pace"]) for step in table(answer, "Steps")] == [
        ("Swimming", "0.75 km", "2:00 /100 m"), ("Transition", "–", "–"), ("Cycling", "20.00 km", "2:00 /km"),
        ("Running", "5.00 km", "5:00 /km"),
    ]
    assert not {"Distance", "Pace"} & set(table(answer, "Last 5")[0])


def test_a_multisport_workout_without_steps_does_not_name_them(tmp_path):
    aborted = triathlon()
    del aborted["activities"][1:]
    assert "\nDistance: one per sport\n" in get_workout(connect(tmp_path, aborted))


def test_the_steps_of_a_swim_have_pace_per_100_m(tmp_path):
    steps = [{"activityType": kind, "durationSeconds": seconds, "statistics": {"distanceSwimming": {"sum": 200}}}
             for kind, seconds in (("swimming", 240), (None, 300))]  # the second one takes the type of the workout
    swim = {**simple_document(activityType="swimming"), "activities": steps}
    paces = [step["Pace"] for step in table(get_workout(connect(tmp_path, swim)), "Steps")]
    assert paces == ["2:00 /100 m", "2:30 /100 m"]


def test_never_shows_coordinates_calories_or_raw_json(tmp_path):
    run = sample_run(routes=[{"fields": ["t", "latitude", "longitude"], "data": [[0, 12.3456, 65.4321]]}])
    calories = {"activeEnergyBurned": {"unit": "kcal", "sum": 98765}}
    run["workout"]["statistics"].update(calories)
    # The routes never reach the index, but metadata does, and it can hold anything.
    metadata = {"note": "secret-note", "place": {"latitude": 12.3456, "longitude": 65.4321}}
    run["workout"].update(averageMETs=9.75, metadata=metadata)
    for step in run["activities"]:
        step["statistics"].update(calories)
        step["metadata"].update(metadata)
    answer = get_workout(connect(tmp_path, run))
    private = ("98765", "12.3456", "65.4321", "secret-note", "{", "METs", "9.75")
    assert [text for text in private if text in answer] == []


def test_odd_values_are_gaps(tmp_path):
    run = sample_run()
    run["splits"] = {"splitLengthMeters": "long", "items": [{"index": 1, "durationSeconds": "x"}, "text"]}
    run["activities"][1].update(statistics={"heartRate": 5}, metadata={"WOIntervalStepKeyPath": 210})
    answer = get_workout(connect(tmp_path, run))
    gaps = {"Time": "–", "Pace": "–", "Avg HR": "–"}
    assert table(answer, "Splits") == [{"km": "1", **gaps}, {"km": "2", **gaps}]
    steps = table(answer, "Steps")
    assert steps[0]["Step"] == "1.1.1" and steps[0]["Avg HR"] == "130"
    assert steps[1] == {"Step": "2", "Start": "11:00", "Time": "1:00", "Distance": "–", "Pace": "–", "Avg HR": "–",
                        "Max HR": "–", "Power": "–"}


@pytest.mark.parametrize("splits", [{}, {"items": None}, {"items": "text"}, {"items": []}])
def test_splits_without_a_list_are_not_recorded(tmp_path, splits):
    assert "\n\nSplits: not recorded\n\n" in get_workout(connect(tmp_path, sample_run(splits=splits)))


@pytest.mark.parametrize(("parent", "keys", "expected"), [
    ({"a": {"b": 1.5}}, ("a", "b"), 1.5), ({"a": 0}, ("a",), 0), ({"a": "1"}, ("a",), None),
    ({"a": True}, ("a",), None), ({"a": 5}, ("a", "b"), None), ([1], ("a",), None), (None, ("a",), None),
    ({"a": 10**400}, ("a",), None), ({"a": float("inf")}, ("a",), None),
])
def test_numbers_inside_stored_json(parent, keys, expected):
    assert number(parent, *keys) == expected


@pytest.mark.parametrize(("changes", "line"), [
    ({"end": None}, "Running (2 steps), Mon 5 Jan 2026, 07:00"),
    ({"start": "2026-01-05T23:30:00+01:00", "end": "2026-01-06T00:20:00+01:00"},
     "Running (2 steps), Mon 5 Jan 2026, 23:30 to 00:20 on Tue 6 Jan 2026"),
    ({"elapsedSeconds": None}, "Duration: 40:00 active"),
    ({"durationSeconds": None}, "Duration: active time not recorded, 41:00 from start to end"),
    ({"effort": {"rated": 0}}, "Effort: 0 of 10, your rating"),
    ({"durationSeconds": None}, "Distance: 7.00 km"),
    ({"elevation": {"ascendedMeters": 0}}, "Elevation gain: 0 m"),
    ({"weather": {"temperatureCelsius": -3.6}}, "Weather: -4 °C"),
    ({"weather": {"humidityPercent": 83}}, "Weather: 83% humidity"),
])
def test_lines_with_part_of_the_figures(tmp_path, changes, line):
    run = sample_run()
    run["workout"].update(changes)
    assert line in get_workout(connect(tmp_path, run)).split("\n")


def test_an_empty_index(tmp_path):
    with pytest.raises(ReadableError) as error:
        get_workout(connect(tmp_path, sample_week()))
    assert str(error.value) == ("There are no workouts in the Health Index yet.\n"
                                "Data has arrived up to: nutrition Sun 4 Jan 2026, no workouts yet, "
                                "no strength sessions yet.")


@pytest.mark.parametrize("text", ["", "yesterday", "2026-02-30", "2026-01-05T07:00:00", "2026-W02", "20260105"])
def test_a_day_that_is_none_is_a_readable_error(text):
    with pytest.raises(ReadableError, match="start_date.*2026-01-05"):
        parse_day("start_date", text)


JAN_1, JAN_5 = "2026-01-01", "2026-01-05"
STRENGTH_EXPECTED = """\
Traditional strength training, Mon 5 Jan 2026, 09:00 to 09:52
ID: TEST-1

Average heart rate: 128 bpm
Zone 3+ Time: 4:10
Duration: 47:00 active, 52:00 from start to end
Effort: 7 of 10, your rating

Lower A (Test Program), 47:40 in MacroFactor. 4 warm-up sets not shown.
Working Sets as kg × reps @ RIR. Change: heaviest load and all reps against the last time.
Exercise     | Superset | Working Sets             | e1RM    | Last time                             | Change
Test Squat   | SS1      | 22.5 × 9 @2, 22.5 × 8 @1 | 30.8 kg | Thu 1 Jan 2026: 20 × 10 @2, 20 × 9 @1 | +2.5 kg, −2 reps
Test Push-Up | SS1      | 15 @2, 14 @1, 12 @0      | –       | Thu 1 Jan 2026: 15 @2, 12 @1          | +14 reps, +1 set
Test Curl    |          | 10 × 10 @1               | 13.7 kg | –                                     | first time

Heart rate zones (limits Apple used)
Zone | bpm              | Time
1    | under 120        | 10:00
2    | 120 to under 140 | 32:50
3    | 140 to under 155 | 3:20
4    | 155 to under 170 | 0:50
5    | 170 and up       | 0:00

Last 5 before this one with at least half of the same exercises
Date           | Session | Duration | Avg HR | Zone 3+ | Effort | Sets | Reps | ID
Thu 1 Jan 2026 | Lower A | 46:10    | 126    | 3:30    | 6      | 4    | 46   | TEST-0

Data has arrived up to: workouts Mon 5 Jan 2026, strength sessions Mon 5 Jan 2026, no nutrition data yet."""


def logged(day, exercise, *sets, **cells):
    """Rows of the Workout Log: one per (load, reps, RIR)."""
    return [strength_set(day, exercise, *one, **cells) for one in sets]


def lift_on(day, workout_id=None, **options):
    return lift(workout_id or f"LIFT-{day}", f"2026-01-{day:02d}T09:00:00+01:00", **options)


def test_the_whole_answer_of_a_strength_workout(tmp_path):
    now = {**lift("TEST-1", seconds=2820), "zones": heart_rate_zones(600, 1970, 200, 50, 0)}
    earlier = {**lift("TEST-0", "2026-01-01T09:00:00+01:00", 2770, statistics={"heartRate": {"average": 126}},
                      effort={"rated": 6}), "zones": heart_rate_zones(600, 1960, 210, 0, 0)}
    export = export_file(sessions=[
        *logged(JAN_1, "Test Squat ∈ SS1", (20, 10, 2), (20, 9, 1), duration=2800),
        *logged(JAN_1, "Test Push-Up ∈ SS1", (None, 15, 2), (None, 12, 1), duration=2800),
        *logged(JAN_5, "Test Squat ∈ SS1", *[(10, 12, None)] * 4, duration=2860, kind="Warm-Up Set"),
        *logged(JAN_5, "Test Squat ∈ SS1", (22.5, 9, 2), (22.5, 8, 1), duration=2860),
        *logged(JAN_5, "Test Push-Up ∈ SS1", (None, 15, 2), (None, 14, 1), (None, 12, 0), duration=2860),
        *logged(JAN_5, "Test Curl", (10, 10, 1), duration=2860),
    ])
    assert get_workout(connect(tmp_path, now, earlier, export)) == STRENGTH_EXPECTED


SHARE = "Share a new export to add them."
MISSING = {
    "not_logged": (export_file([quick_day(JAN_5)], sessions=[strength_set("2026-01-06")]),
                   "this workout is not logged in MacroFactor."),
    "not_reached": (export_file([quick_day(JAN_5)], sessions=[strength_set("2026-01-03")]),
                    f"MacroFactor's strength data doesn't reach past this day yet. {SHARE}"),
    "no_export": (export_file([quick_day("2026-01-03")]), f"no MacroFactor export for this day yet. {SHARE}"),
    "too_far": (export_file(sessions=[strength_set(JAN_5, duration=1810)]),
                "not linked, the durations are too far apart. This day has: Lower A, 30:10."),
    "ambiguous": (export_file(sessions=[strength_set(JAN_5), strength_set(JAN_5, duration=2990, workout=None)]),
                  "not linked, more than one match is possible. "
                  "This day has: Lower A, 50:00; Unnamed session, 49:50."),
    "no_duration": (export_file(sessions=[strength_set(JAN_5, duration=None)]),
                    "not linked, a duration is missing. This day has: Lower A, duration not recorded."),
}


@pytest.mark.parametrize("missing", MISSING)
def test_without_sets_everything_else_is_there(tmp_path, missing):
    export, text = MISSING[missing]
    answer = get_workout(connect(tmp_path, lift("A"), lift_on(2), export), workout_id="A")
    parts = answer.split("\n\n")
    assert parts[1] == ("Average heart rate: 128 bpm\nZone 3+ Time: 15:00\n"
                        "Duration: 50:00 active, 55:00 from start to end\nEffort: 7 of 10, your rating")
    assert parts[2] == f"Sets, reps and load are missing: {text}"
    assert [row["Time"] for row in table(answer, "Heart rate zones (")] == ["10:00", "25:00", "11:40", "3:20", "0:00"]
    assert [row["ID"] for row in table(answer, "Last 5 before this one, same type")] == ["LIFT-2"]
    titles = [part.split("\n")[0] for part in parts if "not linked\n" in part]
    assert titles == {"too_far": ["Lower A (Test Program), not linked"],
                      "ambiguous": ["Lower A (Test Program), not linked", "Unnamed session, not linked"],
                      "no_duration": ["Lower A (Test Program), not linked"]}.get(missing, [])


def test_the_sets_of_a_session_that_is_not_linked(tmp_path):
    export = export_file(sessions=[
        *logged(JAN_5, "Test Row", (20, 10, 2), (20, 9, 1), duration=1800),
        *logged(JAN_5, "Test Row", (10, 9, None), duration=1800, kind="Warm-Up Set")])
    answer = get_workout(connect(tmp_path, lift("A"), export))
    assert "Lower A (Test Program), not linked. 1 warm-up set not shown.\nWorking Sets as kg × reps @ RIR.\n" in answer
    assert rows_of(answer) == {
        "Test Row": {"Exercise": "Test Row", "Working Sets": "20 × 10 @2, 20 × 9 @1", "e1RM": "28.0 kg"}}


def test_a_strength_workout_without_any_export_at_all(tmp_path):
    answer = get_workout(connect(tmp_path, lift("A")))
    assert f"Sets, reps and load are missing: {MISSING['no_export'][1]}" in answer
    assert "Average heart rate: 128 bpm" in answer and "No earlier workout of this type." in answer


def test_a_later_export_changes_the_reason(tmp_path):
    first = export_file([quick_day(JAN_5)], sessions=[strength_set("2026-01-03")])
    later = export_file([quick_day(JAN_5)], sessions=[strength_set("2026-01-07")])
    assert MISSING["not_reached"][1] in get_workout(connect(tmp_path, lift("A"), first))
    assert MISSING["not_logged"][1] in get_workout(connect(tmp_path, lift("A"), first, later))


def rows_of(answer, title="Lower A"):
    """The exercises of a session's table: its title has two lines."""
    lines = next(part for part in answer.split("\n\n") if part.startswith(title)).split("\n")[2:]
    names, *rows = ([cell.strip() for cell in line.split(" | ")] for line in lines)
    return {row[0]: dict(zip(names, row, strict=True)) for row in rows}


def test_last_time_is_found_in_another_session(tmp_path):
    export = export_file(sessions=[
        *logged("2026-01-02", "Test Row", (20, 10, 2), workout="Other Program (Mix)"),
        *logged("2026-01-02", "Test Dip", (None, 8, 2), workout="Other Program (Mix)"),
        *logged("2026-01-03", "Test Curl", (10, 8, 2)),
        *logged(JAN_5, "Test Row", (20, 11, 1)), *logged(JAN_5, "Test Squat", (50, 5, 2))])
    rows = rows_of(get_workout(connect(tmp_path, lift_on(2), lift_on(3), lift_on(5), export)))
    assert (rows["Test Row"]["Last time"], rows["Test Row"]["Change"]) == (
        "Fri 2 Jan 2026: 20 × 10 @2", "same load, +1 rep")
    assert (rows["Test Squat"]["Last time"], rows["Test Squat"]["Change"]) == ("–", "first time")
    assert "Superset" not in rows["Test Row"]


def test_a_renamed_session_and_exercise_are_still_compared(tmp_path):
    export = export_file(sessions=[
        *logged("2026-01-02", "Old Test Row", (20, 10, 2), workout="Old Program (Back)"),
        *logged(JAN_5, "Test Row", (22.5, 10, 2))])
    connection = connect(tmp_path, lift_on(2), lift_on(5), export)
    assert rows_of(get_workout(connection))["Test Row"]["Change"] == "first time"
    connection.execute("INSERT INTO exercise_aliases VALUES ('old test row', 'Test Row')")
    answer = get_workout(connection)
    assert rows_of(answer)["Test Row"]["Change"] == "+2.5 kg, same reps"
    assert [row["Session"] for row in table(answer, "Last 5 before this one with at least half")] == ["Back"]


def test_the_last_five_share_half_of_the_exercises(tmp_path):
    def session(day, *names):
        return [strength_set(f"2026-01-{day:02d}", name) for name in names]

    export = export_file(sessions=[
        *session(5, "A", "B", "C"),
        *session(4, "A", "B", "D"),  # 2 of 4
        *session(3, "A", "B", "D", "E"),  # 2 of 5
        *session(2, "D", "E")])
    connection = connect(tmp_path, *(lift_on(day) for day in (2, 3, 4, 5)), export)
    title = "Last 5 before this one with at least half of the same exercises"
    assert [row["ID"] for row in table(get_workout(connection), title)] == ["LIFT-4"]
    assert "No earlier workout with at least half of the same exercises." in get_workout(connection, "LIFT-2")


def test_an_unlinked_session_is_never_the_last_time(tmp_path):
    export = export_file(sessions=[strength_set("2026-01-03"), strength_set(JAN_5)])
    answer = get_workout(connect(tmp_path, lift_on(5), export))
    assert rows_of(answer)["Test Squat"]["Change"] == "first time" and "3 Jan" not in answer


def test_one_workout_for_two_sessions(tmp_path):
    export = export_file(sessions=[
        strength_set(JAN_5, "Test Squat", duration=1800),
        strength_set(JAN_5, "Test Row", workout="Test Program (Upper A)", duration=1200)])
    answer = get_workout(connect(tmp_path, lift("A"), export))
    line = "Heart rate, zones and effort cover both sessions."
    assert shown_ids(answer) == ["A"] and answer.count(line) == 1
    assert answer.index("Effort") < answer.index(line) < answer.index("Lower A") < answer.index("Upper A") \
        < answer.index("Heart rate zones (")
    assert list(rows_of(answer, "Lower A")) == ["Test Squat"] and list(rows_of(answer, "Upper A")) == ["Test Row"]


def test_two_workouts_for_one_session(tmp_path):
    connection = connect(
        tmp_path, lift("A", seconds=1200), lift("B", "2026-01-05T09:30:00+01:00", 1200,
                                                statistics={"heartRate": {"average": 141}}),
        lift_on(6, seconds=2400),
        export_file(sessions=[strength_set(JAN_5, duration=2400), strength_set("2026-01-06", duration=2400)]))
    answer = get_workout(connection, workout_id="A")
    assert get_workout(connection, workout_id="B") == get_workout(connection, date=JAN_5) == answer
    assert shown_ids(answer) == ["A", "B"]
    assert answer.index("128 bpm") < answer.index("Heart rate zones (") < answer.index("ID: B") \
        < answer.index("141 bpm") < answer.rindex("Heart rate zones (") < answer.index("Lower A") \
        < answer.index("No earlier workout")
    assert answer.count("Lower A") == 1
    [earlier] = table(get_workout(connection), "Last 5")
    assert earlier == {
        "Date": "Mon 5 Jan 2026", "Session": "Lower A", "Duration": "40:00", "Avg HR": "135", "Zone 3+": "30:00",
        "Effort": "7 / 7", "Sets": "1", "Reps": "8", "ID": "A"}


def test_the_latest_workout_ignores_a_later_session_without_one(tmp_path):
    export = export_file(sessions=[strength_set(JAN_5), strength_set("2026-01-07")])
    assert shown_ids(get_workout(connect(tmp_path, lift("A"), export), type="strength")) == ["A"]


def test_names_with_a_line_break_or_a_pipe_stay_one_cell(tmp_path):
    odd = {"workout": "Test\nProgram (Lower | A)"}
    export = export_file(sessions=[strength_set(JAN_5, "Test\nRow | wide", **odd), strength_set(JAN_5, "|", **odd),
                                   strength_set("2026-01-02", "Test\nRow | wide", **odd)])
    answer = get_workout(connect(tmp_path, lift("A"), lift_on(2), export))
    assert "\n\nLower A (Test Program), 50:00 in MacroFactor.\n" in answer
    assert list(rows_of(answer)) == ["Test Row wide", "–"]
    assert table(answer, "Last 5")[0]["Session"] == "Lower A"


def test_a_session_with_only_warm_ups(tmp_path):
    export = export_file(sessions=[strength_set(JAN_5, kind="Warm-Up Set")])
    answer = get_workout(connect(tmp_path, lift("A"), export))
    assert "Lower A (Test Program), 50:00 in MacroFactor. 1 warm-up set not shown.\nNo Working Sets.\n\n" in answer
    assert "No earlier workout with at least half" in answer


def test_never_shows_volume(tmp_path):
    export = export_file(sessions=[strength_set(JAN_5, weight=43.21)],
                         sheets=muscle_sheets((JAN_5, {"Quads": 98.76})))
    answer = get_workout(connect(tmp_path, lift("A"), export))
    assert "43.21" in answer
    assert not re.search("volume|9876|98.76|345.68", answer, flags=re.IGNORECASE)
