"""The tool get_micronutrients: the text of the answer. `test_micronutrients.py` has the figures and the days."""
from __future__ import annotations

import json
import sqlite3
from datetime import date, timedelta

import pytest

from omni_pilot.enricher import USDA_NUTRIENT_MAP
from omni_pilot_cloud import FOOD_FILES, RANGES_KEY, RECIPES_KEY, SUPPLEMENTS_KEY
from omni_pilot_cloud.config_files import refuse_config, replace_config
from omni_pilot_cloud.food_catalog import read_food_files, update_catalog
from omni_pilot_cloud.micronutrients import analyze_periods
from omni_pilot_cloud.open_problems import (
    FOOD_FILE,
    FOOD_KINDS,
    Affected,
    Problem,
    config_problem_id,
    food_file_problem_id,
)
from omni_pilot_cloud.server.answer import MAX_CHARACTERS, ReadableError
from omni_pilot_cloud.server.formats import one_line
from omni_pilot_cloud.server.get_micronutrients import get_micronutrients
from tests_cloud.helpers import connect, export_file, food, food_files, quick_day

TODAY = date(2026, 1, 5)
ARRIVED = "Data has arrived up to: nutrition Mon 5 Jan 2026, no workouts yet, no strength sessions yet."


def back(days: int) -> str:
    return (TODAY - timedelta(days=days)).isoformat()


def eaten(name: str, *days: int, grams: float = 100) -> list[dict]:
    """This much of a food on each of these days, counted back from today."""
    return [food(back(one), name, grams=grams) for one in days]


def ranges_of(connection: sqlite3.Connection) -> dict:
    [content] = connection.execute("SELECT content_json FROM config_files WHERE source_key = ?",
                                   (RANGES_KEY,)).fetchone()
    return json.loads(content)


def set_ranges(connection: sqlite3.Connection, only: tuple[str, ...] = (), **changes: dict) -> None:
    """Change fields of these nutrients, and keep `only` some nutrients."""
    ranges = ranges_of(connection)
    for key, fields in changes.items():
        ranges["nutrients"][key].update(fields)
    if only:
        ranges["nutrients"] = {key: ranges["nutrients"][key] for key in only}
    replace_config(connection, RANGES_KEY, ranges, '"e"')


def set_missing(connection: sqlite3.Connection, key: str) -> None:
    connection.execute("UPDATE config_files SET state = 'missing', content_json = NULL WHERE source_key = ?", (key,))


def of_bread(tmp_path, nutrients: dict[str, float], supplements: dict | None = None,
             **changes: dict) -> sqlite3.Connection:
    """100 g of bread on each of the last 28 days, so each figure is the one given here, plus the supplement."""
    files = food_files({"Test Bread": {"nutrients": nutrients}})
    connection = connect(tmp_path, export_file(foods=eaten("Test Bread", *range(28))), food=files)
    replace_config(connection, SUPPLEMENTS_KEY, supplements or {}, '"e"')
    set_ranges(connection, **changes)
    return connection


def rows(answer: str) -> dict[str, list[str]]:
    """The cells after the name, by nutrient, in the order of the answer."""
    lines = answer.split("\n\n")[0].splitlines()
    [header] = [number for number, line in enumerate(lines) if line.startswith("Nutrient ")]  # the title has 1 or 2
    cells = [[cell.strip() for cell in line.split("|")] for line in lines[header + 1:]]
    return {name: rest for name, *rest in cells}


def readable_error(connection: sqlite3.Connection, nutrients: list[str] | None = None, start: str | None = None,
                   end: str | None = None) -> ReadableError:
    with pytest.raises(ReadableError) as raised:
        get_micronutrients(connection, TODAY, nutrients, start, end)
    return raised.value


def test_the_sample_answer(tmp_path):
    zeros = {"vitamin_c_mg": 0, "calcium_mg": 0, "iron_mg": 0}
    foods = {
        "bread": {"nutrients": {**zeros, "sodium_mg": 900, "iron_mg": 12}},
        "feta": {"nutrients": {**zeros, "sodium_mg": 530, "calcium_mg": 1000}},
        "olives": {"nutrients": {**zeros, "sodium_mg": 270}},
        "salmon": {"nutrients": {**zeros, "sodium_mg": 240, "vitamin_d_mcg": 1}},
        "peppers": {"nutrients": {**zeros, "sodium_mg": 240, "vitamin_c_mg": 99.5}},
        **{name: {"nutrients": {**zeros, "sodium_mg": 240}} for name in ("rice", "soup", "beans")},
        "lentil salad": {"text": "lentil salad"},  # never looked up
    }
    log = [row for name in list(foods)[:-1] for row in eaten(name, *range(1, 20))]  # 17 Dec to 4 Jan
    log += [*eaten("lentil salad", 15, grams=185), *eaten("bread", 65)]
    connection = connect(tmp_path, export_file(foods=log), food=food_files(foods))
    replace_config(connection, SUPPLEMENTS_KEY, {"vitamin_d_mcg": 5}, '"e"')
    set_ranges(connection, ("vitamin_c_mg", "vitamin_d_mcg", "calcium_mg", "iron_mg", "sodium_mg"))
    assert get_micronutrients(connection, TODAY) == """\
5 nutrients from food and supplements, per day, up to Mon 5 Jan 2026.
Each is averaged over its own number of fully logged days.
Nutrient  | Per day                           | Target  | Share | Status           | Period        | Supplement
Sodium    | 2900 mg                           | 1500 mg | 193%  | above limit      | 7 days        |
Vitamin D | at least 6 mcg (USDA data: 12.3%) | 20 mcg  | 30%   | far below target | 19 of 28 days | 5 mcg
Vitamin C | 99.5 mg                           | 110 mg  | 90%   | below target     | 7 days        |
Calcium   | 1000 mg                           | 1000 mg | 100%  | ok               | 7 days        |
Iron      | 12 mg                             | 11 mg   | 109%  | ok               | 19 of 28 days |

Sodium: 2900 mg a day is above the limit of 2300 mg. Most from: bread 31%, feta 18%, olives 9%.
"At least" means that some of the foods eaten weren't counted or that USDA has no value for them, so the true \
amount can only be higher. "USDA data" is the share of the food, by weight, that has a value.

7 days: Mon 29 Dec 2025 to Sun 4 Jan 2026.
Left out: Mon 5 Jan 2026 (no data).

28 days: only 19 fully logged days in the last 56 days: Wed 17 Dec 2025 to Sun 4 Jan 2026.
Left out: Tue 11 Nov 2025 to Tue 16 Dec 2025, Mon 5 Jan 2026 (no data).
Not counted: lentil salad (lookup failed), 1.2% of the food by weight.

Data has arrived up to: nutrition Sun 4 Jan 2026, no workouts yet, no strength sessions yet."""


def test_all_35_nutrients_those_off_target_first(tmp_path):
    connection = of_bread(tmp_path, {
        "sodium_mg": 3000, "phosphorus_mg": 5000,  # above limit: 200% and 909%
        "vitamin_c_mg": 11, "iron_mg": 1.1, "potassium_mg": 1600,  # 10%, 10% and 40%
        "calcium_mg": 900, "fiber_g": 18,  # 90% and 60%
        "zinc_mg": 15.4, "vitamin_k_mcg": 70,  # 110% and 100%
        "copper_mg": 1,
    }, copper_mg={"ai": 0})
    found = rows(get_micronutrients(connection, TODAY))
    assert len(found) == 35
    assert list(found)[:2] == ["Sodium", "Phosphorus"]
    unknown = [name for name, cells in found.items() if cells[0].startswith("at least 0 ")]
    assert len(unknown) == 25
    assert unknown == [one["name"] for one in ranges_of(connection)["nutrients"].values() if one["name"] in unknown]
    # 10% twice: as in the ranges. Without a share, last of its status.
    assert list(found)[2:] == [*unknown, "Vitamin C", "Iron", "Potassium", "Fiber", "Calcium", "Vitamin K", "Zinc",
                               "Copper"]
    assert found["Copper"] == ["1 mg", "0 mg", "–", "ok", "7 days"]
    assert "Supplement" not in get_micronutrients(connection, TODAY)


