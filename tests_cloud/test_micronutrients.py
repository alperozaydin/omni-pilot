"""The Micronutrient Analysis from the Health Index: which days count, and the same figures as the app's own run."""
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest
import requests
import yaml
from tinydb import TinyDB

from omni_pilot.analyzer import analyze
from omni_pilot.config import load_reference_ranges
from omni_pilot.custom_foods import load_custom_foods
from omni_pilot.enricher import enrich_all_foods
from omni_pilot.matcher import estimate_weights, logged_macros_for_matching
from omni_pilot.parser import check_last_day, extract_unique_foods, parse_daily_expenditure, parse_food_log
from omni_pilot.translator import stored_mappings
from omni_pilot_cloud import FOOD_DB_KEY, MAPPINGS_KEY, RANGES_KEY, RECIPES_KEY, SUPPLEMENTS_KEY, micronutrients
from omni_pilot_cloud.config_files import refuse_config, replace_config
from omni_pilot_cloud.micronutrients import (
    Days,
    DoubtfulFood,
    Doubts,
    Micronutrients,
    NoFigures,
    Nutrient,
    analyze_periods,
    choose_days,
    nutrient_names,
)
from tests_cloud.helpers import VALID_CONFIG, connect, export_file, food, food_files, quick_day

ROOT = Path(__file__).parents[1]
TODAY = date(2026, 1, 5)
BREAD = {"nutrients": {"iron_mg": 1, "vitamin_c_mg": 2}}
FILES = food_files({"Test Bread": BREAD, "Water": {"text": "skip"}})


def back(days: int) -> date:
    return TODAY - timedelta(days=days)


def bread(*days: int, **cells: object) -> list[dict]:
    """100 g of bread on each of these days, counted back from today."""
    return [food(back(one).isoformat(), "Test Bread", grams=100, **cells) for one in days]


def by_key(found: Micronutrients) -> dict[str, Nutrient]:
    return {one.key: one for one in found.nutrients}


def set_ranges(connection: sqlite3.Connection, **period_days: int) -> None:
    """Change the Averaging Period of these nutrients."""
    [content] = connection.execute("SELECT content_json FROM config_files WHERE source_key = ?",
                                   (RANGES_KEY,)).fetchone()
    ranges = json.loads(content)
    for key, days in period_days.items():
        ranges["nutrients"][key]["averaging_period_days"] = days
    replace_config(connection, RANGES_KEY, ranges, '"e"')


def set_missing(connection: sqlite3.Connection, key: str) -> None:
    connection.execute("UPDATE config_files SET state = 'missing', content_json = NULL WHERE source_key = ?", (key,))


# Choosing the days


def good(*days: int) -> dict[date, None]:
    return {back(one): None for one in days}


def test_enough_days_stop_the_search():
    why_not = {**good(0, 1, 3, 4, 5, 6, 7, 8, 9), back(2): "partly logged"}
    assert choose_days(why_not, back(9), TODAY, 7) == Days(
        7, tuple(map(back, (7, 6, 5, 4, 3, 1, 0))), {"partly logged": (back(2),)}, 8)


def test_today_without_data_is_named_and_the_search_goes_on():
    assert choose_days(good(1, 2, 3), back(3), TODAY, 2) == Days(2, (back(2), back(1)), {"no data": (TODAY,)}, 3)


def test_at_most_twice_as_many_days_are_searched():
    found = choose_days(good(14, 15, 16), back(30), TODAY, 7)
    assert (found.counted, found.searched) == ((), 14)
    assert found.left_out == {"no data": tuple(back(one) for one in range(13, -1, -1))}


def test_the_14th_day_back_still_counts():
    found = choose_days(good(13, 14), back(30), TODAY, 7)
    assert (found.counted, found.searched, len(found.left_out["no data"])) == ((back(13),), 14, 13)


def test_nothing_before_the_first_data_is_named():
    assert choose_days(good(0, 2), back(2), TODAY, 7) == Days(7, (back(2), TODAY), {"no data": (back(1),)}, 3)


def test_a_huge_period_uses_what_there_is():
    found = choose_days(good(*range(400)), back(399), TODAY, 10**9)
    assert (len(found.counted), found.left_out, found.searched) == (400, {}, 400)
    assert (found.counted[0], found.counted[-1]) == (back(399), TODAY)


def test_every_reason_is_kept_apart():
    why_not = {back(1): "no food logged", back(2): "partly logged", back(3): "only its total is known",
               back(4): "its export lacks a column", back(5): "none of its foods could be counted",
               back(6): "no food logged"}
    found = choose_days(why_not, back(6), TODAY, 7)
    assert found == Days(7, (), {
        "no data": (TODAY,), "no food logged": (back(6), back(1)), "partly logged": (back(2),),
        "only its total is known": (back(3),), "its export lacks a column": (back(4),),
        "none of its foods could be counted": (back(5),)}, 7)
    assert list(found.left_out) == ["no data", "no food logged", "partly logged", "only its total is known",
                                    "its export lacks a column", "none of its foods could be counted"]


