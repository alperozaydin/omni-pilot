"""Custom food recipe loading, validation and macro combination."""
from __future__ import annotations

import re
import textwrap

import pytest

from omni_pilot.custom_foods import (
    CustomFoodsError,
    load_custom_foods,
    no_custom_foods,
    parse_custom_foods,
    recipe_macros,
)

EXAMPLE_PATH = "config/custom_foods.example.yaml"
ONE = "[{fdc_id: 1, amount: 1}]"


def _write(tmp_path, text: str) -> str:
    path = tmp_path / "custom_foods.yaml"
    path.write_text(textwrap.dedent(text))
    return str(path)


class TestLoadCustomFoods:
    def test_loads_recipes_with_shares_and_food_index(self, tmp_path):
        path = _write(tmp_path, """
            caprese:
              foods: [Salat Caprese]
              ingredients:
                - {fdc_id: 170457, amount: 150}
                - {fdc_id: 170845, amount: 50}
            green_salad:
              foods: [Misch Salat Rohkost, Salat Manhattan]
              ingredients:
                - {fdc_id: 169249, amount: 1}
                - {fdc_id: 170457, amount: 1}
        """)

        custom = load_custom_foods(path)

        # Relative amounts are scaled to shares that sum to 1
        assert custom["recipes"]["caprese"] == {
            "name": "caprese",
            "foods": ["Salat Caprese"],
            "ingredients": [{"fdc_id": 170457, "share": 0.75}, {"fdc_id": 170845, "share": 0.25}],
        }
        # The same fdc_id may appear in several recipes
        assert custom["recipes"]["green_salad"]["ingredients"] == [
            {"fdc_id": 169249, "share": 0.5}, {"fdc_id": 170457, "share": 0.5},
        ]
        assert custom["by_food"] == {
            "Salat Caprese": "caprese", "Misch Salat Rohkost": "green_salad", "Salat Manhattan": "green_salad",
        }

    @pytest.mark.parametrize("text", [None, "", "# only a comment\n"])
    def test_missing_empty_or_comment_only_file_has_no_recipes(self, tmp_path, text):
        path = str(tmp_path / "custom_foods.yaml") if text is None else _write(tmp_path, text)
        assert load_custom_foods(path) == {"recipes": {}, "by_food": {}}

    def test_example_file_is_valid(self):
        custom = load_custom_foods(EXAMPLE_PATH)
        assert set(custom["recipes"]) == {"green_salad", "caprese"}

    def test_food_names_are_stripped(self, tmp_path):
        path = _write(tmp_path, f'caprese: {{foods: ["Salat Caprese "], ingredients: {ONE}}}\n')

        custom = load_custom_foods(path)

        assert custom["recipes"]["caprese"]["foods"] == ["Salat Caprese"]
        assert custom["by_food"] == {"Salat Caprese": "caprese"}

    def test_cannot_be_read_raises_custom_foods_error(self, tmp_path):
        with pytest.raises(CustomFoodsError, match="cannot be read"):
            load_custom_foods(str(tmp_path))

    @pytest.mark.parametrize(("text", "message"), [
        ("caprese: {foods: [A", "not valid YAML"),
        ("- a\n- b\n", "the top level must map recipe names to recipes"),
        ("caprese: [1, 2]\n", "recipe 'caprese': must be a mapping with 'foods' and 'ingredients'"),
        (f"caprese: {{foods: [A], ingredient: {ONE}}}\n", "recipe 'caprese': unknown key(s) ingredient"),
        (f"caprese: {{ingredients: {ONE}}}\n", "recipe 'caprese': 'foods' must be a non-empty list of food names"),
        (f"caprese: {{foods: [], ingredients: {ONE}}}\n", "'foods' must be a non-empty list of food names"),
        (f"caprese: {{foods: ['  '], ingredients: {ONE}}}\n", "every entry in 'foods' must be a non-empty food name"),
        (f"caprese: {{foods: [42], ingredients: {ONE}}}\n", "every entry in 'foods' must be a non-empty food name"),
        (
            f"caprese: {{foods: [Yes], ingredients: {ONE}}}\n",
            "every entry in 'foods' must be a non-empty food name, got True",
        ),
        ("caprese: {foods: [A], ingredients: []}\n", "recipe 'caprese': 'ingredients' must be a non-empty list"),
        ("caprese: {foods: [A], ingredients: [{fdc_id: 1}]}\n",
         "ingredient 1 must have exactly 'fdc_id' and 'amount'"),
        ("caprese: {foods: [A], ingredients: [{fdc_id: 1, amount: 1, name: x}]}\n",
         "ingredient 1 must have exactly 'fdc_id' and 'amount'"),
        ("caprese: {foods: [A], ingredients: [{fdc_id: 0, amount: 1}]}\n",
         "ingredient 1: fdc_id must be a positive whole number, got 0"),
        ("caprese: {foods: [A], ingredients: [{fdc_id: true, amount: 1}]}\n",
         "ingredient 1: fdc_id must be a positive whole number, got True"),
        ("caprese: {foods: [A], ingredients: [{fdc_id: '170457', amount: 1}]}\n",
         "ingredient 1: fdc_id must be a positive whole number, got '170457'"),
        ("caprese: {foods: [A], ingredients: [{fdc_id: 1, amount: -5}]}\n",
         "ingredient 1: amount must be a positive, finite number, got -5"),
        ("caprese: {foods: [A], ingredients: [{fdc_id: 1, amount: .nan}]}\n",
         "ingredient 1: amount must be a positive, finite number, got nan"),
        ("caprese: {foods: [A], ingredients: [{fdc_id: 1, amount: .inf}]}\n",
         "ingredient 1: amount must be a positive, finite number, got inf"),
        ("caprese: {foods: [A], ingredients: [{fdc_id: 1, amount: 1}, {fdc_id: 1, amount: 2}]}\n",
         "recipe 'caprese': fdc_id 1 is listed twice"),
        (f"a: {{foods: [X], ingredients: {ONE}}}\nb: {{foods: [X], ingredients: {ONE}}}\n",
         "recipe 'b': food 'X' is already listed in recipe 'a'"),
        (f"a: {{foods: [X, X], ingredients: {ONE}}}\n", "recipe 'a': food 'X' is already listed in recipe 'a'"),
        (
            "green_salad: {foods: [A], ingredients: " + ONE + "}\n"
            "green_salad: {foods: [B], ingredients: " + ONE + "}\n",
            "repeated key 'green_salad' on line 2",
        ),
        (
            "caprese:\n  foods: [A]\n  ingredients:\n    - {fdc_id: 1, fdc_id: 2, amount: 3}\n",
            "repeated key 'fdc_id' on line 4",
        ),
    ])
    def test_rejects_invalid_file(self, tmp_path, text, message):
        path = _write(tmp_path, text)
        with pytest.raises(CustomFoodsError, match=re.escape(message)):
            load_custom_foods(path)

    def test_a_yaml_error_names_the_file(self, tmp_path):
        path = _write(tmp_path, "a: [\n")
        with pytest.raises(CustomFoodsError) as raised:
            load_custom_foods(path)
        assert f'in "{path}", line 2, column 1' in str(raised.value)