def test_every_status(tmp_path):
    amounts = {"vitamin_c_mg": 110, "calcium_mg": 999.9, "zinc_mg": 6.9, "sodium_mg": 2300.1}
    files = food_files({"Test Bread": {"nutrients": amounts}})
    connection = connect(tmp_path, export_file(foods=eaten("Test Bread", 20)), food=files)
    set_ranges(connection, (*amounts, "fiber_g"), **{key: {"averaging_period_days": 28} for key in amounts})
    assert {name: (cells[0], cells[3]) for name, cells in rows(get_micronutrients(connection, TODAY)).items()} == {
        "Sodium": ("2300.1 mg", "above limit"), "Zinc": ("6.9 mg", "far below target"),
        "Calcium": ("999.9 mg", "below target"), "Vitamin C": ("110 mg", "ok"), "Fiber": ("–", "no data")}


@pytest.mark.parametrize(("nutrients", "supplements", "changes", "line"), [
    ({"sodium_mg": 2300}, {"sodium_mg": 600.25}, {},
     "Sodium: 2900.2 mg a day is above the limit of 2300 mg. Most from: Test Bread 79%, supplement 21%."),
    ({"magnesium_mg": 500}, {"magnesium_mg": 400}, {"magnesium_mg": {"ul": 250.75}},
     "Magnesium: 400 mg a day from supplements is above the limit of 250.75 mg, which covers only supplements."),
    ({"vitamin_a_mcg": 5000, "retinol_mcg": 3000}, {"vitamin_a_mcg": 200}, {},
     "Vitamin A: 3200 mcg of retinol a day is above the limit of 3000 mcg, which covers only retinol. "
     "Most from: Test Bread 94%, supplement 6%."),
], ids=["daily average", "supplements", "retinol"])
def test_the_three_kinds_of_limit(tmp_path, nutrients, supplements, changes, line):
    answer = get_micronutrients(of_bread(tmp_path, nutrients, supplements, **changes), TODAY)
    assert line in answer.splitlines()
    assert answer.count("the limit of") == 1
    assert next(iter(rows(answer).values()))[3] == "above limit"


def test_food_alone_is_never_above_a_limit_for_supplements(tmp_path):
    answer = get_micronutrients(of_bread(tmp_path, {"magnesium_mg": 900, "vitamin_a_mcg": 9000}), TODAY)
    assert "limit" not in answer
    assert rows(answer)["Vitamin A"][:4] == ["9000 mcg", "850 mcg", "1058%", "ok"]


def test_a_limit_names_the_three_largest_sources(tmp_path):
    names = ("Test Bread", "Test Feta", "Test Olives", "Test Soup")
    amounts = dict(zip(names, (1000, 700, 600, 500)))
    files = food_files({name: {"nutrients": {"sodium_mg": amount}} for name, amount in amounts.items()})
    log = [row for name in names for row in eaten(name, 0)]
    answer = get_micronutrients(connect(tmp_path, export_file(foods=log), food=files), TODAY)
    assert "Most from: Test Bread 36%, Test Feta 25%, Test Olives 21%.\n" in answer


@pytest.mark.parametrize(("eaten_mg", "target", "cells"), [
    (109.96, 110, ["110 mg", "110 mg", "100%", "ok"]),
    (109.94, 110, ["109.9 mg", "110 mg", "99%", "below target"]),
    # Rounded to two decimals, as the analysis gives it, it is 109.95, which would read as 110.
    (109.9499, 110, ["109.9 mg", "110 mg", "99%", "below target"]),
    (54.9, 110, ["54.9 mg", "110 mg", "49%", "far below target"]),
    (55, 110, ["55 mg", "110 mg", "50%", "below target"]),
    (109.6, 110, ["109.6 mg", "110 mg", "99%", "below target"]),
    (2.3, 0.1, ["2.3 mg", "0.1 mg", "2300%", "ok"]),  # 2299.9999999999995 for Python
    (2.7, 2.725, ["2.7 mg", "2.73 mg", "99%", "below target"]),
    (0.04, 110, ["0 mg", "110 mg", "0%", "far below target"]),
    (5, 0, ["5 mg", "0 mg", "–", "ok"]),
    (0, 0, ["0 mg", "0 mg", "–", "ok"]),
])
def test_amount_share_and_status_agree(tmp_path, eaten_mg, target, cells):
    connection = of_bread(tmp_path, {"vitamin_c_mg": eaten_mg}, vitamin_c_mg={"rda": target})
    assert rows(get_micronutrients(connection, TODAY))["Vitamin C"][:4] == cells


@pytest.mark.parametrize(("eaten_mg", "text"), [
    (40.04, None),
    (40.0502, "Zinc: 40.1 mg a day is above the limit of 40 mg. Most from: Test Bread 100%."),  # 40.05, read as 40
])
def test_a_figure_at_the_limit_agrees_with_the_status(tmp_path, eaten_mg, text):
    answer = get_micronutrients(of_bread(tmp_path, {"zinc_mg": eaten_mg}), TODAY)
    amount, _, _, status, _ = rows(answer)["Zinc"]
    assert (amount, status) == (("40 mg", "ok") if text is None else ("40.1 mg", "above limit"))
    assert ("the limit of" in answer) is (text is not None)
    assert text is None or text in answer


def test_retinol_at_the_limit_agrees_with_the_status(tmp_path):
    connection = of_bread(tmp_path, {"vitamin_a_mcg": 900, "retinol_mcg": 40.0502}, vitamin_a_mcg={"ul": 40})
    assert "Vitamin A: 40.1 mcg of retinol a day is above the limit of 40 mcg" in get_micronutrients(connection, TODAY)


def test_at_least_only_below_target(tmp_path):
    """The second food has no value for anything but vitamin C."""
    files = food_files({
        "Test Bread": {"nutrients": {"vitamin_c_mg": 10, "calcium_mg": 1000, "zinc_mg": 7, "sodium_mg": 2400}},
        "Test Tea": {"nutrients": {"vitamin_c_mg": 1}}})
    log = [*eaten("Test Bread", *range(28)), *eaten("Test Tea", *range(28))]
    connection = connect(tmp_path, export_file(foods=log), food=files)
    answer = get_micronutrients(connection, TODAY)
    found = rows(answer)
    assert [found[name][0] for name in ("Vitamin C", "Calcium", "Zinc", "Sodium", "Potassium")] == [
        "11 mg", "1000 mg", "at least 7 mg (USDA data: 50%)", "2400 mg", "at least 0 mg (USDA data: 0%)"]
    explained = '"At least" means that some of the foods eaten weren\'t counted or that USDA has no value for them'
    assert explained in answer

    set_ranges(connection, ("vitamin_c_mg", "calcium_mg", "sodium_mg"))
    assert "at least" not in get_micronutrients(connection, TODAY).lower()


def test_the_share_of_usda_data(tmp_path):
    files = food_files({"Test Bread": {"nutrients": {"zinc_mg": 7, "calcium_mg": 1000}}, "Test Tea": {"nutrients": {}}})
    log = [*eaten("Test Bread", 0), *eaten("Test Tea", 0, grams=300)]
    found = rows(get_micronutrients(connect(tmp_path, export_file(foods=log), food=files), TODAY))
    assert [found[name][0] for name in ("Zinc", "Potassium", "Calcium")] == [
        "at least 7 mg (USDA data: 25%)", "at least 0 mg (USDA data: 0%)", "1000 mg"]