# The analysis


def test_each_nutrient_comes_from_its_own_period(tmp_path):
    files = food_files({"Test Bread": BREAD, "Test Liver": {"nutrients": {"iron_mg": 28, "vitamin_c_mg": 28}}})
    foods = [*bread(*range(30)), food(back(20).isoformat(), "Test Liver", grams=100)]
    found = analyze_periods(connect(tmp_path, export_file(foods=foods), food=files), TODAY)

    assert [one.days.wanted for one in found.periods] == [7, 28]
    assert [one.days.counted for one in found.periods] == [
        tuple(back(one) for one in range(count - 1, -1, -1)) for count in (7, 28)]
    nutrients = by_key(found)
    iron, vitamin_c = nutrients["iron_mg"], nutrients["vitamin_c_mg"]
    assert (iron.period, vitamin_c.period) == (found.periods[1], found.periods[0])
    assert (iron.figures["daily_avg"], iron.supplement) == (7, 5)  # 1 + 28 / 28, and the supplement
    assert (vitamin_c.figures["daily_avg"], vitamin_c.supplement) == (2, None)
    assert (iron.name, iron.unit, iron.target, vitamin_c.target) == ("Iron", "mg", 11, 110)
    assert list(nutrients) == list(yaml.safe_load(VALID_CONFIG[RANGES_KEY])["nutrients"])
    assert all(one.figures is one.period.result["nutrients"][one.key] for one in found.nutrients)
    assert found.config_states == {SUPPLEMENTS_KEY: "ok", RANGES_KEY: "ok"}


def test_the_days_that_do_not_count(tmp_path):
    lacking = export_file(foods=bread(4), rename={"Carbs (g)": "Test Column"})
    whole = export_file(
        [quick_day("2026-01-03", 2000), quick_day("2026-01-02", expenditure=2400)],
        [*bread(1, 6), food("2025-12-31", "Water")], made="2026-01-03T12:00:00")
    found = analyze_periods(connect(tmp_path, lacking, whole, food=FILES), TODAY)
    days = Days(7, (date(2025, 12, 30),), {
        "no data": (TODAY,), "no food logged": (date(2026, 1, 2),),
        "partly logged": (date(2026, 1, 4),),  # logged ahead: the export is from the day before
        "only its total is known": (date(2026, 1, 3),), "its export lacks a column": (date(2026, 1, 1),),
        "none of its foods could be counted": (date(2025, 12, 31),),
    }, 7)
    assert found.periods[0].days == days
    assert found.periods[0].result["period"]["days"] == 1


def test_a_day_of_today_that_is_partly_logged_is_left_out(tmp_path):
    export = export_file([quick_day(back(one).isoformat(), expenditure=2400) for one in (0, 1)],
                         [*bread(0, kcal=300), *bread(1, kcal=2300)])
    found = analyze_periods(connect(tmp_path, export, food=FILES), TODAY)
    assert found.periods[0].days == Days(7, (back(1),), {"partly logged": (TODAY,)}, 2)


@pytest.mark.parametrize("made", ["2026-01-04T12:00:00", "2026-01-03T12:00:00"], ids=["at noon", "the day before"])
def test_a_partial_food_log_is_not_made_whole_by_a_newer_total(tmp_path, made):
    """The rest of the day's foods is missing, although calories and macros are known in full."""
    earlier = export_file([quick_day("2026-01-04", 300, expenditure=2400)], bread(1, 2, kcal=300), made=made)
    later = export_file([quick_day("2026-01-04", 2300, expenditure=2400)], made="2026-01-05T08:00:00")
    connection = connect(tmp_path, earlier, later, food=FILES)
    [marked] = connection.execute("SELECT partly_logged FROM daily_nutrition_logs WHERE date = '2026-01-04'").fetchone()
    assert marked == 0
    days = analyze_periods(connection, TODAY).periods[0].days
    assert (days.counted, days.left_out) == ((back(2),), {"no data": (TODAY,), "partly logged": (back(1),)})


def test_food_planned_for_later_days_is_never_looked_at(tmp_path):
    found = analyze_periods(connect(tmp_path, export_file(foods=bread(-2, -1, 0)), food=FILES), TODAY)
    assert found.periods[0].days == Days(7, (TODAY,), {}, 1)
    assert found.periods[0].result["coverage"]["total_food_entries"] == 1


def _failed(*_: object, **__: object) -> requests.Response:
    answer = requests.Response()
    answer.status_code = 500
    return answer


