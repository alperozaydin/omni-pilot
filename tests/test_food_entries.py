"""tests/test_food_entries.py"""
import pytest

from omni_pilot.food_entries import is_approved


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