def test_no_share_of_usda_data_without_any_weight(tmp_path):
    files = food_files({"Test Bread": {"nutrients": {"zinc_mg": 7}}})
    connection = connect(tmp_path, export_file(foods=eaten("Test Bread", 0, grams=None)), food=files)
    assert rows(get_micronutrients(connection, TODAY))["Zinc"][0] == "at least 0 mg"


@pytest.mark.parametrize(("doubtful", "line"), [
    (99, None),  # 9.9%
    (100, "Uncertain: 10% of the calories, most from Test Feta (weak match)."),
    (109, "Uncertain: 10% of the calories, most from Test Feta (weak match)."),
])
def test_doubts_are_named_from_10_percent_of_the_calories(tmp_path, doubtful, line):
    files = food_files({"Test Bread": {"nutrients": {"iron_mg": 1}},
                        "Test Feta": {"nutrients": {"iron_mg": 1}, "confidence": "weak"}})
    log = [food(back(0), "Test Bread", 1000 - doubtful), food(back(0), "Test Feta", doubtful)]
    answer = get_micronutrients(connect(tmp_path, export_file(foods=log), food=files), TODAY)
    [short, long] = [part.splitlines() for part in answer.split("\n\n")[-3:-1]]
    assert ([one for one in short if "Uncertain" in one] == [one for one in long if "Uncertain" in one]
            == ([line] if line else []))


def test_exactly_10_percent_that_python_puts_just_below(tmp_path):
    files = food_files({"Test Bread": {"nutrients": {}}, "Test Feta": {"nutrients": {}, "confidence": "weak"}})
    log = [food(back(0), "Test Feta", 0.7), food(back(0), "Test Feta", 0.2), food(back(0), "Test Bread", 8.1)]
    connection = connect(tmp_path, export_file(foods=log), food=files)
    assert analyze_periods(connection, TODAY).periods[0].doubts.kcal_pct < 10
    assert "Uncertain: 10% of the calories" in get_micronutrients(connection, TODAY)


def test_the_three_most_uncertain_foods_are_named(tmp_path):
    weak = {"nutrients": {"iron_mg": 1}, "confidence": "weak"}
    files = food_files({name: weak for name in ("Test Feta", "Test Wrap", "Test Lasagne", "Test |\nSoup")})
    log = [food(back(0), "Test Feta", 100), food(back(0), "Test Wrap", 200), food(back(0), "Test |\nSoup", 400),
           food(back(0), "Test Lasagne", 300, grams=100, protein=45, fat=25, carbs=70),  # a photo meal
           *eaten("Test Cookie", 0)]
    answer = get_micronutrients(connect(tmp_path, export_file(foods=log), food=files), TODAY)
    [_, uncounted, doubts] = answer.split("\n\n")[-2].splitlines()
    assert uncounted.startswith("Not counted: Test Cookie")
    assert doubts == ("Uncertain: 100% of the calories, most from Test Soup (weak match), "
                      "Test Lasagne (weak match, estimated weight), Test Wrap (weak match).")


def test_an_uncertain_food_without_calories_is_not_named(tmp_path):
    """None of the uncertain calories are from it."""
    weak = {"nutrients": {"iron_mg": 1}, "confidence": "weak"}
    log = [food(back(0), "Test Feta", 300), food(back(0), "Test Tea", 0)]
    connection = connect(tmp_path, export_file(foods=log), food=food_files({"Test Feta": weak, "Test Tea": weak}))
    assert "most from Test Feta (weak match).\n" in get_micronutrients(connection, TODAY)


def test_foods_that_were_not_counted(tmp_path):
    files = food_files({
        "Test Bread": {"nutrients": {"iron_mg": 1}}, "Test Bun": {"text": "bun"}, "Test Cake": {"text": "cake"},
        "Test Shake": {"text": "shake", "not_found": True}, "Water": {"text": "skip"}})  # the cookie has no text yet
    log = [*eaten("Test Bread", *range(28)), *eaten("Water", 0), *eaten("Test Shake", 1, grams=50),
           *eaten("Test Cake", 1, grams=25), *eaten("Test Bun", 1, 2, grams=50), *eaten("Test Cookie", 20)]
    connection = connect(tmp_path, export_file(foods=log), food=files)
    [_, _, short, long, _] = get_micronutrients(connection, TODAY).split("\n\n")
    assert short.splitlines() == [
        "7 days: Tue 30 Dec 2025 to Mon 5 Jan 2026.",
        "Not counted: Test Bun (lookup failed), Test Cake (lookup failed), Test Shake (not in USDA), "
        "20% of the food by weight."]
    assert long.splitlines() == [
        "28 days: Tue 9 Dec 2025 to Mon 5 Jan 2026.",
        "Not counted: Test Bun (lookup failed), Test Cake (lookup failed), Test Cookie (not translated), "
        "Test Shake (not in USDA), 9% of the food by weight."]


def test_hundreds_of_foods_that_were_not_counted(tmp_path):
    """As before the first lookup."""
    names = [f"{number:03} ".ljust(120, "x") for number in range(400)]
    files = food_files({"Test Bread": {"nutrients": {"iron_mg": 1}}})
    log = [*eaten("Test Bread", 0), *(row for name in names for row in eaten(name, 0))]
    answer = get_micronutrients(connect(tmp_path, export_file(foods=log), food=files), TODAY)
    assert len(answer) < MAX_CHARACTERS
    assert len(rows(answer)) == 35
    for section in answer.split("\n\n")[-3:-1]:
        assert section.count("xxx…") == 30
        assert "029 x" in section and "030 x" not in section
        assert section.endswith(" and 370 more, 99.8% of the food by weight.")


def test_notes_that_do_not_fit_are_named_and_no_row_is_cut(tmp_path):
    names = [f"{number:03} ".ljust(120, "x") for number in range(40)]
    log = [row for day in range(0, 60, 2) for row in eaten("Test Bread", day)]
    log += [row for name in names for row in eaten(name, 0)]
    connection = connect(tmp_path, export_file(foods=log),
                         food=food_files({"Test Bread": {"nutrients": {"iron_mg": 1}}}))
    set_ranges(connection, **{key: {"averaging_period_days": 1 + number, "name": "|\n" + "y" * 5000}
                              for number, key in enumerate(ranges_of(connection)["nutrients"])})
    answer = get_micronutrients(connection, TODAY)
    assert len(answer) <= MAX_CHARACTERS
    assert answer.split("\n\n")[0].count("y…") == 35
    [note] = [part for part in answer.split("\n\n") if "fit in this answer" in part]
    assert note.startswith("The notes on the averages of ") and note.endswith(
        ", 34 days, 35 days don't fit in this answer.")
    assert answer.split("\n\n")[1].startswith('"At least"') and answer.split("\n\n")[2].startswith("1 day: ")


def test_too_few_days(tmp_path):
    files = food_files({"Test Bread": {"nutrients": {"iron_mg": 1, "vitamin_c_mg": 1}}})
    connection = connect(tmp_path, export_file([quick_day(back(3), 2000)], eaten("Test Bread", 0, 2, 5, 40)),
                         food=files)
    answer = get_micronutrients(connection, TODAY)
    assert rows(answer)["Vitamin C"][4] == "3 of 7 days"
    assert rows(answer)["Iron"][4] == "4 of 28 days"
    [_, _, short, long, _] = answer.split("\n\n")
    assert short.splitlines() == [
        "7 days: only 3 fully logged days in the last 14 days: Wed 31 Dec 2025 to Mon 5 Jan 2026.",
        "Left out: Tue 23 Dec 2025 to Tue 30 Dec 2025, Thu 1 Jan 2026, Sun 4 Jan 2026 (no data), "
        "Fri 2 Jan 2026 (only its total is known)."]
    # The data begins 40 days back, so no more were looked at.
    assert long.startswith("28 days: only 4 fully logged days in the last 41 days: Wed 26 Nov 2025 to Mon 5 Jan 2026.")


