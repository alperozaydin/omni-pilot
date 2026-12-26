"""The whole analysis as data. `test_micronutrients.py` has the figures, the days and the doubts themselves."""
from __future__ import annotations

import json
import sqlite3
from datetime import date, timedelta

import pytest

from omni_pilot.analysis_inputs import NUTRIENT_CATEGORIES
from omni_pilot_cloud import RANGES_KEY, SUPPLEMENTS_KEY
from omni_pilot_cloud.config_files import replace_config
from omni_pilot_cloud.full_analysis import full_analysis
from omni_pilot_cloud.micronutrients import NoFigures
from tests_cloud.helpers import connect, export_file, food, food_files, quick_day

TODAY = date(2026, 1, 5)
BREAD = {"nutrients": {"iron_mg": 1, "vitamin_c_mg": 2}}
WEAK = {"macros": {"protein": 9, "fat": 5, "carbs": 14}, "confidence": "weak", "distance": 0.4}
PHOTO = {"grams": 100, "protein": 45, "fat": 25, "carbs": 70}  # five times WEAK's macros, at a placeholder weight


def back(days: int) -> str:
    return (TODAY - timedelta(days=days)).isoformat()


def eaten(name: str, *days: int, kcal: float | None = 300, **cells: object) -> list[dict]:
    """This food on each of these days, counted back from today."""
    return [food(back(one), name, kcal, **cells) for one in days]


def by_name(found: dict) -> dict[str, dict]:
    return {row["name"]: row for row in found["nutrients"]}


def names_of(connection: sqlite3.Connection) -> list[str]:
    """The nutrients by category, as the ranges call them."""
    [content] = connection.execute("SELECT content_json FROM config_files WHERE source_key = ?",
                                   (RANGES_KEY,)).fetchone()
    nutrients = json.loads(content)["nutrients"]
    return [nutrients[key]["name"] for keys in NUTRIENT_CATEGORIES.values() for key in keys]


def test_all_nutrients_by_category(tmp_path):
    connection = connect(tmp_path, export_file(foods=eaten("Test Bread", *range(28), grams=100)),
                         food=food_files({"Test Bread": BREAD}))
    found = full_analysis(connection, None, TODAY)
    assert [row["name"] for row in found["nutrients"]] == names_of(connection)
    assert [row["category"] for row in found["nutrients"]] == [
        category for category, keys in NUTRIENT_CATEGORIES.items() for _ in keys]
    assert len(found["nutrients"]) == 35
    assert by_name(found)["Iron"] == {
        "category": "Minerals", "name": "Iron", "unit": "mg", "amount": 6, "at_least": False, "target": 11, "share": 54,
        "status": "below target", "counted": 28, "wanted": 28, "limit": 45, "limit_covers": None, "supplement": 5,
        "usda_data": 100, "above": None, "needed": 28}
    zinc = by_name(found)["Zinc"]
    assert (zinc["amount"], zinc["at_least"], zinc["supplement"], zinc["usda_data"]) == (0, True, None, 0)
    assert (found["first"], found["last"], found["supplements"]) == (None, "2026-01-05", "ok")


def test_the_answer_survives_json(tmp_path):
    files = food_files({"Test Bread": BREAD, "Test Feta": WEAK, "Water": {"text": "skip"}},
                       {"salad": {"foods": ["Test Salad"], "ingredients": {11: 3, 12: 2}}}, {11: {}, 12: {}})
    foods = [*eaten("Test Bread", 0, 2), *eaten("Test Feta", 0, **PHOTO), *eaten("Test Salad", 0), *eaten("Water", 0),
             *eaten("Test Cookie", 0)]
    found = full_analysis(connect(tmp_path, export_file(foods=foods), food=files), None, TODAY)
    [period, _] = found["periods"]
    assert period["left_out"] == [{"reason": "no data", "days": ["2026-01-04"]}]
    assert found["recipes"] and period["uncertain"] and period["not_counted"]

    def lists(value: object) -> object:
        if isinstance(value, dict):
            return {key: lists(one) for key, one in value.items()}
        return [lists(one) for one in value] if isinstance(value, (list, tuple)) else value

    assert json.loads(json.dumps(found)) == lists(found)