def test_the_same_figures_as_the_app(tmp_path, monkeypatch):
    macros = {"protein": 12, "fat": 7, "carbs": 58, "fiber": 10}
    foods = {
        "Test Porridge": {"text": "oats, dry", "macros": macros, "nutrients": {
            "iron_mg": 4.3, "vitamin_c_mg": 0.1, "fiber_g": 10.1, "retinol_mcg": 3.3, "vitamin_a_mcg": 9.7,
            "omega3_epa_mg": 0.013, "omega3_dha_mg": 0.021, "methionine_g": 0.3, "sodium_mg": 700}},
        "Test Feta": {"text": "cheese, feta", "macros": {"protein": 14, "fat": 21, "carbs": 4}, "confidence": "weak",
                      "distance": 0.41, "nutrients": {"sodium_mg": 1139, "calcium_mg": 493, "retinol_mcg": 125}},
        "Test Lasagne": {"text": "lasagna", "macros": {"protein": 9, "fat": 5, "carbs": 14, "fiber": 1},
                         "matched_by": "proportions", "nutrients": {"iron_mg": 1.1, "leucine_g": 0.7}},
        "Test Shake": {"text": "shake", "not_found": True, "last_updated": str(date.today())},
        "Test Bun": {"text": "bun"},
        "Water": {"text": "skip"},
    }
    recipes = {"salad": {"foods": ["Test Salad", "Test Bowl"], "ingredients": {11: 3, 12: 1}},
               "stew": {"foods": ["Test Stew"], "ingredients": {11: 1, 13: 1}}}
    ingredients = {11: {"nutrients": {"iron_mg": 6.5, "vitamin_c_mg": 4.4}, "macros": macros},
                   12: {"nutrients": {"vitamin_c_mg": 53}, "macros": {"fat": 14, "carbs": 9}}}
    files = food_files(foods, recipes, ingredients)

    def on(offset: int) -> list[dict]:
        day = back(offset).isoformat()
        photo = {"grams": 100, "protein": 40 + offset, "fat": 25, "carbs": 70}
        return [
            food(day, "Test Porridge", 400, grams=83.3 + offset, protein=11.3, fat=6.1, carbs=49.7),
            food(day, "Test Feta", 260, grams=77.7, protein=14, fat=20, carbs=3, fiber=0.7 if offset % 2 else None),
            food(day, "Test Lasagne", 665, **photo), food(day, "Test Bowl", 700, **photo),
            food(day, "Test Porridge", 700, **photo),  # a photo, but its other weights are real
            food(day, "Test Salad", 310, grams=151, protein=9 + offset, fat=11, carbs=38),
            food(day, "Test Stew", 210, grams=333), food(day, "Test Shake", 120, grams=251, fiber=3),
            food(day, "Test Bun", 180, grams=61), food(day, "Test Cookie", 90, grams=21), food(day, "Water", 0),
        ]

    export = export_file(
        [quick_day(back(one).isoformat(), expenditure=2400) for one in range(10, -1, -1)],
        [*(row for one in range(10, 0, -1) for row in on(one)), food(TODAY.isoformat(), "Test Feta", 260)])
    found = analyze_periods(connect(tmp_path, export, food=files), TODAY)
    assert [len(one.days.counted) for one in found.periods] == [7, 10]

    # The rest is what cli.cmd_analyze does, with the untranslated food as Gemini would leave it.
    monkeypatch.setattr(requests.Session, "get", _failed)
    paths = {key: tmp_path / key for key in files}
    for key, path in paths.items():
        path.write_bytes(files[key])
    xlsx = tmp_path / "export.xlsx"
    xlsx.write_bytes(export)
    parsed = parse_food_log(str(xlsx))
    last_day = check_last_day(parsed, parse_daily_expenditure(str(xlsx)))
    assert (last_day["date"], last_day["partial"]) == (TODAY.isoformat(), True)
    full_days = [entry for entry in parsed if entry["date"] != last_day["date"]]
    assert {entry["date"] for entry in full_days} == {one.isoformat() for one in found.periods[1].days.counted}
    ranges = load_reference_ranges(str(ROOT / "config" / "reference_ranges.example.yaml"))
    for period in found.periods:
        counted = {one.isoformat() for one in period.days.counted}
        entries = [entry for entry in full_days if entry["date"] in counted]
        logged = logged_macros_for_matching(entries)
        with TinyDB(paths[FOOD_DB_KEY]) as db:
            enrichment = enrich_all_foods(
                extract_unique_foods(entries), stored_mappings(str(paths[FOOD_DB_KEY]), str(paths[MAPPINGS_KEY])),
                logged["per_100g"], db, "made-up", custom_foods=load_custom_foods(str(paths[RECIPES_KEY])),
                untranslated={"Test Cookie"}, weight_unknown=logged["weight_unknown"])
        expected = analyze(estimate_weights(entries, enrichment["matched_macros"]), enrichment, ranges, {"iron_mg": 5})
        coverage = expected["coverage"]
        assert [coverage[f"{kind}_foods"] for kind in ("skipped", "not_in_usda", "lookup_failed", "untranslated")] == [
            ["Water"], ["Test Shake"], ["Test Bun", "Test Stew"], ["Test Cookie"]]
        assert [one["name"] for one in coverage["low_confidence_foods"]] == ["Test Feta"]
        assert len(coverage["estimated_weights"]) == 3 and len(coverage["custom_recipes"][0]["foods"]) == 2
        assert period.result["nutrients"] == expected["nutrients"]
        assert period.result["coverage"] == coverage
        assert period.result["period"] == expected["period"]