def test_a_single_day(tmp_path):
    connection = of_bread(tmp_path, {"iron_mg": 1}, vitamin_c_mg={"averaging_period_days": 1})
    connection.execute("DELETE FROM daily_nutrition_logs WHERE date < ?", (back(0),))
    answer = get_micronutrients(connection, TODAY)
    assert rows(answer)["Vitamin C"][4] == "1 day" and rows(answer)["Zinc"][4] == "1 of 7 days"
    assert "\n1 day: Mon 5 Jan 2026.\n" in answer
    assert "\n7 days: only 1 fully logged day in the last 1 day: Mon 5 Jan 2026.\n" in answer


def test_a_period_without_days(tmp_path):
    files = food_files({"Test Bread": {"nutrients": {"iron_mg": 1}}})
    connection = connect(tmp_path, export_file(foods=eaten("Test Bread", 20, 30)), food=files)
    replace_config(connection, SUPPLEMENTS_KEY, {"zinc_mg": 5.5}, '"e"')
    answer = get_micronutrients(connection, TODAY)
    found = rows(answer)
    assert found["Zinc"] == ["–", "14 mg", "–", "no data", "0 of 7 days", "5.5 mg"]
    assert found["Iron"] == ["1 mg", "11 mg", "9%", "far below target", "2 of 28 days", ""]
    assert [cells[3] for cells in found.values()][-29:] == ["no data"] * 29
    [short] = [part for part in answer.split("\n\n") if part.startswith("7 days")]
    assert short.splitlines() == ["7 days: no fully logged day in the last 14 days.",
                                  "Left out: Tue 23 Dec 2025 to Mon 5 Jan 2026 (no data)."]


def test_supplements_missing_or_broken(tmp_path):
    connection = of_bread(tmp_path, {"iron_mg": 1}, {"iron_mg": 5})
    answer = get_micronutrients(connection, TODAY)
    assert "supplements.yaml" not in answer and rows(answer)["Iron"][-1] == "5 mg"
    set_missing(connection, SUPPLEMENTS_KEY)
    lines = get_micronutrients(connection, TODAY).splitlines()
    assert "supplements.yaml is missing in S3, so supplements aren't counted." in lines
    assert "Supplement" not in lines[2]
    replace_config(connection, SUPPLEMENTS_KEY, {"iron_mg": 0}, '"e"')  # listed, so it is shown
    found = rows(get_micronutrients(connection, TODAY))
    assert (found["Iron"][-1], found["Zinc"][-1]) == ("0 mg", "")
    refuse_config(connection, SUPPLEMENTS_KEY, "line 1: unknown nutrient")
    lines = get_micronutrients(connection, TODAY).splitlines()
    assert "supplements.yaml can't be used, so supplements aren't counted." in lines
    assert lines[0] == "35 nutrients from food, per day, up to Mon 5 Jan 2026."


@pytest.mark.parametrize(("asked", "names"), [
    (["Vitamin B12 (Cobalamin)"], ["Vitamin B12 (Cobalamin)"]),
    (["vitaminb12"], ["Vitamin B12 (Cobalamin)"]),
    ([" COBALAMIN "], ["Vitamin B12 (Cobalamin)"]),
    (["EPA+DHA"], ["Omega-3 (EPA + DHA)"]),
    (["omega 3"], ["Omega-3 (ALA)", "Omega-3 (EPA + DHA)"]),
    (["Omega-3 (ALA)"], ["Omega-3 (ALA)"]),
    (["iron", "Iron", "Vitamin C"], ["Vitamin C", "Iron"]),  # each once, in the order of the ranges
])
def test_the_names_of_nutrients(tmp_path, asked, names):
    connection = of_bread(tmp_path, {})
    assert list(rows(get_micronutrients(connection, TODAY, asked))) == names


def test_a_full_name_wins_over_a_part_of_another(tmp_path):
    connection = of_bread(tmp_path, {}, zinc_mg={"name": "Iron (Zinc)"})
    assert list(rows(get_micronutrients(connection, TODAY, ["iron"]))) == ["Iron"]
    assert list(rows(get_micronutrients(connection, TODAY, ["zinc"]))) == ["Iron (Zinc)"]


@pytest.mark.parametrize("asked", ["Vitamin Q", "", "()", "Vitamin", "x" * 10_000],
                         ids=["unknown", "empty", "no letters", "only a part", "very long"])
def test_an_unknown_nutrient_names_those_there_are(tmp_path, asked):
    connection = of_bread(tmp_path, {})
    with pytest.raises(ReadableError) as raised:
        get_micronutrients(connection, TODAY, ["Iron", asked])
    text = str(raised.value)
    assert text.startswith(f'There is no nutrient "{one_line(asked, 50)}". There are: Vitamin A, Vitamin C, ')
    assert text.endswith("Tryptophan, Valine.") and "Data has arrived" not in text
    assert raised.value.reason == "unknown_nutrient"


def test_a_nutrient_with_its_foods(tmp_path):
    amounts = {"Test Olives": 20, "Test Bread": 40, "Test Soup": 10, "Test Feta": 30}
    files = food_files({name: {"nutrients": {"vitamin_c_mg": amount}} for name, amount in amounts.items()})
    log = [row for name in amounts for row in eaten(name, *range(28))]
    connection = connect(tmp_path, export_file(foods=log), food=files)
    replace_config(connection, SUPPLEMENTS_KEY, {"vitamin_c_mg": 100}, '"e"')
    assert get_micronutrients(connection, TODAY, ["Vitamin C"]) == f"""\
1 nutrient from food and supplements, per day, up to Mon 5 Jan 2026.
It is averaged over its own number of fully logged days.
Nutrient  | Per day | Target | Share | Status | Period | Supplement
Vitamin C | 200 mg  | 110 mg | 181%  | ok     | 7 days | 100 mg

Vitamin C: most from Test Bread 20%, Test Feta 15%, Test Olives 10%.

7 days: Tue 30 Dec 2025 to Mon 5 Jan 2026.

{ARRIVED}"""


def test_the_foods_follow_the_order_of_the_rows(tmp_path):
    connection = of_bread(tmp_path, {"vitamin_c_mg": 110, "iron_mg": 1})
    answer = get_micronutrients(connection, TODAY, ["Vitamin C", "Iron"])
    assert answer.startswith("2 nutrients from food and supplements, per day, up to Mon 5 Jan 2026.\n"
                             "Each is averaged over its own number of fully logged days.\n")
    assert answer.split("\n\n")[1] == ("Iron: most from Test Bread 100%.\n"
                                       "Vitamin C: most from Test Bread 100%.")


def test_a_custom_food_is_one_food(tmp_path):
    files = food_files({"Test Bread": {"nutrients": {"iron_mg": 2}}},
                       {"salad": {"foods": ["Test Salad"], "ingredients": {11: 1, 12: 1}}},
                       {11: {"nutrients": {"iron_mg": 4}}, 12: {"nutrients": {"iron_mg": 8}}})
    log = [*eaten("Test Bread", 0), *eaten("Test Salad", 0)]
    connection = connect(tmp_path, export_file(foods=log), food=files)
    replace_config(connection, SUPPLEMENTS_KEY, {}, '"e"')
    assert "Iron: most from Test Salad 75%, Test Bread 25%." in get_micronutrients(
        connection, TODAY, ["Iron"]).splitlines()


