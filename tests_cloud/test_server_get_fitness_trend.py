"""get_fitness_trend: VO₂max, resting heart rate and trend weight by week or month."""
import re
from datetime import date, timedelta

import pytest

from omni_pilot_cloud.server.answer import ReadableError
from omni_pilot_cloud.server.get_fitness_trend import get_fitness_trend
from tests_cloud.helpers import connect, export_file, quick_day, sample_week, simple_document

TODAY = date(2026, 1, 5)
BOTH = "VO₂max in ml/kg/min, resting heart rate in bpm. Both exist only on days with a Watch Workout."


def workout(workout_id: str, start: str, vo2max: float | None = None, resting: float | None = None, **parts) -> dict:
    athlete = {"vo2Max": vo2max, "restingHeartRate": resting}
    return {**simple_document(workout_id, start=start), **parts,
            "athlete": {key: value for key, value in athlete.items() if value is not None}}


WORKOUTS = [
    workout("A", "2026-01-02T07:00:00+01:00", 41.0, 58),
    workout("B", "2026-01-02T18:00:00+01:00", 42.0, 56),
    workout("C", "2026-01-04T08:00:00+01:00", 43.0, 57),
]


def call(tmp_path, *files, today: date = TODAY, **parameters) -> str:
    return get_fitness_trend(connect(tmp_path, *files), today, **parameters)


def rows(answer: str) -> dict[str, list[str]]:
    """The other cells of each row, by its first one."""
    table = answer.split("\n\n")[0].split("\n")[2:]
    return {cells[0].strip(): [cell.strip() for cell in cells[1:]] for cells in (line.split("|") for line in table)}


def test_by_week(tmp_path):
    assert call(tmp_path, *WORKOUTS, sample_week()) == f"""\
Fitness trend from Mon 29 Dec 2025 to Mon 5 Jan 2026, averages by week
Week of                 | VO₂max | Resting HR | Trend weight
Mon 29 Dec 2025         | 42.5   | 57         | 80.5 kg
Mon 5 Jan 2026 (so far) | –      | –          | –

{BOTH}
Weeks without a figure: VO₂max 1 of 2, resting heart rate 1 of 2, trend weight 1 of 2.
No data before Tue 30 Dec 2025.

Data has arrived up to: workouts Sun 4 Jan 2026, nutrition Sun 4 Jan 2026, no strength sessions yet."""


def test_the_default_is_26_weeks_or_6_months(tmp_path):
    old = workout("OLD", "2024-01-01T07:00:00+01:00", 40.0, 60)
    weeks = call(tmp_path, old, *WORKOUTS)
    assert weeks.startswith("Fitness trend from Mon 14 Jul 2025 to Mon 5 Jan 2026, averages by week\n")
    assert len(rows(weeks)) == 26 and "No data before" not in weeks
    months = call(tmp_path, old, *WORKOUTS, group_by="month")
    assert months.startswith("Fitness trend from Fri 1 Aug 2025 to Mon 5 Jan 2026, averages by month\nMonth ")
    assert len(rows(months)) == 6


def test_a_later_workout_without_a_value_does_not_hide_the_earlier_one(tmp_path):
    answer = call(tmp_path, workout("A", "2026-01-02T07:00:00+01:00", 41.0, 58),
                  workout("B", "2026-01-02T18:00:00+01:00", resting=50), sample_week())
    assert rows(answer)["Mon 29 Dec 2025"] == ["41.0", "50", "80.5 kg"]


def test_an_old_workout_exported_late_keeps_its_own_day(tmp_path):
    late = workout("LATE", "2025-12-16T07:00:00+01:00", 39.0, 61, exportedAt="2026-01-05T09:30:00+01:00")
    answer = rows(call(tmp_path, *WORKOUTS, late))
    assert answer["Mon 15 Dec 2025"] == ["39.0", "61"]
    assert answer["Mon 29 Dec 2025"] == ["42.5", "57"]


def test_by_month(tmp_path):
    answer = call(tmp_path, *WORKOUTS, sample_week(), group_by="month")
    assert rows(answer) == {"Dec 2025": ["–", "–", "80.6 kg"], "Jan 2026 (so far)": ["42.5", "57", "80.5 kg"]}


def test_a_week_without_a_figure_has_gaps(tmp_path):
    answer = call(tmp_path, workout("OLD", "2025-12-16T07:00:00+01:00", 40.0, 60), *WORKOUTS)
    assert list(rows(answer)) == ["Mon 15 Dec 2025", "Mon 22 Dec 2025", "Mon 29 Dec 2025", "Mon 5 Jan 2026 (so far)"]
    assert rows(answer)["Mon 22 Dec 2025"] == ["–", "–"]


def test_gaps_are_counted_per_metric(tmp_path):
    """An AI client tends to leave rows without a figure out of its own table. The line tells it what it leaves out."""
    old = workout("OLD", "2025-12-16T07:00:00+01:00", 40.0)
    weeks = call(tmp_path, old, *WORKOUTS, sample_week())
    assert "\nWeeks without a figure: VO₂max 2 of 4, resting heart rate 3 of 4, trend weight 3 of 4.\n" in weeks
    months = call(tmp_path, *WORKOUTS, sample_week(), group_by="month")
    assert "\nMonths without a figure: VO₂max 1 of 2, resting heart rate 1 of 2.\n" in months
    january = call(tmp_path, *WORKOUTS, start_date="2026-01-01", group_by="month")
    assert "without a figure" not in january


