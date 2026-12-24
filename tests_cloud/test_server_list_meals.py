"""list_meals: the entries of a day or a week."""
from datetime import date, timedelta

import pytest

from omni_pilot_cloud.server.answer import MAX_CHARACTERS, ReadableError
from omni_pilot_cloud.server.list_meals import list_meals
from tests_cloud.helpers import connect, export_file, food, quick_day, sample_run, sample_week

PHOTOS = "– as an amount: MacroFactor doesn't store the weight of meals logged from a photo."
JAN = [f"2026-01-{n:02d}" for n in range(32)]  # JAN[4] is the 4th


def call(tmp_path, *files, **parameters) -> str:
    return list_meals(connect(tmp_path, *files), **parameters)


def error(tmp_path, *files, **parameters) -> str:
    with pytest.raises(ReadableError) as caught:
        call(tmp_path, *files, **parameters)
    return str(caught.value)


SAMPLE = f"""\
Sun 4 Jan 2026, partly logged
Time  | Food          | Amount | Calories | Protein | Fat | Carbs
08:10 | Test Porridge | 250 g  | 310      | 12      | 6   | 50
12:45 | Test Lasagne  | –      | 590      | 43      | 24  | 52
Total |               |        | 900      | 55      | 30  | 102

{PHOTOS}

Data has arrived up to: workouts Mon 5 Jan 2026, nutrition Sun 4 Jan 2026, no strength sessions yet."""


def test_the_sample_answer(tmp_path):
    assert call(tmp_path, sample_run(), sample_week()) == SAMPLE


@pytest.mark.parametrize("parameter", ["start_date", "end_date"])
def test_one_date_is_one_day(tmp_path, parameter):
    export = export_file(foods=[food(JAN[n], f"Test Soup {n}") for n in (1, 2, 3)])
    answer = call(tmp_path, export, **{parameter: JAN[2]})
    assert "Test Soup 2" in answer and "Test Soup 1" not in answer and "Test Soup 3" not in answer


def test_a_week_has_all_entries(tmp_path):
    foods = [food(JAN[n], f"Test Dish {n} {k}", 100, time=f"{k:02d}:00", protein=1, fat=2, carbs=3)
             for n in range(1, 8) for k in range(20)]
    export = export_file(foods=foods, made=f"{JAN[7]}T23:00:00")
    answer = call(tmp_path, export, start_date=JAN[1], end_date=JAN[7])
    assert answer.count("Test Dish") == 140
    assert "fit" not in answer and PHOTOS not in answer
    assert [line for line in answer.split("\n") if line.endswith("Jan 2026")] == [
        "Thu 1 Jan 2026", "Fri 2 Jan 2026", "Sat 3 Jan 2026", "Sun 4 Jan 2026", "Mon 5 Jan 2026", "Tue 6 Jan 2026",
        "Wed 7 Jan 2026"]
    totals = [line.split() for line in answer.split("\n") if line.startswith("Total")]
    assert totals == [["Total", "|", "|", "|", "2000", "|", "20", "|", "40", "|", "60"]] * 7


def test_eight_days_are_refused(tmp_path):
    assert error(tmp_path, sample_week(), start_date=JAN[1], end_date=JAN[8]) == (
        "list_meals shows at most 7 days. Choose a shorter period.")
    assert "start_date 2026-01-03 is after end_date 2026-01-02" in error(
        tmp_path, sample_week(), start_date=JAN[3], end_date=JAN[2])


def test_days_without_food(tmp_path):
    export = export_file([quick_day(JAN[1], expenditure=2000), quick_day(JAN[2], 2100.4), quick_day(JAN[4], 300)],
                         [food(JAN[4], "Test Soup")])
    no_food = "Thu 1 Jan 2026: no food logged"
    no_entries = "Fri 2 Jan 2026: 2100 kcal logged, but no export has the single foods"
    no_data = "Sat 3 Jan 2026: no data"
    answer = call(tmp_path, export, start_date=JAN[1], end_date=JAN[4])
    assert answer.startswith(f"{no_food}\n\n{no_entries}\n\n{no_data}\n\nSun 4 Jan 2026\nTime")

    last = "Data has arrived up to: nutrition Sun 4 Jan 2026, no workouts yet, no strength sessions yet."
    nearest = "Nearest days with meals: Sun 4 Jan 2026."
    for n, text in ((1, no_food), (2, no_entries), (3, no_data)):
        assert error(tmp_path, export, start_date=JAN[n]) == f"{text}\n{nearest}\n{last}"
    assert error(tmp_path, export, start_date=JAN[2], end_date=JAN[3]) == f"{no_entries}\n{no_data}\n{nearest}\n{last}"