@pytest.mark.parametrize("supplements", [{}, {"vitamin_d_mcg": 5}, {"vitamin_d_mcg": 20}])
@pytest.mark.parametrize(("nutrients", "line"), [
    ({}, "Vitamin D: no known amount from food."), ({"vitamin_d_mcg": 0}, "Vitamin D: none from food.")])
def test_a_nutrient_that_no_food_has(tmp_path, nutrients, line, supplements):
    """A value that USDA lacks isn't zero, also when the supplement alone reaches the target."""
    answer = get_micronutrients(of_bread(tmp_path, nutrients, supplements), TODAY, ["Vitamin D"])
    assert line in answer.splitlines()
    assert "most from" not in answer and answer.count("from food.") == 1


@pytest.mark.parametrize("grams", [100, None], ids=["one food without a value", "no food has a weight"])
def test_no_known_amount_when_the_data_is_incomplete(tmp_path, grams):
    files = food_files({"Test Bread": {"nutrients": {"vitamin_d_mcg": 0}}, "Test Tea": {"nutrients": {}}})
    log = [row for name in ("Test Bread", "Test Tea") for row in eaten(name, 0, grams=grams)]
    answer = get_micronutrients(connect(tmp_path, export_file(foods=log), food=files), TODAY, ["Vitamin D"])
    assert "Vitamin D: no known amount from food." in answer.splitlines()


def test_a_nutrient_without_a_counted_day_has_no_line_about_foods(tmp_path):
    files = food_files({"Test Bread": {"nutrients": {"iron_mg": 1, "vitamin_c_mg": 1}}})
    connection = connect(tmp_path, export_file(foods=eaten("Test Bread", 20)), food=files)
    replace_config(connection, SUPPLEMENTS_KEY, {}, '"e"')
    answer = get_micronutrients(connection, TODAY, ["Iron", "Vitamin C"])
    assert rows(answer)["Vitamin C"][3] == "no data"
    assert "Iron: most from Test Bread 100%." in answer and "Vitamin C: " not in answer

    error = readable_error(connection, ["Vitamin C"])
    assert str(error).startswith("No day from Tue 23 Dec 2025 to Mon 5 Jan 2026 has foods that can be counted")
    assert "\nData has arrived up to: " in str(error) and error.reason == "no_days"


def test_the_sources_of_a_limit_are_named_once(tmp_path):
    connection = of_bread(tmp_path, {"sodium_mg": 2300, "vitamin_a_mcg": 5000, "retinol_mcg": 3000},
                          {"sodium_mg": 600, "vitamin_a_mcg": 200, "magnesium_mg": 400})
    answer = get_micronutrients(connection, TODAY, ["Sodium", "Vitamin A", "Magnesium"])
    assert answer.split("\n\n")[1].splitlines() == [
        "Magnesium: 400 mg a day from supplements is above the limit of 350 mg, which covers only supplements.",
        "Sodium: 2900 mg a day is above the limit of 2300 mg.",
        "Vitamin A: 3200 mcg of retinol a day is above the limit of 3000 mcg, which covers only retinol. "
        "Most from: Test Bread 94%, supplement 6%.",
        "Magnesium: no known amount from food.",
        "Sodium: most from Test Bread 79%.",
        "Vitamin A: most from Test Bread 96%.",
    ]


@pytest.mark.parametrize(("eaten_mcg", "share"), [(2, "under 1%"), (3, "1%")])  # 0.4% and 0.6%
def test_a_small_share_of_a_food_is_never_zero(tmp_path, eaten_mcg, share):
    connection = of_bread(tmp_path, {"b12_cobalamin_mcg": eaten_mcg}, {"b12_cobalamin_mcg": 500})
    assert f"Vitamin B12 (Cobalamin): most from Test Bread {share}." in get_micronutrients(
        connection, TODAY, ["Vitamin B12"]).splitlines()


def test_a_small_share_of_a_limit_is_never_zero(tmp_path):
    answer = get_micronutrients(of_bread(tmp_path, {"sodium_mg": 2}, {"sodium_mg": 3000}), TODAY)
    assert "Most from: supplement 100%, Test Bread under 1%." in answer


def test_the_overview_has_no_foods(tmp_path):
    connection = of_bread(tmp_path, {"iron_mg": 1, "sodium_mg": 3000})
    answer = get_micronutrients(connection, TODAY)
    assert "most from" not in answer and "from food." not in answer  # neither "none" nor "no known amount"
    assert "Sodium: 3000 mg a day is above the limit of 2300 mg. Most from: Test Bread 100%." in answer
    assert get_micronutrients(connection, TODAY, []) == answer  # an empty list counts as not given


def test_a_food_with_a_bar_or_a_line_break_keeps_its_line(tmp_path):
    odd = "Test |\nBread"
    connection = connect(tmp_path, export_file(foods=eaten(odd, 0)),
                         food=food_files({odd: {"nutrients": {"zinc_mg": 5}}}))
    set_ranges(connection, zinc_mg={"name": "Zi|nc\nor not"})
    assert "Zi nc or not: most from Test Bread 100%." in get_micronutrients(
        connection, TODAY, ["zinc or not"]).splitlines()
    assert ", Zi nc or not, " in str(readable_error(connection, ["Vitamin Q"]))


def test_ranges_missing(tmp_path):
    connection = of_bread(tmp_path, {})
    set_missing(connection, RANGES_KEY)
    error = readable_error(connection, ["Vitamin Q"])
    assert str(error) == str(readable_error(connection)) and str(error).endswith(ARRIVED)
    assert error.reason == "no_targets"


FILES = food_files({"Test Bread": {"nutrients": {"iron_mg": 1}}, "Water": {"text": "skip"}})
BREAD = export_file(foods=eaten("Test Bread", 0))


@pytest.mark.parametrize(("export", "files", "change", "reason", "begin", "arrived"), [
    (BREAD, FILES, lambda index: set_missing(index, RANGES_KEY), "no_targets",
     "reference_ranges.yaml is missing in S3, so there are no targets. Run make edit-config", ARRIVED),
    (BREAD, FILES, lambda index: refuse_config(index, RANGES_KEY, "line 3: unknown nutrient"), "no_targets",
     "reference_ranges.yaml can't be used (line 3: unknown nutrient), so there are no targets.", ARRIVED),
    (BREAD, {**FILES, RECIPES_KEY: b"a: 5"}, None, "no_catalog", "The foods can't be looked at until", ARRIVED),
    (None, FILES, None, "no_data", "There is no nutrition data in the Health Index yet.", "No data has arrived yet."),
    (export_file(foods=eaten("Water", 0)), FILES, None, "no_days", "No day from Mon 5 Jan 2026", ARRIVED),
], ids=["ranges missing", "ranges invalid", "no catalog", "no data", "no days"])
def test_every_reason_for_no_figures_has_the_age_of_the_data(tmp_path, export, files, change, reason, begin, arrived):
    connection = connect(tmp_path, *([export] if export else []), food=files)
    if change:
        change(connection)
    error = readable_error(connection)
    text, last = str(error).rsplit("\n", 1)
    assert text.startswith(begin)
    assert (last, error.reason) == (arrived, reason)


def test_a_food_name_with_a_bar_or_a_line_break_keeps_its_cell(tmp_path):
    odd, bad = "Test |\nBread", "Test\r\n| Cake"
    files = food_files({odd: {"nutrients": {"sodium_mg": 5000}}})
    log = [*eaten(odd, *range(28)), *eaten(bad, 0)]
    connection = connect(tmp_path, export_file(foods=log), food=files)
    set_ranges(connection, zinc_mg={"name": "Zi|nc\nor not"})
    answer = get_micronutrients(connection, TODAY)
    assert "Most from: Test Bread 100%.\n" in answer
    assert "Not counted: Test Cake (not translated), " in answer
    assert "Zi nc or not" in rows(answer)
    assert len(rows(answer)) == 35 and all(len(cells) == 6 for cells in rows(answer).values())


