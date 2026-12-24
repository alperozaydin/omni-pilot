"""get_workout_series: the curves of one Watch Workout, read from its archived file."""
import re

import pytest

from omni_pilot_cloud.server.answer import ReadableError
from omni_pilot_cloud.server.get_workout import get_workout
from omni_pilot_cloud.server.get_workout_series import get_workout_series
from tests_cloud.helpers import archive, connect, interval_run, sample_run

EXPECTED = """\
Running, Mon 5 Jan 2026, 07:00, ID TEST-1
0:00 to 41:00 of 41:00, averages per 30 s. Paused: 20:00 to 21:00.
From  | Avg HR | Pace     | Power | Cadence
0:00  | 100    | 5:00 /km | 200 W | 170
0:30  | 101    | 6:40 /km | 201 W | 160
1:00  | 102    | 5:00 /km | 202 W | 170
1:30  | 103    | 6:40 /km | 203 W | 160
2:00  | 104    | 5:00 /km | 204 W | 170
2:30  | 105    | 6:40 /km | 205 W | 160
3:00  | 106    | 5:00 /km | 206 W | 170
3:30  | 107    | 6:40 /km | 207 W | 160
4:00  | 108    | 5:00 /km | 208 W | 170
4:30  | 109    | 6:40 /km | 209 W | 160
5:00  | 110    | 5:00 /km | 210 W | 170
5:30  | 111    | 6:40 /km | 211 W | 160
6:00  | 112    | 5:00 /km | 212 W | 170
6:30  | 113    | 6:40 /km | 213 W | 160
7:00  | 114    | 5:00 /km | 214 W | 170
7:30  | 115    | 6:40 /km | 215 W | 160
8:00  | 116    | 5:00 /km | 216 W | 170
8:30  | 117    | 6:40 /km | 217 W | 160
9:00  | 118    | 5:00 /km | 218 W | 170
9:30  | 119    | 6:40 /km | 219 W | 160
10:00 | 120    | 5:00 /km | 220 W | 170
10:30 | 121    | 6:40 /km | 221 W | 160
11:00 | 122    | 5:00 /km | 222 W | 170
11:30 | 123    | 6:40 /km | 223 W | 160
12:00 | 124    | 5:00 /km | 224 W | 170
12:30 | 125    | 6:40 /km | 225 W | 160
13:00 | 126    | 5:00 /km | 226 W | 170
13:30 | 127    | 6:40 /km | 227 W | 160
14:00 | 128    | 5:00 /km | 228 W | 170
14:30 | 129    | 6:40 /km | 229 W | 160
15:00 | 130    | 5:00 /km | 230 W | 170
15:30 | 131    | 6:40 /km | 231 W | 160
16:00 | 132    | 5:00 /km | 232 W | 170
16:30 | 133    | 6:40 /km | 233 W | 160
17:00 | 134    | 5:00 /km | 234 W | 170
17:30 | 135    | 6:40 /km | 235 W | 160
18:00 | 136    | 5:00 /km | 236 W | 170
18:30 | 137    | 6:40 /km | 237 W | 160
19:00 | 138    | 5:00 /km | 238 W | 170
19:30 | 139    | 6:40 /km | 239 W | 160
21:00 | 142    | 5:00 /km | 242 W | 170
21:30 | 143    | 6:40 /km | 243 W | 160
22:00 | 144    | 5:00 /km | 244 W | 170
22:30 | 145    | 6:40 /km | 245 W | 160
23:00 | 146    | 5:00 /km | 246 W | 170
23:30 | 147    | 6:40 /km | 247 W | 160
24:00 | 148    | 5:00 /km | 248 W | 170
24:30 | 149    | 6:40 /km | 249 W | 160
25:00 | 150    | 5:00 /km | 250 W | 170
25:30 | 151    | 6:40 /km | 251 W | 160
26:00 | 152    | 5:00 /km | 252 W | 170
26:30 | 153    | 6:40 /km | 253 W | 160
27:00 | 154    | 5:00 /km | 254 W | 170
27:30 | 155    | 6:40 /km | 255 W | 160
28:00 | 156    | 5:00 /km | 256 W | 170
28:30 | 157    | 6:40 /km | 257 W | 160
29:00 | 158    | 5:00 /km | 258 W | 170
29:30 | 159    | 6:40 /km | 259 W | 160
30:00 | 160    | 5:00 /km | 260 W | 170
30:30 | 161    | 6:40 /km | 261 W | 160
31:00 | 162    | 5:00 /km | 262 W | 170
31:30 | 163    | 6:40 /km | 263 W | 160
32:00 | 164    | 5:00 /km | 264 W | 170
32:30 | 165    | 6:40 /km | 265 W | 160
33:00 | 166    | 5:00 /km | 266 W | 170
33:30 | 167    | 6:40 /km | 267 W | 160
34:00 | 168    | 5:00 /km | 268 W | 170
34:30 | 169    | 6:40 /km | 269 W | 160
35:00 | 170    | 5:00 /km | 270 W | 170
35:30 | 171    | 6:40 /km | 271 W | 160
36:00 | 172    | 5:00 /km | 272 W | 170
36:30 | 173    | 6:40 /km | 273 W | 160
37:00 | 174    | 5:00 /km | 274 W | 170
37:30 | 175    | 6:40 /km | 275 W | 160
38:00 | 176    | 5:00 /km | 276 W | 170
38:30 | 177    | 6:40 /km | 277 W | 160
39:00 | 178    | 5:00 /km | 278 W | 170
39:30 | 179    | 6:40 /km | 279 W | 160
40:00 | 180    | 5:00 /km | 280 W | 170
40:30 | 181    | 6:40 /km | 281 W | 160

Data has arrived up to: workouts Mon 5 Jan 2026, no nutrition data yet, no strength sessions yet."""

