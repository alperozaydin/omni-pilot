"""get_nutrition: days, weeks and months, and which days their averages count."""
import re
from datetime import date, timedelta

import pytest

from omni_pilot_cloud.server.answer import ReadableError
from omni_pilot_cloud.server.get_nutrition import get_nutrition
from omni_pilot_cloud.server.nutrition import average
from tests_cloud.helpers import connect, export_file, food, quick_day, sample_run, sample_week

TODAY = date(2026, 1, 5)
JAN_1, JAN_2, JAN_3, JAN_4 = (f"2026-01-0{n}" for n in range(1, 5))


def call(tmp_path, *files, today: date = TODAY, **parameters) -> str:
    return get_nutrition(connect(tmp_path, *files), today, **parameters)


def row(answer: str, start: str) -> dict[str, str]:
    """The cells of the row that starts with this text, by column."""
    lines = answer.split("\n")
    columns = [cell.strip() for cell in lines[1].split("|")]
    [line] = [line for line in lines[2:] if line.startswith(start) and "|" in line]
    return dict(zip(columns, [cell.strip() for cell in line.split("|")]))


def test_the_sample_answer(tmp_path):
    assert call(tmp_path, sample_run(), sample_week()) == """\
Nutrition from Tue 30 Dec 2025 to Mon 5 Jan 2026, by day. Targets in brackets.
Date            | Calories    | Protein   | Fat     | Carbs     | Expenditure | Weight  | Trend weight | Steps | Note
Tue 30 Dec 2025 | 2050 (2200) | 128 (140) | 70 (75) | 227 (241) | 2410        | 80.4 kg | 80.6 kg      | 8120  |
Wed 31 Dec 2025 | 2310 (2200) | 141 (140) | 82 (75) | 252 (241) | 2408        | –       | 80.6 kg      | 10450 |
Thu 1 Jan 2026  | –           | –         | –       | –         | 2405        | –       | 80.5 kg      | 6200  | \
no food logged
Fri 2 Jan 2026  | 2120 (2200) | 133 (140) | 74 (75) | 236 (241) | 2407        | 80.5 kg | 80.5 kg      | 9030  |
Sat 3 Jan 2026  | 2240 (2200) | 138 (140) | 78 (75) | 241 (241) | 2404        | 80.2 kg | 80.4 kg      | 7500  |
Sun 4 Jan 2026  | 900 (2200)  | 55 (140)  | 30 (75) | 102 (241) | 2402        | 80.1 kg | 80.4 kg      | 2100  | \
partly logged, steps so far
Mon 5 Jan 2026  | –           | –         | –       | –         | –           | –       | –            | –     | no data
Average         | 2180 (2200) | 135 (140) | 76 (75) | 239 (241) | 2406        | 80.3 kg | 80.5 kg      | 8260  |

Not in the averages of calories, macros and targets: Thu 1 Jan 2026 (no food logged), Sun 4 Jan 2026 (partly logged). \
Steps leave out Sun 4 Jan 2026.
No data: Mon 5 Jan 2026.

Data has arrived up to: workouts Mon 5 Jan 2026, nutrition Sun 4 Jan 2026, no strength sessions yet."""


def test_by_week(tmp_path):
    assert call(tmp_path, sample_run(), sample_week(), group_by="week") == """\
Nutrition from Mon 29 Dec 2025 to Mon 5 Jan 2026, daily averages by week. Targets in brackets.
Week of                 | Days   | Calories    | Protein   | Fat     | Carbs     | Expenditure | Weight  | \
Trend weight | Steps
Mon 29 Dec 2025         | 4 of 7 | 2180 (2200) | 135 (140) | 76 (75) | 239 (241) | 2406        | 80.3 kg | \
80.5 kg      | 8260
Mon 5 Jan 2026 (so far) | 0 of 1 | –           | –         | –       | –         | –           | –       | \
–            | –

Not in the averages of calories, macros and targets: Thu 1 Jan 2026 (no food logged), Sun 4 Jan 2026 (partly logged). \
Steps leave out Sun 4 Jan 2026.
No data: Mon 5 Jan 2026.
No data before Tue 30 Dec 2025.

Data has arrived up to: workouts Mon 5 Jan 2026, nutrition Sun 4 Jan 2026, no strength sessions yet."""


def test_by_month(tmp_path):
    answer = call(tmp_path, sample_week(), group_by="month")
    assert answer.startswith("Nutrition from Mon 1 Dec 2025 to Mon 5 Jan 2026, daily averages by month.")
    december, january = row(answer, "Dec 2025"), row(answer, "Jan 2026 (so far)")
    assert (december["Month"], december["Days"], december["Calories"]) == ("Dec 2025", "2 of 31", "2180 (2200)")
    assert (january["Days"], january["Calories"]) == ("2 of 5", "2180 (2200)")


FULL = {"expenditure": 2000, "target_kcal": 2000}