# Certain days


def of_foods(tmp_path, foods: dict[str, dict[str, float]], *days: int, supplements: dict | None = None,
             more: tuple[dict, ...] = ()) -> sqlite3.Connection:
    """100 g of each food, with these nutrients, on each of these days. `more` are other rows of the Food Log."""
    files = food_files({name: {"nutrients": nutrients} for name, nutrients in foods.items()})
    log = [row for name in foods for row in eaten(name, *days)]
    connection = connect(tmp_path, export_file(foods=[*log, *more]), food=files)
    replace_config(connection, SUPPLEMENTS_KEY, supplements or {}, '"e"')
    return connection


def partly_logged(tmp_path, *days: int) -> sqlite3.Connection:
    """300 of 2400 kcal on each of these days. Only the last one counts as partly logged."""
    export = export_file([quick_day(back(one), expenditure=2400) for one in days], eaten("Test Bread", *days))
    return connect(tmp_path, export, food=food_files({"Test Bread": {"nutrients": {"iron_mg": 1}}}))


def test_the_answer_for_one_day(tmp_path):
    foods = {"carrots": {"vitamin_a_mcg": 480, "retinol_mcg": 0}, "eggs": {"vitamin_a_mcg": 210, "retinol_mcg": 200},
             "feta": {"vitamin_a_mcg": 90, "retinol_mcg": 90, "vitamin_d_mcg": 1}}
    connection = of_foods(tmp_path, foods, *range(3), supplements={"vitamin_d_mcg": 5})
    day = back(1)
    assert get_micronutrients(connection, TODAY, ["vitamin a", "vitamin d"], day, day) == """\
2 nutrients from food and supplements, per day, on Sun 4 Jan 2026.
Nutrient  | Per day                           | Target  | Share | Status       | Limit                   | Supplement
Vitamin D | at least 6 mcg (USDA data: 33.3%) | 20 mcg  | 30%   | too few days | 100 mcg                 | 5 mcg
Vitamin A | 780 mcg                           | 850 mcg | 91%   | too few days | 3000 mcg (retinol only) |

Vitamin D: most from feta 17%.
Vitamin A: most from carrots 62%, eggs 27%, feta 12%.
"Too few days": a status needs 28 fully logged days. Fewer don't show whether intake is enough.
"At least" means that some of the foods eaten weren't counted or that USDA has no value for them, so the true amount \
can only be higher. "USDA data" is the share of the food, by weight, that has a value.

Data has arrived up to: nutrition Mon 5 Jan 2026, no workouts yet, no strength sessions yet."""


def test_the_title_of_named_days(tmp_path):
    def title(connection: sqlite3.Connection, start: int, end: int) -> str:
        return get_micronutrients(connection, TODAY, None, back(start), back(end)).splitlines()[0]

    connection = of_foods(tmp_path, {"Test Bread": {"iron_mg": 1}}, 0, 1, 2, 5)
    every = "35 nutrients from food and supplements, per day, "
    assert title(connection, 2, 0) == (
        f"{every}average of 3 fully logged days from Sat 3 Jan 2026 to Mon 5 Jan 2026.")
    assert title(connection, 5, 3) == (  # the days asked for, not only the one that counts
        f"{every}average of 1 fully logged day from Wed 31 Dec 2025 to Fri 2 Jan 2026.")
    assert title(connection, 1, 1) == f"{every}on Sun 4 Jan 2026."

    connection = partly_logged(tmp_path, 0, 1)
    assert title(connection, 0, 0) == f"{every}on Mon 5 Jan 2026 (partly logged)."
    assert title(connection, 1, 0) == (
        f"{every}average of 1 fully logged day from Sun 4 Jan 2026 to Mon 5 Jan 2026.")
    assert "\nLeft out: Mon 5 Jan 2026 (partly logged)." in get_micronutrients(
        connection, TODAY, None, back(1), back(0))


@pytest.mark.parametrize(("days", "vitamin_c", "iron"), [
    (6, "too few days", "too few days"), (7, "ok", "too few days"), (28, "ok", "far below target")])
def test_exactly_enough_days_give_a_status(tmp_path, days, vitamin_c, iron):
    connection = of_foods(tmp_path, {"Test Bread": {"vitamin_c_mg": 110, "iron_mg": 1}}, *range(40))
    answer = get_micronutrients(connection, TODAY, None, back(days - 1), back(0))
    found = rows(answer)
    assert (found["Vitamin C"][3], found["Iron"][3]) == (vitamin_c, iron)
    assert ("too few days" in answer.lower()) is (days < 28)


def test_a_partly_logged_day_alone_has_no_status(tmp_path):
    """Not even with an Averaging Period of one day, because a status needs fully logged ones."""
    connection = partly_logged(tmp_path, 0, 1)
    set_ranges(connection, ("iron_mg",), iron_mg={"averaging_period_days": 1})
    sentence = '"Too few days": a status needs 1 fully logged day. Fewer don\'t show whether intake is enough.'
    answer = get_micronutrients(connection, TODAY, None, back(0), back(0))
    assert rows(answer)["Iron"][3] == "too few days" and sentence in answer.splitlines()
    answer = get_micronutrients(connection, TODAY, None, back(1), back(1))
    assert rows(answer)["Iron"][3] == "below target" and "too few days" not in answer.lower()


@pytest.mark.parametrize(("changes", "nutrients", "days", "needed"), [
    ({}, None, 1, "7 or 28 fully logged days, depending on the nutrient"),
    ({"zinc_mg": {"averaging_period_days": 14}}, None, 1, "7, 14 or 28 fully logged days, depending on the nutrient"),
    ({}, None, 7, "28 fully logged days"),  # those of 7 days have a status
    ({}, ["Zinc"], 1, "7 fully logged days"),
], ids=["two lengths", "three lengths", "only one without a status", "only the nutrients asked for"])
def test_the_sentence_about_too_few_days(tmp_path, changes, nutrients, days, needed):
    connection = of_foods(tmp_path, {"Test Bread": {"iron_mg": 1}}, *range(10))
    set_ranges(connection, **changes)
    answer = get_micronutrients(connection, TODAY, nutrients, back(days - 1), back(0))
    assert (f'"Too few days": a status needs {needed}. Fewer don\'t show whether intake is enough.'
            in answer.splitlines())


def test_the_three_kinds_of_limit_in_the_column(tmp_path):
    connection = of_foods(tmp_path, {"Test Bread": {"iron_mg": 1}}, 0)
    set_ranges(connection, magnesium_mg={"ul": 250})
    found = rows(get_micronutrients(connection, TODAY, None, back(0), back(0)))
    assert {name: found[name][4] for name in ("Sodium", "Magnesium", "Vitamin A", "Vitamin K")} == {
        "Sodium": "2300 mg", "Magnesium": "250 mg (supplements only)", "Vitamin A": "3000 mcg (retinol only)",
        "Vitamin K": "none"}


@pytest.mark.parametrize("nutrients", [None, ["Sodium"]])
def test_too_few_days_have_no_line_about_a_limit(tmp_path, nutrients):
    connection = of_foods(tmp_path, {"Test Bread": {"sodium_mg": 9000}}, *range(10))
    answer = get_micronutrients(connection, TODAY, nutrients, back(0), back(0))
    assert rows(answer)["Sodium"][:4] == ["9000 mg", "1500 mg", "600%", "too few days"]
    assert "is above the limit" not in answer
    # Enough days have the line.
    assert "Sodium: 9000 mg a day is above the limit of 2300 mg." in get_micronutrients(
        connection, TODAY, nutrients, back(6), back(0))