def test_a_logged_food_without_a_row_is_a_failed_lookup(tmp_path):
    export = export_file(foods=[*bread(0), food("2026-01-05", "Test Cake", grams=300), food("2026-01-04", "Test Cake")])
    connection = connect(tmp_path, export, food=FILES)
    connection.execute("DELETE FROM food_catalog WHERE food_name = 'Test Cake'")
    period = analyze_periods(connection, TODAY).periods[0]
    assert period.days == Days(7, (TODAY,), {"none of its foods could be counted": (back(1),)}, 2)
    coverage = period.result["coverage"]
    assert (coverage["lookup_failed_foods"], coverage["lookup_failed_weight_pct"]) == (["Test Cake"], 75)


def test_a_recipe_is_checked_over_the_days_asked_about(tmp_path):
    files = food_files({}, {"salad": {"foods": ["Test Salad"], "ingredients": {11: 1}}},
                       {11: {"macros": {"protein": 20}}})
    foods = [food(back(one).isoformat(), "Test Salad", 80, grams=100, protein=20) for one in range(7)]
    foods.append(food(back(20).isoformat(), "Test Salad", 160, grams=100, protein=40))
    short, long = analyze_periods(connect(tmp_path, export_file(foods=foods), food=files), TODAY).periods
    distances = [one.result["coverage"]["custom_recipes"][0]["foods"][0]["macro_distance"] for one in (short, long)]
    assert distances == [0, pytest.approx(4 * 2.5 / 90)]  # 22.5 g of protein and 90 kcal on average