PAUSE = [{"type": "pause", "t": 1200}, {"type": "resume", "t": 1260}]


def curve(fields, data, unit="x"):
    return {"unit": unit, "sources": [], "fields": fields, "data": data}


def run_with_curves(**changes):
    """The sample run with a made-up course. In 30 s row number r: heart rate 100 + r, power 200 + r,
    even rows 100 m and 85 steps, odd rows 75 m and 80 steps. Nothing was recorded during the pause."""
    workout = sample_run()["workout"]
    workout["statistics"] = {**workout["statistics"], "stepCount": {"unit": "count", "sum": 6500}}
    moving = [r for r in range(82) if r not in (40, 41)]
    series = {
        "heartRate": curve(["t", "value"], [[5 * k, 100 + 5 * k // 30] for k in range(492)] + [[7, "NaN"]]),
        "runningPower": curve(["t", "value"], [[3 * k, 200 + 3 * k // 30] for k in range(820)]),
        "distanceWalkingRunning": curve(
            ["t", "duration", "value"], [[30 * r, 30, 100 if r % 2 == 0 else 75] for r in moving]),
        "stepCount": curve(["t", "duration", "value"], [[30 * r, 30, 85 if r % 2 == 0 else 80] for r in moving]),
    }
    return sample_run(workout=workout, series=series, events=PAUSE, **changes)


def answer(store, tmp_path, document=None, **arguments):
    document = run_with_curves() if document is None else document
    archive(store, document)
    return get_workout_series(connect(tmp_path, sample_run()), store, "TEST-1", **arguments)


def test_the_whole_answer(store, tmp_path):
    assert answer(store, tmp_path) == EXPECTED


def test_a_part_has_finer_rows(store, tmp_path):
    text = answer(store, tmp_path, start_minute=5, end_minute=15)
    lines = text.split("\n")
    assert lines[:3] == [
        "Running, Mon 5 Jan 2026, 07:00, ID TEST-1",
        "5:00 to 15:00 of 41:00, averages per 10 s.",
        "From  | Avg HR | Pace     | Power | Cadence",
    ]
    assert lines[3] == "5:00  | 110    | 5:00 /km | 210 W | 170"
    assert lines[4] == "5:10  | 110    | 5:00 /km | 210 W | 170"
    assert lines[62] == "14:50 | 129    | 6:40 /km | 229 W | 160"
    assert lines[63:] == [
        "",
        "Distance was recorded in stretches of up to 0:30, so the pace is an even spread over them.",
        "Steps were recorded in stretches of up to 0:30, so the cadence is an even spread over them.",
        "",
        "Data has arrived up to: workouts Mon 5 Jan 2026, no nutrition data yet, no strength sessions yet.",
    ]


def test_pace_uses_active_time(store, tmp_path):
    distance = curve(["t", "duration", "value"], [[1200, 30, 100]])
    document = sample_run(series={"distanceWalkingRunning": distance}, events=[
        {"type": "pause", "t": 1220}, {"type": "resume", "t": 1260}])
    text = answer(store, tmp_path, document, metrics=["pace"])
    assert "\n20:00 | 3:20 /km\n" in text
    assert "20:30" not in text
    assert "Paused: 20:20 to 21:00." in text


def test_missing_metrics(store, tmp_path):
    heart_only = sample_run(series={"heartRate": curve(["t", "value"], [[0, 120], [10, 130]])})
    text = answer(store, tmp_path, heart_only, metrics=["power", "heart_rate"])
    assert "\nFrom  | Avg HR\n" in text
    assert "\nPower: not recorded\n" in text
    assert "Pace" not in text

    plain = answer(store, tmp_path, heart_only)
    assert "not recorded" not in plain
    with pytest.raises(ReadableError, match="none of the curves") as error:
        answer(store, tmp_path, heart_only, metrics=["power", "cadence"])
    assert str(error.value).endswith("Data has arrived up to: workouts Mon 5 Jan 2026, no nutrition data yet, "
                                     "no strength sessions yet.")
    with pytest.raises(ReadableError, match="none of the curves"):
        answer(store, tmp_path, sample_run(series={}))


def test_no_metrics_given_is_all_of_them(store, tmp_path):
    assert answer(store, tmp_path, metrics=[]) == EXPECTED
    assert answer(store, tmp_path, metrics=["cadence", "heart_rate", "cadence"]).split("\n")[2] == (
        "From  | Avg HR | Cadence")


def test_walking_in_a_strength_workout_is_no_pace_and_no_cadence(store, tmp_path):
    workout = {**sample_run()["workout"], "activityType": "traditionalStrengthTraining", "statistics": {}}
    document = sample_run(workout=workout, series={
        "heartRate": curve(["t", "value"], [[0, 100]]),
        "distanceWalkingRunning": curve(["t", "duration", "value"], [[0, 30, 40]]),
        "stepCount": curve(["t", "duration", "value"], [[0, 30, 50]]),
    })
    text = answer(store, tmp_path, document, metrics=["heart_rate", "pace", "cadence"])
    assert "\nPace: not recorded\nCadence: not recorded\n" in text
    assert text.split("\n")[2] == "From  | Avg HR"


def test_a_ride_has_cycling_power_and_cadence_even_when_steps_were_counted(store, tmp_path):
    workout = {**sample_run()["workout"], "activityType": "cycling",
               "statistics": {"distanceCycling": {"sum": 15000}, "stepCount": {"sum": 40}}}
    series = {
        "cyclingPower": curve(["t", "value"], [[0, 180], [15, 190], [30, 205]]),
        "cyclingCadence": curve(["t", "value"], [[0, 86], [15, 90], [30, 95]]),
        "distanceCycling": curve(["t", "duration", "value"], [[0, 30, 250], [30, 30, 200]]),
        "stepCount": curve(["t", "duration", "value"], [[0, 60, 40]]),
    }
    lines = answer(store, tmp_path, sample_run(workout=workout, series=series)).split("\n")
    assert lines[2:5] == ["From  | Pace     | Power | Cadence", "0:00  | 2:00 /km | 185 W | 88",
                          "0:30  | 2:30 /km | 205 W | 95"]
    assert "Steps were" not in "\n".join(lines)


def test_long_samples_are_named(store, tmp_path):
    workout = {**sample_run()["workout"], "activityType": "swimming",
               "statistics": {"distanceSwimming": {"unit": "m", "sum": 600}}}
    stretches = curve(["t", "duration", "value"], [[380 * n, 380, 100] for n in range(7)])
    text = answer(store, tmp_path, sample_run(workout=workout, series={"distanceSwimming": stretches}))
    assert "\n0:00  | 6:20 /100 m\n" in text
    assert ("\nDistance was recorded in stretches of up to 6:20, so the pace is an even spread over them.\n"
            in text)
    assert "stretches" not in answer(store, tmp_path)


def test_a_row_without_a_figure_still_shows_while_it_has_active_time(store, tmp_path):
    document = sample_run(series={"heartRate": curve(["t", "value"], [[0, 100]])})
    lines = answer(store, tmp_path, document, metrics=["heart_rate"]).split("\n")
    assert lines[3] == "0:00  | 100"
    assert lines[4] == "0:30  | –"


@pytest.mark.parametrize(("part", "text"), [
    ({"start_minute": -1}, "can't be negative"),
    ({"end_minute": -5}, "can't be negative"),
    ({"start_minute": 10, "end_minute": 10}, "before end_minute"),
    ({"start_minute": 99}, "41:00 long"),
    ({"start_minute": 41}, "41:00 long"),
    ({"start_minute": float("nan")}, "a number"),
    ({"end_minute": float("nan")}, "a number"),
    ({"end_minute": float("inf")}, "a number"),
])
def test_wrong_parts_are_readable_errors(store, tmp_path, part, text):
    with pytest.raises(ReadableError, match=re.escape(text)):
        answer(store, tmp_path, **part)


def test_an_end_beyond_the_workout_is_cut(store, tmp_path):
    text = answer(store, tmp_path, start_minute=40, end_minute=500)
    assert text.split("\n")[1] == "40:00 to 41:00 of 41:00, averages per 10 s. Paused before this part: 1:00."


def test_the_start_of_a_step_finds_it_in_the_curve(store, tmp_path):
    archive(store, interval_run())
    index = connect(tmp_path, interval_run())
    assert "\n2.2.1 | 13:47 | 1:00 " in get_workout(index)
    lines = get_workout_series(index, store, "INTERVALS", start_minute=13.79, end_minute=14.78).split("\n")
    assert lines[1] == "13:47 to 14:47 of 16:47, averages per 10 s. Paused before this part: 0:47."
    assert [line.split(" | ")[1:] for line in lines[3:9]] == [["170   ", "4:10 /km"]] * 6


@pytest.mark.parametrize(("start", "end", "pauses"), [
    (0, 12, " Paused: 10:30 to 11:17."), (11, 12, " Paused before this part: 0:30. Paused: 11:00 to 11:17."),
    (10.5, 12, " Paused: 10:30 to 11:17."), (12, 13, " Paused before this part: 0:47."), (1, 2, ""),
])
def test_pauses_are_named_inside_and_before_the_part(store, tmp_path, start, end, pauses):
    archive(store, interval_run())
    text = get_workout_series(connect(tmp_path, interval_run()), store, "INTERVALS", start_minute=start, end_minute=end)
    assert re.fullmatch(r"\S+ to \S+ of 16:47, averages per \d+ s\.(.*)", text.split("\n")[1])[1] == pauses


@pytest.mark.parametrize(("events", "pauses"), [
    ([{"type": "pause", "t": 2459.9999}], ""),  # paused right before the end, as the watch often records it
    ([{"type": "pause", "t": 1200}, {"type": "resume", "t": 1200.9}], ""),
    ([{"type": "pause", "t": 1200}, {"type": "resume", "t": 1201}], " Paused: 20:00 to 20:01."),
    ([*PAUSE, {"type": "pause", "t": 2459.9999}], " Paused: 20:00 to 21:00."),
])
def test_a_pause_of_a_fraction_of_a_second_is_not_named(store, tmp_path, events, pauses):
    text = answer(store, tmp_path, {**heart_rate_until(2460), "events": events})
    assert text.split("\n")[1] == f"0:00 to 41:00 of 41:00, averages per 30 s.{pauses}"


def heart_rate_until(seconds, **changes):
    """The sample run with a heart rate every 5 s up to and including `seconds`, and `changes` in its `workout`."""
    data = [[5 * n, 140] for n in range(int(seconds) // 5 + 1)]
    return sample_run(workout={**sample_run()["workout"], **changes}, series={"heartRate": curve(["t", "value"], data)})


def shown_rows(text):
    """The start of every row of the table."""
    return re.findall(r"^(\d+:\d\d) +\| ", text, flags=re.MULTILINE)


def test_a_row_of_a_fraction_of_a_second_is_left_out(store, tmp_path):
    text = answer(store, tmp_path, heart_rate_until(1860, elapsedSeconds=1860.25))
    assert text.split("\n")[1] == "0:00 to 31:00 of 31:00, averages per 20 s."
    assert shown_rows(text)[-1] == "30:40"
    paused = {**heart_rate_until(2460), "events": [{"type": "pause", "t": 1200.5}, {"type": "resume", "t": 1260}]}
    assert shown_rows(answer(store, tmp_path, paused))[39:41] == ["19:30", "21:00"]


@pytest.mark.parametrize(("start", "end", "rows"), [(7.3, 8.3, 6), (12.2, 32.2, 120), (14.18, 34.18, 120)])
def test_minutes_with_decimals_give_the_same_rows_as_whole_ones(store, tmp_path, start, end, rows):
    text = answer(store, tmp_path, heart_rate_until(2460), start_minute=start, end_minute=end)
    assert "averages per 10 s." in text
    assert len(shown_rows(text)) == rows


def test_a_part_has_the_sample_at_its_start_and_not_the_one_at_its_end(store, tmp_path):
    """In floating point, 4.15 * 60 is 249.00000000000003 and 8.3 * 60 is 498.00000000000006."""
    document = sample_run(series={"heartRate": curve(["t", "value"], [[249, 120], [490, 140], [498, 200]])})
    lines = answer(store, tmp_path, document, start_minute=4.15, end_minute=8.3).split("\n")
    assert lines[3] == "4:09 | 120"
    assert lines[-3] == "8:09 | 140"


@pytest.mark.parametrize(("times", "length"), [
    ({"end": "2026-01-05T07:40:00+01:00", "durationSeconds": 1800}, "40:00"),
    ({"end": "2026-01-05T07:40:00+01:00", "durationSeconds": 1800, "elapsedSeconds": 0}, "40:00"),
    ({"end": None, "durationSeconds": 1800}, "30:00"),
    ({"end": "2026-01-05T07:00:00+01:00", "durationSeconds": 1800}, "30:00"),
    ({"end": None, "durationSeconds": None}, "20:30"),
], ids=["from start to end", "elapsed time of zero", "no end", "end at the start", "no times"])
def test_the_length_of_a_workout_without_elapsed_time(store, tmp_path, times, length):
    document = heart_rate_until(600, **{"elapsedSeconds": None, **times})
    document["series"]["distanceWalkingRunning"] = curve(["t", "duration", "value"], [[1200, 30, 100]])
    text = answer(store, tmp_path, document, metrics=["heart_rate"])  # the last sample is one of the distance
    assert text.split("\n")[1].startswith(f"0:00 to {length} of {length}, ")


def test_a_part_inside_a_pause_says_so(store, tmp_path):
    text = answer(store, tmp_path, start_minute=20.25, end_minute=20.75)
    assert text == """\
Running, Mon 5 Jan 2026, 07:00, ID TEST-1
20:15 to 20:45 of 41:00, averages per 10 s. Paused before this part: 0:15. Paused: 20:15 to 20:45.

Nothing to show: the workout was paused during this part.

Data has arrived up to: workouts Mon 5 Jan 2026, no nutrition data yet, no strength sessions yet."""


def test_a_part_shorter_than_a_second_says_so(store, tmp_path):
    text = answer(store, tmp_path, start_minute=5, end_minute=5.01)
    assert "\n\nNothing to show: this part is shorter than a second.\n\n" in text and "From" not in text


def test_an_unknown_id_and_a_missing_file(store, tmp_path):
    index = connect(tmp_path, sample_run())
    with pytest.raises(ReadableError, match="No workout has the ID NOPE") as error:
        get_workout_series(index, store, "NOPE")
    assert str(error.value).endswith("Data has arrived up to: workouts Mon 5 Jan 2026, no nutrition data yet, "
                                     "no strength sessions yet.")
    with pytest.raises(ReadableError, match="archived file") as error:
        get_workout_series(index, store, "TEST-1")
    assert str(error.value).endswith("Data has arrived up to: workouts Mon 5 Jan 2026, no nutrition data yet, "
                                     "no strength sessions yet.")


def test_a_file_that_cannot_be_read_is_a_readable_error(store, tmp_path):
    store.put("archive/workouts/TEST-1.json", b"not json at all")
    with pytest.raises(ReadableError, match="can't be read") as error:
        get_workout_series(connect(tmp_path, sample_run()), store, "TEST-1")
    assert "json" not in str(error.value).lower()


def test_everything_comes_from_the_archived_file(store, tmp_path):
    newer = run_with_curves(exportedAt="2026-01-05T10:00:00+01:00")
    newer["workout"] = {**newer["workout"], "start": "2026-01-05T07:01:00+01:00",
                        "end": "2026-01-05T07:51:00+01:00", "elapsedSeconds": 3000}
    text = answer(store, tmp_path, newer)
    assert text.split("\n")[:2] == [
        "Running, Mon 5 Jan 2026, 07:01, ID TEST-1",
        "0:00 to 50:00 of 50:00, averages per 30 s. Paused: 20:00 to 21:00.",
    ]
    assert "07:00" not in text
    assert "of 41:00" not in text


def test_a_real_sized_file_is_answered_quickly(store, tmp_path):
    big = curve(["t", "value"], [[second / 2.6, 150] for second in range(20000)])
    document = sample_run(series={"heartRate": big})
    assert answer(store, tmp_path, document).count("\n") < 130


def test_a_pause_inside_a_row_leaves_pace_and_cadence_even(store, tmp_path):
    """5:00 /km (3.333 m/s) and 170 steps a minute, with nothing moved from 1214.3 to 1238.9 s (standing still).

    The samples are 2.5 s long and start 1.25 s off the rows' edges, so one crosses the pause's end and the
    edge of a 20 s row (1240 s).
    A sample across an edge of the pause holds only what was moved in its active part.
    """
    pause = (1214.3, 1238.9)
    samples = []
    for n in range(-1, 985):
        start = 1.25 + n * 2.5
        moved = 2.5 - max(0.0, min(start + 2.5, pause[1]) - max(start, pause[0]))
        if moved > 0:
            samples.append((start, moved))
    series = {
        "distanceWalkingRunning": curve(["t", "duration", "value"], [[t, 2.5, moved * 10 / 3] for t, moved in samples]),
        "stepCount": curve(["t", "duration", "value"], [[t, 2.5, moved * 170 / 60] for t, moved in samples]),
    }
    workout = {**sample_run()["workout"], "statistics": {
        **sample_run()["workout"]["statistics"], "stepCount": {"unit": "count", "sum": 6500}}}
    events = [{"type": "pause", "t": pause[0]}, {"type": "resume", "t": pause[1]}]
    text = answer(store, tmp_path, sample_run(workout=workout, series=series, events=events),
                  metrics=["pace", "cadence"], start_minute=1, end_minute=40)
    table = [line for line in text.split("\n") if re.match(r"\d+:\d\d +\| ", line)]
    assert len(table) == 117
    assert {line.split("| ", 1)[1] for line in table} == {"5:00 /km | 170"}
    assert "Paused: 20:14 to 20:39." in text