def test_the_amount_keeps_the_decimal_that_was_judged(tmp_path):
    """Just below the target and just above the limit. They would read as 110 and 2300."""
    connection = of_foods(tmp_path, {"Test Bread": {"vitamin_c_mg": 109.9499, "sodium_mg": 2300.0502}}, 0)
    found = rows(get_micronutrients(connection, TODAY, ["Vitamin C", "Sodium"], back(0), back(0)))
    assert found["Vitamin C"][:4] == ["109.9 mg", "110 mg", "99%", "too few days"]
    assert found["Sodium"][:4] == ["2300.1 mg", "1500 mg", "153%", "too few days"]


def test_at_least_without_a_status(tmp_path):
    """Too few days have no verdict, so a gap in the data is named above the target too."""
    connection = of_foods(tmp_path, {"Test Bread": {"vitamin_a_mcg": 900}, "Test Rice": {}}, *range(28))
    answer = get_micronutrients(connection, TODAY, ["Vitamin A"], back(0), back(0))
    assert rows(answer)["Vitamin A"][:4] == [
        "at least 900 mcg (USDA data: 50%)", "850 mcg", "105%", "too few days"]
    assert '\n"At least" means that ' in answer
    # With a status, the same gap changes nothing: the target is reached whatever is missing.
    for start, end in ((back(27), back(0)), (None, None)):
        answer = get_micronutrients(connection, TODAY, ["Vitamin A"], start, end)
        assert rows(answer)["Vitamin A"][:4] == ["900 mcg", "850 mcg", "105%", "ok"]
        assert "at least" not in answer.lower()


def test_no_at_least_without_a_status_when_the_data_is_complete(tmp_path):
    connection = of_foods(tmp_path, {"Test Bread": {"vitamin_a_mcg": 900}, "Test Rice": {"vitamin_a_mcg": 0}}, 0)
    answer = get_micronutrients(connection, TODAY, ["Vitamin A"], back(0), back(0))
    assert rows(answer)["Vitamin A"][:4] == ["900 mcg", "850 mcg", "105%", "too few days"]
    assert "at least" not in answer.lower()


def test_at_least_without_a_status_and_without_any_weight(tmp_path):
    """The supplement alone reaches the target."""
    files = food_files({"Test Bread": {"nutrients": {"vitamin_a_mcg": 100}}})
    connection = connect(tmp_path, export_file(foods=eaten("Test Bread", 0, grams=None)), food=files)
    replace_config(connection, SUPPLEMENTS_KEY, {"vitamin_a_mcg": 900}, '"e"')
    answer = get_micronutrients(connection, TODAY, ["Vitamin A"], back(0), back(0))
    assert rows(answer)["Vitamin A"][:4] == ["at least 900 mcg", "850 mcg", "105%", "too few days"]
    assert '\n"At least" means that ' in answer


def test_the_order_with_named_days(tmp_path):
    connection = of_foods(tmp_path, {"Test Bread": {
        "sodium_mg": 3000, "vitamin_c_mg": 11, "calcium_mg": 900, "zinc_mg": 28, "potassium_mg": 4000,
        "iron_mg": 22, "vitamin_a_mcg": 85, "vitamin_d_mcg": 10}}, *range(10))
    asked = ["Iron", "Vitamin A", "Vitamin D", "Potassium", "Zinc", "Calcium", "Vitamin C", "Sodium"]
    found = rows(get_micronutrients(connection, TODAY, asked, back(6), back(0)))
    assert [(name, cells[2], cells[3]) for name, cells in found.items()] == [
        ("Sodium", "200%", "above limit"), ("Vitamin C", "10%", "far below target"),
        ("Calcium", "90%", "below target"), ("Potassium", "100%", "ok"), ("Zinc", "200%", "ok"),
        ("Vitamin A", "10%", "too few days"), ("Vitamin D", "50%", "too few days"), ("Iron", "200%", "too few days")]


def test_the_notes_on_named_days(tmp_path):
    files = food_files({"Test Bread": {"nutrients": {"iron_mg": 1}},
                        "Test Feta": {"nutrients": {"iron_mg": 1}, "confidence": "weak"}})
    log = [*eaten("Test Bread", 0, 2, 4), *eaten("Test Feta", 0), *eaten("Test Cake", 0)]  # data since 1 Jan
    connection = connect(tmp_path, export_file(foods=log), food=files)
    answer = get_micronutrients(connection, TODAY, None, back(10), back(0))
    [_, _, section, _] = answer.split("\n\n")
    assert section.splitlines() == [
        "No data before Thu 1 Jan 2026.",
        "Left out: Fri 2 Jan 2026, Sun 4 Jan 2026 (no data).",
        "Not counted: Test Cake (not translated), 20% of the food by weight.",
        "Uncertain: 25% of the calories, most from Test Feta (weak match).",
    ]
    [table, notes, _] = get_micronutrients(connection, TODAY, None, back(4), back(4)).split("\n\n")
    assert table.startswith("35 nutrients ") and notes.startswith('"Too few days"')


def test_only_an_end_date(tmp_path):
    connection = of_foods(tmp_path, {"Test Bread": {"iron_mg": 1, "vitamin_c_mg": 1}}, *range(3, 40), 1, 0)
    answer = get_micronutrients(connection, TODAY, end_date=back(2))
    assert answer == get_micronutrients(connection, date.fromisoformat(back(2)))
    assert answer.startswith("35 nutrients from food and supplements, per day, up to Sat 3 Jan 2026.\n"
                             "Each is averaged over its own number of fully logged days.\n")
    assert rows(answer)["Vitamin C"][3:] == ["far below target", "7 days"]
    [short] = [part for part in answer.split("\n\n") if part.startswith("7 days: ")]
    assert short.splitlines() == ["7 days: Sat 27 Dec 2025 to Fri 2 Jan 2026.", "Left out: Sat 3 Jan 2026 (no data)."]


def test_only_a_start_date(tmp_path):
    connection = of_foods(tmp_path, {"Test Bread": {"iron_mg": 1}}, *range(10))
    answer = get_micronutrients(connection, TODAY, start_date=back(3))
    assert answer == get_micronutrients(connection, TODAY, None, back(3), back(0))
    assert "average of 4 fully logged days from Fri 2 Jan 2026 to Mon 5 Jan 2026.\n" in answer


@pytest.mark.parametrize("start", [None, back(3), back(0)])
def test_an_end_date_in_the_future_is_today(tmp_path, start):
    planned = tuple(eaten("Test Bread", -1))  # food that is planned for tomorrow
    connection = of_foods(tmp_path, {"Test Bread": {"iron_mg": 1}}, *range(10), more=planned)
    expected = get_micronutrients(connection, TODAY, None, start)
    assert get_micronutrients(connection, TODAY, None, start, back(-1)) == expected
    assert get_micronutrients(connection, TODAY, None, start, "9999-12-31") == expected


@pytest.mark.parametrize(("start", "end", "text"), [
    (None, "5 Jan 2026", "end_date has to be a day in the form 2026-01-05."),
    ("20260104", back(0), "start_date has to be a day in the form 2026-01-05."),
    (back(-1), None, "start_date 2026-01-06 is in the future. Use an earlier day."),
    (back(1), back(3), "start_date 2026-01-04 is after end_date 2026-01-02. Change one of them, or leave end_date out "
     "for up to today."),
])
def test_wrong_dates(tmp_path, start, end, text):
    connection = of_foods(tmp_path, {"Test Bread": {"iron_mg": 1}}, 0)
    assert str(readable_error(connection, None, start, end)) == text


