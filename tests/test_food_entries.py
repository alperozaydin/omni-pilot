"""tests/test_food_entries.py"""
from copy import deepcopy

import pytest

from omni_pilot.food_entries import (
    is_approved,
    is_kept,
    is_storable_text,
    is_usable_ingredient,
    is_usable_match,
    needs_no_lookup_text,
    with_key_units,
)


@pytest.mark.parametrize(("entry", "approved"), [
    ({"usda_fdc_id": 5, "reviewed_fdc_id": 5}, True),
    ({"usda_fdc_id": 5, "reviewed_fdc_id": 5, "confidence": "weak"}, True),
    ({"usda_fdc_id": 5, "reviewed_fdc_id": 6}, False),
    ({"usda_fdc_id": 5}, False),
    ({"usda_fdc_id": None, "reviewed_fdc_id": None}, False),
    ({"not_found": True}, False),
])
def test_a_match_is_approved_while_the_mark_names_it(entry, approved):
    assert is_approved(entry) is approved


@pytest.mark.parametrize(("value", "storable"), [
    ("Müsli 🥣", True), ("", True), ("half a character \ud83e", False), (None, False), (7, False),
])
def test_a_text_with_half_a_character_cannot_be_stored(value, storable):
    assert is_storable_text(value) is storable


MACROS = {"protein_g": 7, "fat_g": 1.5, "carbs_g": 0, "fiber_g": None}
MATCH = {"original_name": "Feta", "usda_query": "Feta", "usda_name": "Cheese, feta", "usda_fdc_id": 5,
         "per_100g": {"iron_mg": 2.5, "retinol_mcg": None}, "usda_macros": MACROS, "confidence": "good",
         "macro_distance": 0.1, "reviewed_fdc_id": 5}

DAMAGE = [
    {"usda_name": 5}, {"per_100g": None}, {"per_100g": []}, {"per_100g": {"iron_mg": "x"}},
    {"per_100g": {"iron_mg": True}}, {"per_100g": {"iron_mg": float("nan")}}, {"per_100g": {"iron_mg": 10**400}},
    {"usda_macros": 5}, {"usda_macros": {**MACROS, "fat_g": "x"}},
]
ONLY_A_MATCH = [{"usda_fdc_id": "5"}, {"usda_fdc_id": True}, {"confidence": 5}, {"macro_distance": "x"}]
ONLY_AN_INGREDIENT = [{"usda_macros": None}, {"usda_macros": {"protein_g": 7}}]


@pytest.mark.parametrize("damage", DAMAGE + ONLY_A_MATCH, ids=str)
def test_a_match_with_an_unusable_field_is_damaged(damage):
    assert not is_usable_match({**MATCH, **damage})


@pytest.mark.parametrize("change", [{}, {"usda_name": None}, {"per_100g": {}}, *ONLY_AN_INGREDIENT], ids=str)
def test_a_match_may_lack_a_name_or_macros(change):
    assert is_usable_match({**MATCH, **change})


def test_an_old_match_with_nothing_but_nutrients_is_usable():
    assert is_usable_match({"per_100g": {}})
    assert not is_usable_match({})


@pytest.mark.parametrize("damage", DAMAGE + ONLY_AN_INGREDIENT, ids=str)
def test_an_ingredient_with_an_unusable_field_or_without_a_macro_is_damaged(damage):
    assert not is_usable_ingredient({**MATCH, **damage})


@pytest.mark.parametrize("change", [{}, {"usda_name": None}, *ONLY_A_MATCH], ids=str)
def test_an_ingredient_needs_only_its_nutrients_and_macros(change):
    assert is_usable_ingredient({**MATCH, **change})


@pytest.mark.parametrize(("change", "kept"), [
    ({}, True), ({"confidence": "weak", "match_version": 0}, True), ({"reviewed_fdc_id": 6}, False),
    ({"per_100g": None}, False), ({"not_found": True}, False),
])
def test_a_match_is_kept_when_it_is_approved_and_not_damaged(change, kept):
    assert is_kept({**MATCH, **change}) is kept
    assert needs_no_lookup_text({**MATCH, **change}) is kept


def test_a_kept_match_of_another_text_still_needs_that_text():
    entry = {**MATCH, "usda_query": "cheese, feta"}
    assert is_kept(entry) and not needs_no_lookup_text(entry)


def test_old_epa_and_dha_are_converted_from_grams():
    old = {**MATCH, "per_100g": {"omega3_epa_mg": 0.69, "omega3_dha_mg": None, "iron_mg": 1.0}}
    before = deepcopy(old)
    assert with_key_units(old) == {
        **MATCH, "per_100g": {"epa_mg": pytest.approx(690.0), "dha_mg": None, "iron_mg": 1.0},
    }
    assert old == before


@pytest.mark.parametrize("entry", [
    {**MATCH, "per_100g": {"epa_mg": 690.0, "dha_mg": None}},
    {"original_name": "Feta", "not_found": True},
    {**MATCH, "per_100g": None}, {**MATCH, "per_100g": []}, {**MATCH, "per_100g": {"omega3_epa_mg": "x"}},
], ids=lambda entry: str(entry.get("per_100g", "not found")))
def test_nothing_to_convert_gives_the_same_entry(entry):
    assert with_key_units(entry) is entry


def test_a_new_value_wins_over_an_old_one():
    entry = {"per_100g": {"omega3_epa_mg": 0.5, "epa_mg": 7.0}}
    assert with_key_units(entry) == {"per_100g": {"epa_mg": 7.0}}