def test_which_days_count(tmp_path):
    export = export_file(
        [
            quick_day(JAN_1, 2000, protein=100, weight=80, trend=80, steps=8000, **FULL),
            quick_day(JAN_2, protein=900, weight=82, trend=81, steps=9000, expenditure=2300, target_kcal=9000),
            quick_day(JAN_3, 1900, protein=110, steps=10000, expenditure=2300, target_kcal=2100),
            quick_day(JAN_4, 500, protein=20, weight=81, trend=82, steps=100, expenditure=2200, target_kcal=9000),
        ],
        made=f"{JAN_4}T12:00:00",
    )
    average_row = row(call(tmp_path, export, start_date=JAN_1, end_date=JAN_4), "Average")
    assert average_row["Calories"] == "1950 (2050)"  # not 2 Jan (no food logged) nor 4 Jan (partly logged)
    assert average_row["Protein"] == "105"
    assert average_row["Expenditure"] == "2200"  # every day
    assert (average_row["Weight"], average_row["Trend weight"]) == ("81.0 kg", "81.0 kg")  # every day that has one
    assert average_row["Steps"] == "9000"  # not 4 Jan, whose steps are unfinished


def test_a_real_zero_stays_a_zero(tmp_path):
    export = export_file([quick_day(JAN_1, 2000, protein=100), quick_day(JAN_2, 0, protein=0, steps=0),
                          quick_day(JAN_3, 1000, protein=50)])
    answer = call(tmp_path, export, start_date=JAN_1, end_date=JAN_3)
    assert (row(answer, "Fri 2 Jan")["Calories"], row(answer, "Fri 2 Jan")["Steps"]) == ("0", "0")
    assert (row(answer, "Average")["Calories"], row(answer, "Average")["Protein"]) == ("1000", "50")
    assert "Note" not in row(answer, "Average") and "Not in the averages" not in answer


def test_one_day_has_no_average(tmp_path):
    answer = call(tmp_path, sample_week(), start_date=JAN_4, end_date=JAN_4)
    assert answer.startswith("Nutrition from Sun 4 Jan 2026 to Sun 4 Jan 2026, by day. Targets in brackets.\n")
    assert row(answer, "Sun 4 Jan 2026")["Note"] == "partly logged, steps so far"
    assert "Average" not in answer and "averages" not in answer and "leave out" not in answer


def test_only_unfinished_steps_are_left_out(tmp_path):
    export = export_file([quick_day(JAN_3, 2000, steps=8000), quick_day(JAN_4, 1900, steps=300)],
                         made=f"{JAN_4}T22:00:00")
    answer = call(tmp_path, export, start_date=JAN_3, end_date=JAN_4)
    assert "\n\nSteps leave out Sun 4 Jan 2026.\n" in answer and "Not in the averages" not in answer


def test_a_long_past_start_begins_at_the_first_data(tmp_path):
    answer = call(tmp_path, sample_week(), start_date="2000-01-01")
    assert answer.startswith("Nutrition from Tue 30 Dec 2025 to Mon 5 Jan 2026, by day.")
    assert len(re.findall(r"^\w{3} \d+ \w{3} \d{4} +\|", answer, flags=re.MULTILINE)) == 7
    assert "\nNo data: Mon 5 Jan 2026.\nNo data before Tue 30 Dec 2025.\n" in answer


def test_food_logged_ahead(tmp_path):
    ahead = export_file([quick_day(JAN_4, 2000)], [food("2026-01-06", kcal=400)])
    answer = call(tmp_path, ahead)
    assert answer.startswith("Nutrition from Sun 4 Jan 2026 to Tue 6 Jan 2026, by day.")
    assert row(answer, "Tue 6 Jan 2026")["Calories"] == "400"


def planned_meal() -> bytes:
    """Made on Sun 4 Jan at 13:00, with breakfast for Monday logged ahead."""
    days = [quick_day(day, 2400, protein=140, expenditure=2400) for day in (JAN_1, JAN_2, JAN_3)]
    return export_file([*days, quick_day(JAN_4, 900, protein=30, expenditure=2400)],
                       [food(JAN_4, kcal=900, protein=30), food("2026-01-05", kcal=400, protein=10)],
                       made=f"{JAN_4}T13:00:00")


def test_food_logged_ahead_is_not_in_the_averages(tmp_path):
    answer = call(tmp_path, planned_meal(), today=date(2026, 1, 4))
    assert row(answer, "Mon 5 Jan 2026")["Calories"] == "400"
    assert (row(answer, "Average")["Calories"], row(answer, "Average")["Protein"]) == ("2400", "140")
    assert "Not in the averages of calories, macros and targets: Sun 4 Jan 2026 to Mon 5 Jan 2026 (partly logged)." in \
        answer


def test_so_far_is_the_week_of_today_also_with_food_logged_ahead(tmp_path):
    answer = call(tmp_path, planned_meal(), today=date(2026, 1, 4), group_by="week")
    assert row(answer, "Mon 29 Dec 2025 (so far)")["Days"] == "3 of 7"
    assert row(answer, "Mon 5 Jan 2026")["Week of"] == "Mon 5 Jan 2026"
    assert row(answer, "Mon 5 Jan 2026")["Days"] == "0 of 1"