def test_empty_fiber_stays_empty_and_other_empty_numbers_are_zero(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(micronutrients, "analyze",
                        lambda entries, *rest: seen.append(entries) or analyze(entries, *rest))
    files = food_files({"Test Bread": {"nutrients": {"fiber_g": 8}}})
    foods = [food("2026-01-05", "Test Bread", grams=100, protein=5, fiber=0),
             food("2026-01-04", "Test Bread", None, grams=None)]
    connection = connect(tmp_path, export_file(foods=foods), food=files)
    period = analyze_periods(connection, TODAY).periods[0]
    empty, full = seen[0]
    figures = ("total_weight_g", "calories_kcal", "protein_g", "fat_g", "carbs_g", "fiber_g", "weight_is_placeholder")
    assert [empty[one] for one in figures] == [0, 0, 0, 0, 0, None, False]
    assert [full[one] for one in figures] == [100, 300, 5, 0, 0, 0, False]
    # A day whose only food has no weight counts, as in the app.
    assert (period.days.counted, period.result["period"]["days"]) == ((back(1), TODAY), 2)
    assert period.result["nutrients"]["fiber_g"]["daily_avg"] == 4


def test_a_match_without_macros_is_counted_and_not_fitted(tmp_path):
    files = food_files({"Test Bread": BREAD, "Test Cake": BREAD})
    database = json.loads(files[FOOD_DB_KEY])
    database["_default"]["1"]["usda_macros"] = None
    del database["_default"]["2"]["usda_macros"]["fat_g"]
    files[FOOD_DB_KEY] = json.dumps(database).encode()
    foods = [food("2026-01-05", name, 700, grams=100, protein=40, fat=20, carbs=70)
             for name in ("Test Bread", "Test Cake")]
    result = analyze_periods(connect(tmp_path, export_file(foods=foods), food=files), TODAY).periods[0].result
    assert result["nutrients"]["vitamin_c_mg"]["daily_avg"] == 4
    assert [one["estimates"][0]["estimated_g"] for one in result["coverage"]["estimated_weights"]] == [None, None]


def test_supplements_missing_and_invalid_count_as_none(tmp_path):
    connection = connect(tmp_path, export_file(foods=bread(0)), food=FILES)
    iron = by_key(analyze_periods(connection, TODAY))["iron_mg"]
    assert (iron.figures["daily_avg"], iron.supplement) == (6, 5)
    set_missing(connection, SUPPLEMENTS_KEY)
    for state in ("missing", "invalid"):
        found = analyze_periods(connection, TODAY)
        assert found.config_states == {SUPPLEMENTS_KEY: state, RANGES_KEY: "ok"}
        assert {one.supplement for one in found.nutrients} == {None}
        assert by_key(found)["iron_mg"].figures["daily_avg"] == 1
        refuse_config(connection, SUPPLEMENTS_KEY, "line 1: unknown nutrient")


def test_one_period_without_days_keeps_the_other(tmp_path):
    found = analyze_periods(connect(tmp_path, export_file(foods=bread(20, 21)), food=FILES), TODAY)
    short, long = found.periods
    assert (short.days.counted, short.days.searched, short.result) == ((), 14, None)
    assert (short.doubts, long.doubts) == (None, Doubts(0, ()))
    assert short.days.left_out == {"no data": tuple(back(one) for one in range(13, -1, -1))}
    assert (long.days.counted, long.days.searched, long.result["period"]["days"]) == ((back(21), back(20)), 22, 2)
    assert len(found.nutrients) == 35
    for one in found.nutrients:
        assert (one.figures is None) == (one.period is short)
        assert one.target > 0
    assert by_key(found)["leucine_g"].target == pytest.approx(3.36)  # 48 mg for each of 70 kg


def test_a_period_of_a_billion_days_in_the_file(tmp_path):
    connection = connect(tmp_path, export_file(foods=bread(*range(40))), food=FILES)
    set_ranges(connection, iron_mg=10**9)
    found = analyze_periods(connection, TODAY)
    assert [(one.days.wanted, len(one.days.counted)) for one in found.periods] == [(7, 7), (28, 28), (10**9, 40)]
    assert by_key(found)["iron_mg"].figures["daily_avg"] == 6


RUN = "Run make edit-config NAME=reference_ranges in the omni-pilot repo."


def _no_ranges(connection):
    set_missing(connection, RANGES_KEY)


def _bad_ranges(connection):
    refuse_config(connection, RANGES_KEY, "line 3: unknown nutrient")


BROKEN = {**FILES, RECIPES_KEY: b"a: 5"}


@pytest.mark.parametrize(("export", "files", "change", "reason", "text"), [
    (export_file(foods=bread(0)), FILES, _no_ranges, "no_targets",
     f"reference_ranges.yaml is missing in S3, so there are no targets. {RUN}"),
    (export_file(foods=bread(0)), FILES, _bad_ranges, "no_targets",
     f"reference_ranges.yaml can't be used (line 3: unknown nutrient), so there are no targets. {RUN}"),
    (export_file(foods=bread(0)), BROKEN, None, "no_catalog",
     "The foods can't be looked at until a file is fixed: custom_foods.yaml: recipe 1 isn't valid."),
    (None, FILES, None, "no_data", "There is no nutrition data in the Health Index yet."),
    (export_file(foods=bread(-1)), FILES, None, "no_data", "There is no nutrition data up to Mon 5 Jan 2026."),
    (export_file([quick_day("2026-01-02", 2000)], [food("2026-01-04", "Water"), food("2026-01-01", "Water")]), FILES,
     None, "no_days",
     "No day from Thu 1 Jan 2026 to Mon 5 Jan 2026 has foods that can be counted, so there are no figures. Left out: "
     "Sat 3 Jan 2026, Mon 5 Jan 2026 (no data), Fri 2 Jan 2026 (only its total is known), "
     "Thu 1 Jan 2026, Sun 4 Jan 2026 (none of its foods could be counted)."),
], ids=["ranges missing", "ranges invalid", "no catalog", "no export", "only planned food", "no day counts"])
def test_no_figures(tmp_path, export, files, change, reason, text):
    connection = connect(tmp_path, *([export] if export else []), food=files)
    if change:
        change(connection)
    with pytest.raises(NoFigures) as raised:
        analyze_periods(connection, TODAY)
    assert (str(raised.value), raised.value.reason) == (text, reason)


def test_no_figures_names_the_longest_stretch(tmp_path):
    connection = connect(tmp_path, export_file([quick_day(back(90).isoformat(), 2000)]), food=FILES)
    with pytest.raises(NoFigures, match="No day from Tue 11 Nov 2025 to Mon 5 Jan 2026 has foods"):  # 56 days
        analyze_periods(connection, TODAY)


def test_a_broken_file_keeps_the_last_catalog_in_use(tmp_path):
    connection = connect(tmp_path, export_file(foods=bread(0)), food=FILES)
    connection.execute("UPDATE food_files SET state = 'invalid', reason = 'food_db.json: not valid'")
    assert by_key(analyze_periods(connection, TODAY))["vitamin_c_mg"].figures["daily_avg"] == 2


# Certain days and certain nutrients


def test_exactly_the_named_days(tmp_path):
    connection = connect(tmp_path, export_file(foods=bread(*range(10))), food=FILES)
    [period] = analyze_periods(connection, back(1), first=back(3)).periods
    assert period.days == Days(None, (back(3), back(2), back(1)), {}, 3)
    assert period.result["period"]["days"] == 3


@pytest.mark.parametrize(("begin", "judged"), [(5, False), (6, True), (8, True)])
def test_a_status_needs_as_many_days_as_the_averaging_period(tmp_path, begin, judged):
    connection = connect(tmp_path, export_file(foods=bread(*range(40))), food=FILES)
    found = by_key(analyze_periods(connection, TODAY, first=back(begin)))
    assert (found["vitamin_c_mg"].judged, found["vitamin_c_mg"].needed) == (judged, 7)
    assert (found["iron_mg"].judged, found["iron_mg"].needed) == (False, 28)
    assert all(one.judged for one in analyze_periods(connection, TODAY).nutrients)


def test_only_days_that_count_make_a_status(tmp_path):
    connection = connect(tmp_path, export_file(foods=bread(0, 1, 2, 4, 5, 6)), food=FILES)
    found = analyze_periods(connection, TODAY, first=back(6))  # 7 calendar days, 6 with food
    assert found.periods[0].days.left_out == {"no data": (back(3),)}
    assert not by_key(found)["vitamin_c_mg"].judged


def test_named_days_have_the_figures_of_the_same_default_period(tmp_path):
    foods = [row for one in range(10) for row in bread(one, kcal=300 + one)]
    connection = connect(tmp_path, export_file(foods=foods), food=FILES)
    default, named = analyze_periods(connection, TODAY), analyze_periods(connection, TODAY, first=back(6))
    assert named.periods[0].result == default.periods[0].result


def test_the_default_periods_up_to_an_earlier_day(tmp_path):
    connection = connect(tmp_path, export_file(foods=bread(*range(40))), food=FILES)
    short, long = analyze_periods(connection, back(5)).periods
    assert (short.days.counted[0], short.days.counted[-1]) == (back(11), back(5))
    assert (long.days.counted[0], long.days.counted[-1]) == (back(32), back(5))


def test_only_the_periods_of_the_nutrients_asked_for(tmp_path):
    connection = connect(tmp_path, export_file(foods=bread(*range(40))), food=FILES)
    found = analyze_periods(connection, TODAY, keys={"vitamin_c_mg", "calcium_mg"})
    assert [one.key for one in found.nutrients] == ["vitamin_c_mg", "calcium_mg"]
    assert [one.days.wanted for one in found.periods] == [7]


def partly_logged_today(tmp_path, *days: int, **cells: object) -> sqlite3.Connection:
    """300 of 2400 kcal on each of these days. Only the last one counts as partly logged."""
    export = export_file([quick_day(back(one).isoformat(), expenditure=2400) for one in days],
                         bread(*days, kcal=300, **cells))
    return connect(tmp_path, export, food=FILES)


def test_a_partly_logged_day_alone_and_among_others(tmp_path):
    connection = partly_logged_today(tmp_path, 0, 1)
    alone = analyze_periods(connection, TODAY, first=TODAY).periods[0]
    assert alone.days == Days(None, (TODAY,), {}, 1, partly_logged=True)
    assert alone.result["period"]["days"] == 1
    both = analyze_periods(connection, TODAY, first=back(1)).periods[0]
    assert both.days == Days(None, (back(1),), {"partly logged": (TODAY,)}, 2)


def test_named_days_before_the_first_data_are_not_listed(tmp_path):
    connection = connect(tmp_path, export_file(foods=bread(0, 2)), food=FILES)
    [period] = analyze_periods(connection, TODAY, first=date.min).periods
    assert period.days == Days(None, (back(2), TODAY), {"no data": (back(1),)}, 3, no_data_before=back(2))


@pytest.mark.parametrize(("first", "last", "reason", "text"), [
    (back(1), back(1), "no_days", "There are no figures for Sun 4 Jan 2026: no data. "
     "Nearest days that can be counted: Sat 3 Jan 2026 and Mon 5 Jan 2026."),
    (back(4), back(3), "no_days", "No day from Thu 1 Jan 2026 to Fri 2 Jan 2026 has foods that can be counted, so "
     "there are no figures. Left out: Thu 1 Jan 2026 (no data), Fri 2 Jan 2026 (none of its foods could be counted). "
     "Nearest days that can be counted: Tue 30 Dec 2025 and Sat 3 Jan 2026."),
    (back(9), back(8), "no_data", "There is no nutrition data up to Sun 28 Dec 2025. "
     "Nearest day that can be counted: Tue 30 Dec 2025."),
    (None, back(8), "no_data", "There is no nutrition data up to Sun 28 Dec 2025. "
     "Nearest day that can be counted: Tue 30 Dec 2025."),
])
def test_no_figures_for_named_days(tmp_path, first, last, reason, text):
    foods = [*bread(0, 2, 6), food(back(3).isoformat(), "Water")]
    with pytest.raises(NoFigures) as raised:
        analyze_periods(connect(tmp_path, export_file(foods=foods), food=FILES), last, first=first)
    assert (str(raised.value), raised.value.reason) == (text, reason)


def test_several_partly_logged_days_can_be_asked_for_alone(tmp_path):
    connection = partly_logged_today(tmp_path, 0)
    with pytest.raises(NoFigures) as raised:
        analyze_periods(connection, TODAY, first=back(1))
    assert str(raised.value).endswith("Mon 5 Jan 2026 (partly logged). A partly logged day is shown when it is the "
                                      "only day asked for.")


def test_a_partly_logged_day_without_a_usable_food(tmp_path):
    export = export_file([quick_day("2026-01-05", expenditure=2400)], [food("2026-01-05", "Water", 300)])
    with pytest.raises(NoFigures, match="no figures for Mon 5 Jan 2026: none of its foods could be counted"):
        analyze_periods(connect(tmp_path, export, food=FILES), TODAY, first=TODAY)


def test_nutrient_names(tmp_path):
    connection = connect(tmp_path, food=FILES)
    names = nutrient_names(connection)
    assert (len(names), names["b12_cobalamin_mcg"]) == (35, "Vitamin B12 (Cobalamin)")
    set_missing(connection, RANGES_KEY)
    with pytest.raises(NoFigures, match="reference_ranges.yaml is missing"):
        nutrient_names(connection)


def test_a_partly_logged_day_gives_no_status(tmp_path):
    """Also for a nutrient that is averaged over a single day: a status needs fully logged days."""
    connection = partly_logged_today(tmp_path, 0, 1)
    set_ranges(connection, iron_mg=1)
    assert not by_key(analyze_periods(connection, TODAY, first=TODAY))["iron_mg"].judged
    assert by_key(analyze_periods(connection, back(1), first=back(1)))["iron_mg"].judged


def test_no_figures_says_from_which_day_there_is_data(tmp_path):
    export = export_file(foods=[food(back(1).isoformat(), "Water"), *bread(-1)], made="2026-01-07T12:00:00")
    with pytest.raises(NoFigures) as raised:
        analyze_periods(connect(tmp_path, export, food=FILES), TODAY, first=back(4))
    assert str(raised.value) == (
        "No day from Thu 1 Jan 2026 to Mon 5 Jan 2026 has foods that can be counted, so there are no figures. "
        "No data before Sun 4 Jan 2026. Left out: Mon 5 Jan 2026 (no data), "
        "Sun 4 Jan 2026 (none of its foods could be counted). Nearest day that can be counted: Tue 6 Jan 2026.")


@pytest.mark.parametrize(("foods", "files", "change"), [
    ([], FILES, None), (bread(0), FILES, None), ([food("2026-01-03", "Water")], FILES, None),
    (bread(1), FILES, _no_ranges), (bread(1), FILES, _bad_ranges), (bread(1), BROKEN, None),
], ids=["no export", "only later data", "no day counts", "ranges missing", "ranges invalid", "no catalog"])
def test_no_figures_has_the_first_day_asked_for(tmp_path, foods, files, change):
    """The open problems of the asked days are looked up with it."""
    connection = connect(tmp_path, *([export_file(foods=foods)] if foods else []), food=files)
    if change:
        change(connection)
    with pytest.raises(NoFigures) as raised:
        analyze_periods(connection, back(1), first=back(3))
    assert raised.value.first == back(3)


# Doubts

PHOTO = {"grams": 100, "protein": 45, "fat": 25, "carbs": 70}  # more macros than its weight, so that is a placeholder
WEAK = {"macros": {"protein": 9, "fat": 5, "carbs": 14}, "confidence": "weak", "distance": 0.4}


def test_an_entry_with_several_doubts_counts_once(tmp_path):
    """A photo meal of a weakly matched food is uncertain twice."""
    files = food_files({"Test Bread": BREAD, "Test Lasagne": WEAK})
    foods = [*bread(0, kcal=300), food(TODAY.isoformat(), "Test Lasagne", 700, **PHOTO)]
    period = analyze_periods(connect(tmp_path, export_file(foods=foods), food=files), TODAY).periods[0]
    assert period.doubts == Doubts(70, (DoubtfulFood("Test Lasagne", 700, ("weak match", "estimated weight")),))


def test_only_the_entries_with_a_placeholder_are_uncertain(tmp_path):
    foods = [food(TODAY.isoformat(), "Test Bread", 300, grams=250), food(TODAY.isoformat(), "Test Bread", 700, **PHOTO)]
    period = analyze_periods(connect(tmp_path, export_file(foods=foods), food=FILES), TODAY).periods[0]
    assert period.doubts == Doubts(70, (DoubtfulFood("Test Bread", 700, ("estimated weight",)),))


REAL = {"grams": 100, "protein": 35, "carbs": 10}  # 25 g of protein more than in the recipe, or 100 kcal
FITTED = {"grams": 100, "protein": 71.5, "carbs": 56.5}  # 640 g of the recipe have 64 g of each, which is 60 kcal off


@pytest.mark.parametrize(("cells", "kcal", "reasons"), [
    (REAL, 400, ()),  # exactly GOOD_DISTANCE
    (REAL, 399, ("recipe fits poorly",)),
    (FITTED, 400, ("estimated weight",)),  # exactly GOOD_FIT_DISTANCE
    (FITTED, 399, ("estimated weight", "recipe fits poorly")),
    ({"grams": None}, 400, ()),  # nothing to compare the recipe with
], ids=["fits", "too far off", "fits at fitted grams", "too far off at fitted grams", "no distance"])
def test_a_recipe_that_fits_poorly(tmp_path, cells, kcal, reasons):
    files = food_files({}, {"salad": {"foods": ["Test Salad"], "ingredients": {11: 1}}},
                       {11: {"macros": {"protein": 10, "carbs": 10}}})
    foods = [food(TODAY.isoformat(), "Test Salad", kcal, **cells)]
    period = analyze_periods(connect(tmp_path, export_file(foods=foods), food=files), TODAY).periods[0]
    assert period.doubts == (Doubts(100, (DoubtfulFood("Test Salad", kcal, reasons),)) if reasons else Doubts(0, ()))


def test_foods_that_are_not_counted_are_in_no_share(tmp_path):
    files = food_files({"Test Bread": BREAD, "Test Feta": WEAK, "Water": {"text": "skip"}, "Test Bun": {"text": "bun"},
                        "Test Shake": {"text": "shake", "not_found": True}})  # the cookie has no text yet
    foods = [*bread(0, kcal=300), food(TODAY.isoformat(), "Test Feta", 100)]
    foods += [food(TODAY.isoformat(), name, 700, **cells) for cells in (PHOTO, {})
              for name in ("Water", "Test Bun", "Test Shake", "Test Cookie")]
    period = analyze_periods(connect(tmp_path, export_file(foods=foods), food=files), TODAY).periods[0]
    assert period.doubts == Doubts(25, (DoubtfulFood("Test Feta", 100, ("weak match",)),))


def test_each_period_has_its_own_doubts(tmp_path):
    files = food_files({"Test Bread": BREAD, "Test Feta": WEAK})
    foods = [*bread(*range(7), kcal=100), food(back(20).isoformat(), "Test Feta", 300)]
    short, long = analyze_periods(connect(tmp_path, export_file(foods=foods), food=files), TODAY).periods
    assert short.doubts == Doubts(0, ())
    assert long.doubts == Doubts(30, (DoubtfulFood("Test Feta", 300, ("weak match",)),))


def test_a_small_share_is_given_too(tmp_path):
    """The tool leaves it out below 10%, `make analyze` won't."""
    files = food_files({"Test Bread": BREAD, "Test Feta": WEAK})
    foods = [*bread(0, kcal=980), food(TODAY.isoformat(), "Test Feta", 20)]
    period = analyze_periods(connect(tmp_path, export_file(foods=foods), food=files), TODAY).periods[0]
    assert period.doubts == Doubts(2, (DoubtfulFood("Test Feta", 20, ("weak match",)),))


def test_entries_without_calories(tmp_path):
    export = export_file(foods=[food(TODAY.isoformat(), "Test Feta", None)])
    period = analyze_periods(connect(tmp_path, export, food=food_files({"Test Feta": WEAK})), TODAY).periods[0]
    assert period.doubts == Doubts(0, (DoubtfulFood("Test Feta", 0, ("weak match",)),))


def test_doubtful_foods_with_the_most_calories_come_first(tmp_path):
    files = food_files({name: WEAK for name in ("Test Feta", "Test Cake", "Test Soup")})
    foods = [food(back(one).isoformat(), name, kcal) for one, name, kcal in (
        (1, "Test Feta", 200), (1, "Test Soup", 150), (0, "Test Cake", 200), (0, "Test Soup", 150))]
    period = analyze_periods(connect(tmp_path, export_file(foods=foods), food=files), TODAY).periods[0]
    assert [(one.name, one.kcal) for one in period.doubts.foods] == [
        ("Test Soup", 300), ("Test Cake", 200), ("Test Feta", 200)]


def test_it_needs_neither_an_installed_package_nor_the_server():
    """The ingest function will use it too, and the server's package has no yaml."""
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import omni_pilot_cloud.micronutrients; "
            "assert 'omni_pilot_cloud.server' not in sys.modules")
    run = subprocess.run([sys.executable, "-I", "-S", "-c", code, str(ROOT / "src")], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