def test_every_doubt_has_its_detail(tmp_path):
    files = food_files(
        {"Test Bread": BREAD, "Test Feta": WEAK, "Test Ramen": {"macros": WEAK["macros"]}, "Test Soup": {"macros": {}},
         "Test Lasagne": WEAK},
        {"salad": {"foods": ["Test Salad"], "ingredients": {11: 1}}}, {11: {"macros": {"protein": 10, "carbs": 10}}})
    foods = [
        *eaten("Test Bread", 0, kcal=4900), *eaten("Test Feta", 0, kcal=30),
        *eaten("Test Ramen", 0, 0, kcal=12, **PHOTO), *eaten("Test Soup", 0, kcal=20, **PHOTO),
        *eaten("Test Lasagne", 0, kcal=16, **PHOTO),
        *eaten("Test Salad", 0, kcal=10, grams=100, protein=22.5, carbs=10),  # 50 kcal off, of at least 50
    ]
    period = full_analysis(connect(tmp_path, export_file(foods=foods), food=files), None, TODAY)["periods"][0]
    assert period["uncertain_pct"] == pytest.approx(2)

    def uncertain(name: str, *reasons: str, usda_name=None, match_off=None, estimates=(), recipe_off=None) -> dict:
        return {"name": name, "reasons": list(reasons), "usda_name": usda_name, "match_off": match_off,
                "estimates": [{"logged_g": 100, "estimated_g": grams} for grams in estimates],
                "recipe_off": recipe_off}

    fitted = pytest.approx(500)
    assert period["uncertain"] == [
        uncertain("Test Feta", "weak match", usda_name="USDA Test Feta", match_off=0.4),
        uncertain("Test Ramen", "estimated weight", estimates=(fitted, fitted)),
        uncertain("Test Soup", "estimated weight", estimates=(None,)),
        uncertain("Test Lasagne", "weak match", "estimated weight", usda_name="USDA Test Lasagne", match_off=0.4,
                  estimates=(fitted,)),
        uncertain("Test Salad", "recipe fits poorly", recipe_off=pytest.approx(1)),
    ]


def test_an_uncertain_food_without_weight(tmp_path):
    """The app's own list of weak matches leaves it out."""
    foods = [*eaten("Test Bread", 0), *eaten("Test Feta", 0, grams=None)]
    files = food_files({"Test Bread": BREAD, "Test Feta": WEAK})
    period = full_analysis(connect(tmp_path, export_file(foods=foods), food=files), None, TODAY)["periods"][0]
    assert period["uncertain"] == [{"name": "Test Feta", "reasons": ["weak match"], "usda_name": None,
                                    "match_off": None, "estimates": [], "recipe_off": None}]
    assert period["uncertain_pct"] == 50


def test_recipes_skipped_foods_and_fiber(tmp_path):
    files = food_files(
        {"Test Bread": {"nutrients": {"fiber_g": 2}}, "Water": {"text": "skip"}},
        {"salad": {"foods": ["Test Salad", "Test Bowl", "Test Mix"], "ingredients": {11: 3, 12: 2}}},
        {fdc_id: {"nutrients": {}, "macros": {"protein": 10, "carbs": 10}} for fdc_id in (11, 12)})
    foods = [
        # The second one fits better, but its weight was fitted, so less is allowed.
        *eaten("Test Salad", 0, kcal=100, grams=100, protein=15, carbs=10),
        *eaten("Test Bowl", 20, kcal=399, grams=100, protein=71.5, carbs=56.5),
        *eaten("Test Mix", 20, grams=None), *eaten("Water", 20),
        *eaten("Test Bread", 0, grams=100, fiber=6), *eaten("Test Bread", 1, 20, grams=100),
    ]
    found = full_analysis(connect(tmp_path, export_file(foods=foods), food=files), None, TODAY)
    assert found["recipes"] == [{
        "name": "salad", "ingredients": [("USDA 11", pytest.approx(60)), ("USDA 12", pytest.approx(40))],
        "foods": [
            {"name": "Test Bowl", "off": pytest.approx(60 / 399), "fits_poorly": True},
            {"name": "Test Salad", "off": pytest.approx(0.2), "fits_poorly": False},
        ]}]
    assert found["skipped"] == ["Water"]
    assert found["logged_fiber_pct"] == 75  # over 28 days, it would be 60