def test_recipes_are_read_from_bytes():
    found = parse_custom_foods(b"salad:\n  foods: [Test Salat]\n  ingredients: [{fdc_id: 1, amount: 3}]\n")
    assert found["by_food"] == {"Test Salat": "salad"}
    assert parse_custom_foods(b"") == no_custom_foods()


@pytest.mark.parametrize(("content", "number"), [
    ("a: {foods: [A], ingredients: [{fdc_id: 1, amount: 1}]}\nb: 5\n", 2),
    (
        "a: {foods: [A], ingredients: [{fdc_id: 1, amount: 1}]}\n"
        "b: {foods: [A], ingredients: [{fdc_id: 1, amount: 1}]}\n",
        2,
    ),
    ("a: {foods: [], ingredients: []}\n", 1),
    ("- a\n", None),
    ("a: [\n", None),
    (f"a: {{foods: [A], ingredients: {ONE}}}\na: {{foods: [B], ingredients: {ONE}}}\n", None),
])
def test_an_error_has_the_number_of_the_recipe(content, number):
    with pytest.raises(CustomFoodsError) as raised:
        parse_custom_foods(content)
    assert raised.value.recipe_number == number


class TestRecipeMacros:
    TOMATO = {"protein_g": 0.88, "fat_g": 0.2, "carbs_g": 3.89, "fiber_g": 1.2}
    MOZZARELLA = {"protein_g": 22.2, "fat_g": 22.1, "carbs_g": 2.4, "fiber_g": 0.0}

    def test_share_weighted_sum(self):
        macros = recipe_macros([(0.75, self.TOMATO), (0.25, self.MOZZARELLA)])
        assert macros["protein_g"] == pytest.approx(6.21)
        assert macros["fat_g"] == pytest.approx(5.675)
        assert macros["carbs_g"] == pytest.approx(3.5175)
        assert macros["fiber_g"] == pytest.approx(0.9)

    def test_macro_missing_in_any_ingredient_is_none(self):
        mozzarella = {**self.MOZZARELLA, "fiber_g": None}
        macros = recipe_macros([(0.75, self.TOMATO), (0.25, mozzarella)])
        assert macros["fiber_g"] is None
        assert macros["protein_g"] == pytest.approx(6.21)