def many_days(count: int) -> bytes:
    """`count` days up to 4 Jan. The first has 3000 kcal, the others 2000."""
    days = [date(2026, 1, 4) - timedelta(days=n) for n in range(count - 1, -1, -1)]
    return export_file([quick_day(day.isoformat(), 2000 if n else 3000) for n, day in enumerate(days)])


@pytest.mark.parametrize("count", [50, 51, 91])
def test_fifty_rows(tmp_path, count):
    answer = call(tmp_path, many_days(count), start_date="2025-01-01", end_date=JAN_4)
    first = date(2026, 1, 4) - timedelta(days=count - 1)
    assert len(re.findall(r"^\w{3} \d+ \w{3} \d{4} +\|", answer, flags=re.MULTILINE)) == 50
    assert row(answer, "Average")["Calories"] == f"{2000 + 1000 / count:.0f}"
    if count == 50:
        assert "left out" not in answer
        return
    note = {51: "1 earlier day is left out, but the averages count it. For it, ",
            91: "41 earlier days are left out, but the averages count them. For them, "}[count]
    cut = first + timedelta(days=count - 51)
    assert f"\n{note}call again with start_date={first}, end_date={cut}\n" in answer
    earlier = call(tmp_path, many_days(count), start_date=first.isoformat(), end_date=cut.isoformat())
    assert len(re.findall(r"^\w{3} \d+ \w{3} \d{4} +\|", earlier, flags=re.MULTILINE)) == count - 50


def test_fifty_weeks(tmp_path):
    answer = call(tmp_path, many_days(400), start_date="2024-01-01", group_by="week")
    weeks = re.findall(r"^(Mon \d+ \w{3} \d{4}).*\|", answer, flags=re.MULTILINE)
    assert len(weeks) == 50 and weeks[-1] == "Mon 5 Jan 2026"
    note = re.search(r"\n(\d+) earlier weeks are left out\. For them, call again with start_date=(\S+), "
                     r"end_date=(\S+), group_by=week\n", answer)
    earlier = call(tmp_path, many_days(400), start_date=note[2], end_date=note[3], group_by="week")
    found = re.findall(r"^(Mon \d+ \w{3} \d{4}).*\|", earlier, flags=re.MULTILINE)
    assert len(found) == int(note[1]) and not set(found) & set(weeks)


def test_no_data_in_the_period_names_the_nearest_days(tmp_path):
    export = export_file([quick_day(JAN_1, 2000), quick_day(JAN_4, 2000)])

    def error(**parameters) -> str:
        with pytest.raises(ReadableError) as caught:
            call(tmp_path, export, **parameters)
        text, last = str(caught.value).split("\n")
        assert last == "Data has arrived up to: nutrition Sun 4 Jan 2026, no workouts yet, no strength sessions yet."
        return text

    assert error(start_date=JAN_2, end_date=JAN_3) == (
        "No nutrition data from Fri 2 Jan 2026 to Sat 3 Jan 2026. "
        "Nearest days with data: Thu 1 Jan 2026 and Sun 4 Jan 2026.")
    assert error(start_date="2025-12-01", end_date="2025-12-02") == (
        "No nutrition data from Mon 1 Dec 2025 to Tue 2 Dec 2025. Nearest days with data: Thu 1 Jan 2026.")
    assert error(end_date="0001-01-05").startswith("No nutrition data from Mon 1 Jan 1 to Fri 5 Jan 1.")
    assert error(today=date(2026, 3, 1)) == (
        "No nutrition data from Mon 23 Feb 2026 to Sun 1 Mar 2026. Nearest days with data: Sun 4 Jan 2026.")


def test_only_nutrition_in_the_index(tmp_path):
    assert call(tmp_path, sample_week()).endswith(
        "\n\nData has arrived up to: nutrition Sun 4 Jan 2026, no workouts yet, no strength sessions yet.")


def test_no_nutrition_in_the_index(tmp_path):
    with pytest.raises(ReadableError) as error:
        call(tmp_path, sample_run())
    assert str(error.value) == ("There is no nutrition data in the Health Index yet.\n"
                                "Data has arrived up to: workouts Mon 5 Jan 2026, no nutrition data yet, "
                                "no strength sessions yet.")


def test_vitamins_and_fiber_are_never_shown(tmp_path):
    hidden = {"Fiber (g)": 7771, "Vitamin C (mg)": 7772, "Iron (mg)": 7773, "Sodium (mg)": 7774}
    export = export_file([quick_day(JAN_3, 2000, **hidden)], [food(JAN_3, kcal=2000, **hidden)])
    for group_by in ("day", "week", "month"):
        assert "777" not in call(tmp_path, export, group_by=group_by)


def test_average():
    assert average([1, None, 3]) == 2
    assert average([None]) is None and average([]) is None
    assert average([0, 0]) == 0