def test_the_nearest_days_are_on_both_sides(tmp_path):
    export = export_file(foods=[food(JAN[1]), food(JAN[4])])
    assert "Nearest days with meals: Thu 1 Jan 2026 and Sun 4 Jan 2026." in error(tmp_path, export, end_date=JAN[2])


def test_an_index_without_meals(tmp_path):
    assert error(tmp_path, sample_run()).startswith("There are no meals in the Health Index yet.\nData has arrived up")
    assert error(tmp_path, export_file([quick_day(JAN[1], 2000)]), start_date=JAN[1]) == (
        "There are no meals in the Health Index yet.\n"
        "Data has arrived up to: nutrition Thu 1 Jan 2026, no workouts yet, no strength sessions yet.")


def test_an_entry_is_one_row_whatever_its_name(tmp_path):
    export = export_file(foods=[food(JAN[1], "Test\nSoup | hot", 100), food(JAN[1], "x" * 500, 100)])
    lines = call(tmp_path, export).split("\n")
    assert len(lines) == 7  # the day, the columns, two entries, the total, an empty line, the last line
    assert [cell.strip() for cell in lines[2].split("|")][:2] == ["08:00", "Test Soup hot"]
    assert len(lines[3].split("|")[1].strip()) == 100


def test_entries_are_in_order_of_time(tmp_path):
    export = export_file(foods=[food(JAN[1], "Third", time="19:00"), food(JAN[1], "First", time="07:00"),
                                food(JAN[1], "Second", time="07:00"), food(JAN[1], "Fourth", time=None)])
    answer = call(tmp_path, export)
    names = [line.split("|")[1].strip() for line in answer.split("\n")[2:6]]
    assert names == ["First", "Second", "Third", "Fourth"]
    assert "\n–     | Fourth" in answer


def test_missing_figures_are_gaps_and_zeros_are_zeros(tmp_path):
    answer = call(tmp_path, export_file(foods=[food(JAN[1], "Test Tea", 0, grams=None, protein=0)]))
    assert "08:00 | Test Tea | –      | 0        | 0       | –   | –" in answer
    assert "Total |          |        | 0        | 0       | –   | –" in answer
    assert PHOTOS not in answer


def test_fiber_and_vitamins_are_never_shown(tmp_path):
    export = export_file(foods=[food(JAN[1], fiber=7771, **{"Iron (mg)": 7772, "Vitamin C (mg)": 7773})])
    assert "777" not in call(tmp_path, export)


def long_days(count: int, photo_on: int) -> bytes:
    """Seven days whose entries need about 130 characters each. One day has a photo meal."""
    foods = [food(JAN[n], f"{n}-{k:03d} " + "x" * 94, 100) for n in range(1, 8) for k in range(count)]
    return export_file(foods=[*foods, food(JAN[photo_on], "Test Photo", 900, grams=100, carbs=200)])


@pytest.mark.parametrize("photo_on", [1, 7])
def test_whole_days_go_when_the_answer_is_too_long(tmp_path, photo_on):
    answer = call(tmp_path, long_days(50, photo_on), start_date=JAN[1], end_date=JAN[7])
    assert len(answer) <= MAX_CHARACTERS
    shown = [n for n in range(1, 8) if f"| {n}-000 x" in answer]
    left_out = [JAN[n] for n in range(1, 8) if n not in shown]
    assert 0 < len(shown) < 7 and all(answer.count(f"| {n}-") == 50 for n in shown)
    assert (f"\n\n{len(left_out)} more days don't fit in this answer. "
            f"Ask for each by date: {', '.join(left_out)}.\n\nData has") in answer
    assert answer.count(PHOTOS) == (1 if photo_on in shown else 0)


def test_one_day_that_is_too_long_loses_its_last_entries(tmp_path):
    answer = call(tmp_path, long_days(400, 7), start_date=JAN[1])
    shown = answer.count("| 1-")
    assert len(answer) <= MAX_CHARACTERS and 200 < shown < 400
    assert f"\n… {400 - shown} more entries and the total don't fit in this answer.\n" in answer


def test_one_day_left_out_is_written_in_the_singular(tmp_path):
    foods = [food((date(2026, 1, 1) + timedelta(days=n)).isoformat(), f"{k:03d} " + "x" * 90) for n in range(2)
             for k in range(200)]
    answer = call(tmp_path, export_file(foods=foods), start_date=JAN[1], end_date=JAN[2])
    assert "\n1 more day doesn't fit in this answer. Ask for it by date: 2026-01-02.\n" in answer