def test_a_short_period_without_days(tmp_path):
    connection = connect(tmp_path, export_file(foods=eaten("Test Bread", 20, grams=100)),
                         food=food_files({"Test Bread": BREAD}))
    found = full_analysis(connection, None, TODAY)
    vitamin_c, iron = by_name(found)["Vitamin C"], by_name(found)["Iron"]
    assert vitamin_c == {
        "category": "Vitamins", "name": "Vitamin C", "unit": "mg", "amount": None, "at_least": False, "target": 110,
        "share": None, "status": "no data", "counted": 0, "wanted": 7, "limit": None, "limit_covers": None,
        "supplement": None, "usda_data": None, "above": None, "needed": 7}
    assert (iron["amount"], iron["status"], iron["counted"], iron["wanted"]) == (6, "below target", 1, 28)
    [short, long] = found["periods"]
    assert short == {
        "wanted": 7, "counted": [], "searched": 14,
        "left_out": [{"reason": "no data", "days": [back(one) for one in range(13, -1, -1)]}], "no_data_before": None,
        "partly_logged": False, "not_counted": [], "not_counted_pct": 0, "uncertain_pct": 0, "uncertain": []}
    assert (long["wanted"], long["counted"], long["searched"]) == (28, [back(20)], 21)
    assert found["logged_fiber_pct"] is None


@pytest.mark.parametrize(("nutrient", "eaten_amounts", "supplement", "above"), [
    ("Sodium", {"sodium_mg": 600}, {"sodium_mg": 600},
     {"figure": 3000, "sources": [("Test A", 20), ("Test B", 20), ("Test C", 20)]}),
    ("Magnesium", {"magnesium_mg": 900}, {"magnesium_mg": 400},
     {"figure": 400, "sources": [("supplement", 100)]}),
    ("Vitamin A", {"vitamin_a_mcg": 5000, "retinol_mcg": 800}, {"vitamin_a_mcg": 800},
     {"figure": 4000, "sources": [("Test A", 20), ("Test B", 20), ("Test C", 20)]}),
], ids=["daily average", "supplements", "retinol"])
def test_above_a_limit(tmp_path, nutrient, eaten_amounts, supplement, above):
    names = [f"Test {letter}" for letter in "ABCD"]
    files = food_files({name: {"nutrients": eaten_amounts} for name in names})
    foods = [row for name in names for row in eaten(name, *range(28), grams=100)]
    connection = connect(tmp_path, export_file(foods=foods), food=files)
    replace_config(connection, SUPPLEMENTS_KEY, supplement, '"e"')
    row = by_name(full_analysis(connection, None, TODAY))[nutrient]
    assert row["status"] == "above limit"
    assert row["limit_covers"] == {"Magnesium": "supplements", "Vitamin A": "retinol"}.get(nutrient)
    assert row["above"] == {"figure": above["figure"], "sources": [
        {"name": name, "percent": pytest.approx(percent)} for name, percent in above["sources"]]}

    row = by_name(full_analysis(connection, TODAY, TODAY))[nutrient]
    assert (row["status"], row["above"]) == ("too few days", None)


def test_named_days(tmp_path):
    export = export_file([quick_day(back(one), expenditure=2400) for one in (0, 2)],
                         [*eaten("Test Bread", 0, grams=100), *eaten("Test Bread", 2, kcal=2300, grams=100)])
    connection = connect(tmp_path, export, food=food_files({"Test Bread": BREAD}))
    found = full_analysis(connection, date(2026, 1, 1), TODAY)
    assert (found["first"], found["last"]) == ("2026-01-01", "2026-01-05")
    [period] = found["periods"]
    assert {key: period[key] for key in ("wanted", "counted", "searched", "left_out", "no_data_before",
                                         "partly_logged")} == {
        "wanted": None, "counted": ["2026-01-03"], "searched": 3, "left_out": [
            {"reason": "no data", "days": ["2026-01-04"]}, {"reason": "partly logged", "days": ["2026-01-05"]}],
        "no_data_before": "2026-01-03", "partly_logged": False}
    iron = by_name(found)["Iron"]
    assert (iron["status"], iron["counted"], iron["wanted"], iron["needed"]) == ("too few days", 1, None, 28)

    [period] = full_analysis(connection, TODAY, TODAY)["periods"]
    assert (period["counted"], period["partly_logged"], period["no_data_before"]) == (["2026-01-05"], True, None)


def test_no_figures_is_raised(tmp_path):
    connection = connect(tmp_path, export_file(foods=eaten("Test Bread", 0)), food=food_files({"Test Bread": BREAD}))
    connection.execute("UPDATE config_files SET state = 'missing', content_json = NULL WHERE source_key = ?",
                       (RANGES_KEY,))
    with pytest.raises(NoFigures) as raised:
        full_analysis(connection, None, TODAY)
    assert raised.value.reason == "no_targets"