def test_only_trend_weight_needs_no_workout(tmp_path):
    answer = call(tmp_path, sample_week())
    assert rows(answer)["Mon 29 Dec 2025"] == ["80.5 kg"]
    assert "\n\nVO₂max: not recorded in this period.\nResting heart rate: not recorded in this period.\n" in answer
    assert "Watch Workout" not in answer
    assert answer.endswith("Data has arrived up to: nutrition Sun 4 Jan 2026, no workouts yet, "
                           "no strength sessions yet.")


def test_metrics(tmp_path):
    files = (*WORKOUTS, sample_week())
    everything = call(tmp_path, *files)
    assert call(tmp_path, *files, metrics=[]) == call(tmp_path, *files, metrics=None) == everything
    assert call(tmp_path, *files, metrics=["trend_weight", "resting_heart_rate", "vo2max", "vo2max"]) == everything

    vo2max = call(tmp_path, *files, metrics=["vo2max"])
    assert "\nWeek of                 | VO₂max\nMon 29 Dec 2025         | 42.5\n" in vo2max
    assert "\n\nVO₂max in ml/kg/min. It exists only on days with a Watch Workout.\n" in vo2max
    assert "No data before Fri 2 Jan 2026." in vo2max  # the weight goes back further, but nobody asked for it
    resting = call(tmp_path, *files, metrics=["resting_heart_rate", "trend_weight"])
    assert "\n\nResting heart rate in bpm. It exists only on days with a Watch Workout.\n" in resting
    weight = call(tmp_path, *files, metrics=["trend_weight"])
    assert "Watch Workout" not in weight and "not recorded" not in weight

    missing = call(tmp_path, *WORKOUTS, metrics=["vo2max", "trend_weight"])
    assert "\nTrend weight: not recorded in this period.\n" in missing and "| Trend weight" not in missing


@pytest.mark.parametrize(("files", "parameters", "text"), [
    ((*WORKOUTS, sample_week()), {"start_date": "2025-11-05", "end_date": "2025-11-12"},
     "No VO₂max, resting heart rate or trend weight from Mon 3 Nov 2025 to Sun 16 Nov 2025."),
    ((*WORKOUTS, sample_week()), {"today": date(2026, 9, 1), "metrics": ["trend_weight"], "start_date": "2026-08-31"},
     "No trend weight from Mon 31 Aug 2026 to Tue 1 Sep 2026."),
    ((sample_week(),), {"metrics": ["vo2max", "resting_heart_rate"], "group_by": "month"},
     "No VO₂max or resting heart rate from Fri 1 Aug 2025 to Mon 5 Jan 2026."),
])
def test_nothing_recorded_is_a_readable_error(tmp_path, files, parameters, text):
    with pytest.raises(ReadableError) as error:
        call(tmp_path, *files, **parameters)
    first, last = str(error.value).split("\n")
    assert first == text
    assert last.startswith("Data has arrived up to: ")


def test_a_long_past_start_begins_at_the_first_data(tmp_path):
    answer = call(tmp_path, *WORKOUTS, sample_week(), start_date="2000-01-01")
    assert list(rows(answer)) == ["Mon 29 Dec 2025", "Mon 5 Jan 2026 (so far)"]
    assert "\nNo data before Tue 30 Dec 2025.\n" in answer


def test_fifty_rows(tmp_path):
    days = [quick_day((date(2026, 1, 5) - timedelta(weeks=n)).isoformat(), trend=80 + n) for n in range(60)]
    answer = call(tmp_path, export_file(days), start_date="2024-01-01", metrics=["trend_weight"])
    shown = rows(answer)
    assert len(shown) == 50 and shown["Mon 5 Jan 2026 (so far)"] == ["80.0 kg"]
    note = re.search(r"\n10 earlier weeks are left out\. For them, call again with start_date=(\S+), end_date=(\S+), "
                     r'group_by=week, metrics=\["trend_weight"\]\n', answer)
    earlier = rows(call(tmp_path, export_file(days), start_date=note[1], end_date=note[2], metrics=["trend_weight"]))
    assert len(earlier) == 10 and not set(earlier) & set(shown)


def test_a_figure_only_in_the_rows_left_out_is_still_no_missing_one(tmp_path):
    days = [quick_day((date(2026, 1, 5) - timedelta(weeks=n)).isoformat(), trend=80) for n in range(60)]
    answer = call(tmp_path, export_file(days), workout("OLD", "2024-12-01T07:00:00+01:00", 40.0),
                  start_date="2024-01-01", metrics=["vo2max", "trend_weight"])
    assert "| VO₂max | Trend weight\n" in answer and "not recorded" not in answer


def test_a_workout_dated_tomorrow_is_in_the_default_period(tmp_path):
    answer = call(tmp_path, workout("AHEAD", "2026-01-12T00:30:00+13:00", 44.0), today=date(2026, 1, 11))
    assert rows(answer) == {"Mon 12 Jan 2026": ["44.0"]}


def test_calories_burned_are_never_shown(tmp_path):
    burned = workout("BURNED", "2026-01-02T07:00:00+01:00", 41.0, 58)
    burned["workout"]["statistics"] = {"activeEnergyBurned": {"unit": "kcal", "sum": 7771}}
    assert "777" not in call(tmp_path, burned)