def test_a_day_without_data_names_the_nearest(tmp_path):
    error = readable_error(of_foods(tmp_path, {"Test Bread": {"iron_mg": 1}}, 0, 2), None, back(1), back(1))
    assert str(error) == ("There are no figures for Sun 4 Jan 2026: no data. Nearest days that can be counted: "
                          f"Sat 3 Jan 2026 and Mon 5 Jan 2026.\n{ARRIVED}")
    assert error.reason == "no_days"


def test_two_partly_logged_days_can_be_asked_for_alone(tmp_path):
    """Yesterday's export ended on it, and today's has only today."""
    exports = [export_file([quick_day(back(one), expenditure=2400)], eaten("Test Bread", one),
                           made=f"{back(one)}T12:00:00") for one in (1, 0)]
    connection = connect(tmp_path, *exports, food=food_files({"Test Bread": {"nutrients": {"iron_mg": 1}}}))
    text = str(readable_error(connection, None, back(1), back(0)))
    assert ("Left out: Sun 4 Jan 2026 to Mon 5 Jan 2026 (partly logged). "
            "A partly logged day is shown when it is the only day asked for.") in text
    for day in (back(1), back(0)):
        assert " (partly logged).\n" in get_micronutrients(connection, TODAY, None, day, day)


def test_all_parameters_together(tmp_path):
    connection = of_foods(tmp_path, {"Test Bread": {"iron_mg": 6, "vitamin_c_mg": 88}, "Test Tea": {
        "iron_mg": 0, "vitamin_c_mg": 22}}, *range(1, 30), supplements={"zinc_mg": 5})
    assert get_micronutrients(connection, TODAY, ["iron", "vitamin c"], back(7), back(1)) == f"""\
2 nutrients from food and supplements, per day, average of 7 fully logged days from Mon 29 Dec 2025 to Sun 4 Jan 2026.
Nutrient  | Per day | Target | Share | Status       | Limit
Vitamin C | 110 mg  | 110 mg | 100%  | ok           | 2000 mg
Iron      | 6 mg    | 11 mg  | 54%   | too few days | 45 mg

Vitamin C: most from Test Bread 80%, Test Tea 20%.
Iron: most from Test Bread 100%.
"Too few days": a status needs 28 fully logged days. Fewer don't show whether intake is enough.

{ARRIVED.replace("Mon 5", "Sun 4")}"""


def test_the_longest_answer_fits(tmp_path):
    names = [f"{number} ".ljust(120, "x") for number in range(4)]
    amounts = dict.fromkeys(USDA_NUTRIENT_MAP, 5000)  # each nutrient has a line with 3 foods, most a limit
    files = food_files({name: {"nutrients": amounts, "confidence": "weak" if number < 2 else "good"}
                        for number, name in enumerate(names)})
    log = [row for name in names for row in eaten(name, *range(0, 400, 2))]
    connection = connect(tmp_path, export_file(foods=log), food=files)
    asked = [one["name"] for one in ranges_of(connection)["nutrients"].values()]
    answer = get_micronutrients(connection, TODAY, asked, "0001-01-01")
    assert len(answer) <= MAX_CHARACTERS
    assert len(rows(answer)) == 35
    assert "average of 200 fully logged days from Mon 1 Jan 1 to Mon 5 Jan 2026." in answer
    assert "\nNo data before Tue 3 Dec 2024.\nLeft out: " in answer and " and 149 more (no data).\n" in answer
    assert "\nUncertain: 50% of the calories, most from " in answer
    assert answer.count(": most from ") == 35
    assert "fit in this answer" not in answer and answer.endswith(f"\n\n{ARRIVED}")


def config_problem(key: str) -> Problem:
    return Problem(config_problem_id(key), "config_file", True, "Text.", "Advice.", f"{key} is broken",
                   (Affected("micronutrients"),))


def test_a_problem_that_is_solved_is_not_named(tmp_path):
    connection = of_bread(tmp_path, {"iron_mg": 1})
    other = Problem("made-up", "made-up", True, "Text.", "Advice.", "a made-up note", (Affected("nutrition"),))
    connection.problems = (config_problem(SUPPLEMENTS_KEY), config_problem(RANGES_KEY), other)
    assert "\nOpen problem: a made-up note.\n" in get_micronutrients(connection, TODAY)
    refuse_config(connection, SUPPLEMENTS_KEY, "line 1: unknown nutrient")
    assert ("\nOpen problems: supplements.yaml is broken; a made-up note.\n"
            in get_micronutrients(connection, TODAY))
    set_missing(connection, RANGES_KEY)
    assert "\nOpen problems: supplements.yaml is broken; reference_ranges.yaml is broken; a made-up note.\n" in str(
        readable_error(connection))


def test_a_food_file_that_is_valid_by_now_is_not_named(tmp_path):
    connection = of_bread(tmp_path, {"iron_mg": 1})
    connection.problems = tuple(
        Problem(food_file_problem_id(key), FOOD_FILE, True, "Text.", "Advice.", f"{key} can't be used",
                (Affected("micronutrients"),)) for key in FOOD_FILES)
    assert "Open problem" not in get_micronutrients(connection, TODAY)
    connection.execute("UPDATE food_files SET state = 'invalid', reason = 'x' WHERE source_key = ?", (RECIPES_KEY,))
    assert "\nOpen problem: custom_foods.yaml can't be used.\n" in get_micronutrients(connection, TODAY)


def food_problem(kind: str) -> Problem:
    """As the check found it when the tea and the soup were missing."""
    return Problem(kind, kind, True, "Text.", "Advice.", f"a note about {kind}", (
        Affected("micronutrients", back(20), back(20)), Affected("micronutrients", back(0), back(0))))


@pytest.mark.parametrize("kind", sorted(FOOD_KINDS - {FOOD_FILE}))
@pytest.mark.parametrize("missing", [{}, {"text": "tea"}], ids=["untranslated", "lookup_failed"])
def test_a_food_problem_is_named_only_while_a_food_is_missing(tmp_path, kind, missing):
    """The soup was eaten 20 days ago, the tea today."""
    known = {"Test Bread": {"nutrients": {"iron_mg": 1}}}
    log = [*eaten("Test Bread", *range(28)), *eaten("Test Soup", 20), *eaten("Test Tea", 0)]

    def update(foods: dict) -> None:
        files = food_files(foods)
        update_catalog(connection, read_food_files(files), dict.fromkeys(files, '"e"'))

    connection = connect(tmp_path, export_file(foods=log), food=food_files(known))
    connection.problems = (food_problem(kind),)
    note = f"\nOpen problem: a note about {kind}.\n"
    update({**known, "Test Tea": missing, "Test Soup": missing})
    assert note in get_micronutrients(connection, TODAY, None, back(3))
    assert "Open problem" not in get_micronutrients(connection, TODAY, None, back(10), back(5))  # not affected

    update({**known, "Test Tea": {"nutrients": {}}, "Test Soup": missing})
    assert "Open problem" not in get_micronutrients(connection, TODAY, None, back(3))
    assert note in get_micronutrients(connection, TODAY, None, back(25))

    update({**known, "Test Tea": {"nutrients": {}}, "Test Soup": {"text": "soup", "not_found": True}})
    assert "Open problem" not in get_micronutrients(connection, TODAY, None, back(25))


def test_without_a_catalog_every_food_is_missing(tmp_path):
    """As in the list of the foods that aren't counted."""
    connection = of_bread(tmp_path, {"iron_mg": 1})
    connection.problems = (food_problem("lookups"),)
    connection.execute("DELETE FROM food_catalog")
    assert "\nOpen problem: a note about lookups.\n" in str(readable_error(connection))
