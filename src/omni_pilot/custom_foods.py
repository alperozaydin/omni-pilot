"""Custom foods: fixed recipes of USDA ingredients, read from custom_foods.yaml.

The file is human-owned: the app only reads it. A food listed in a recipe is
never translated or searched for; its nutrients come from the recipe's
ingredients, each fixed by its USDA FoodData Central ID.
"""
from __future__ import annotations

import math
import os
from typing import TextIO, TypedDict

import yaml

from omni_pilot.analysis_inputs import recipe_macros as recipe_macros

_RECIPE_KEYS = {"foods", "ingredients"}
_INGREDIENT_KEYS = {"fdc_id", "amount"}


class CustomFoodsError(ValueError):
    """custom_foods.yaml is malformed. The message names the recipe and the problem.

    `recipe_number` counts the recipes in the order of the file, from 1, for
    messages that may not hold a name. None when no single recipe is the problem.
    """

    def __init__(self, message: str, recipe_number: int | None = None):
        super().__init__(message)
        self.recipe_number = recipe_number


class _DuplicateKeyError(yaml.YAMLError):
    """A mapping in custom_foods.yaml repeats a key; raised while constructing the mapping."""


class _StrictKeyLoader(yaml.SafeLoader):
    """A SafeLoader that rejects mappings with a repeated key instead of keeping the last one.

    Without this, two `green_salad:` blocks (or a repeated `fdc_id:` within one
    ingredient) silently collapse to a single value and the earlier one is lost.
    """


def _construct_mapping_no_duplicates(loader: yaml.SafeLoader, node: yaml.MappingNode) -> dict:
    seen: set[object] = set()
    mapping: dict = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=True)
        if key in seen:
            raise _DuplicateKeyError(f"repeated key {key!r} on line {key_node.start_mark.line + 1}")
        seen.add(key)
        mapping[key] = loader.construct_object(value_node, deep=True)
    return mapping


_StrictKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping_no_duplicates
)


class Ingredient(TypedDict):
    fdc_id: int
    share: float  # amount / sum of the recipe's amounts; a recipe's shares sum to 1


class Recipe(TypedDict):
    name: str
    foods: list[str]
    ingredients: list[Ingredient]


class CustomFoods(TypedDict):
    recipes: dict[str, Recipe]  # recipe name -> recipe
    by_food: dict[str, str]  # logged food name -> recipe name


def no_custom_foods() -> CustomFoods:
    return {"recipes": {}, "by_food": {}}


def load_custom_foods(path: str) -> CustomFoods:
    """Load and validate custom_foods.yaml. A missing file means no recipes."""
    if not os.path.exists(path):
        return no_custom_foods()
    try:
        with open(path) as f:
            return parse_custom_foods(f)
    except OSError as e:
        raise CustomFoodsError(f"cannot be read: {e}") from e


def parse_custom_foods(content: bytes | str | TextIO) -> CustomFoods:
    """Read and validate the content of custom_foods.yaml.

    Empty or comment-only content means no recipes. An invalid recipe raises
    CustomFoodsError rather than falling back to a USDA search, so a broken
    recipe can never go unnoticed. Some broken YAML raises another error: a
    date like 2024-99-99 a ValueError, a list as a key a TypeError, thousands
    of nested brackets a RecursionError. An open file is taken too, because
    YAML's errors name the file only then.
    """
    try:
        data = yaml.load(content, Loader=_StrictKeyLoader)
    except yaml.YAMLError as e:
        raise CustomFoodsError(f"not valid YAML: {e}") from e
    if data is None:
        return no_custom_foods()
    if not isinstance(data, dict):
        raise CustomFoodsError("the top level must map recipe names to recipes")

    result = no_custom_foods()
    for number, (name, body) in enumerate(data.items(), start=1):
        recipe = _parse_recipe(str(name), body, number)
        for food in recipe["foods"]:
            if food in result["by_food"]:
                raise CustomFoodsError(
                    f"recipe '{recipe['name']}': food '{food}' is already listed in "
                    f"recipe '{result['by_food'][food]}'",
                    number,
                )
            result["by_food"][food] = recipe["name"]
        result["recipes"][recipe["name"]] = recipe
    return result


def _parse_recipe(name: str, body: object, number: int) -> Recipe:
    def fail(problem: str) -> CustomFoodsError:
        return CustomFoodsError(f"recipe '{name}': {problem}", number)

    if not isinstance(body, dict):
        raise fail("must be a mapping with 'foods' and 'ingredients'")
    unknown = sorted(str(key) for key in body if key not in _RECIPE_KEYS)
    if unknown:
        raise fail(f"unknown key(s) {', '.join(unknown)}")

    foods = body.get("foods")
    if not isinstance(foods, list) or not foods:
        raise fail("'foods' must be a non-empty list of food names")
    for food in foods:
        if not isinstance(food, str) or not food.strip():
            raise fail(
                "every entry in 'foods' must be a non-empty food name, "
                f'got {food!r} (quote names like "Yes" or "2024")'
            )

    ingredients = body.get("ingredients")
    if not isinstance(ingredients, list) or not ingredients:
        raise fail("'ingredients' must be a non-empty list")
    amounts: list[tuple[int, float]] = []
    for position, ingredient in enumerate(ingredients, start=1):
        if not isinstance(ingredient, dict) or set(ingredient) != _INGREDIENT_KEYS:
            raise fail(f"ingredient {position} must have exactly 'fdc_id' and 'amount'")
        fdc_id, amount = ingredient["fdc_id"], ingredient["amount"]
        # bool is an int in Python, but "fdc_id: true" is a typo, not an ID
        if isinstance(fdc_id, bool) or not isinstance(fdc_id, int) or fdc_id <= 0:
            raise fail(f"ingredient {position}: fdc_id must be a positive whole number, got {fdc_id!r}")
        if (
            isinstance(amount, bool) or not isinstance(amount, (int, float))
            or not math.isfinite(amount) or amount <= 0
        ):
            raise fail(f"ingredient {position}: amount must be a positive, finite number, got {amount!r}")
        if any(fdc_id == seen for seen, _ in amounts):
            raise fail(f"fdc_id {fdc_id} is listed twice")
        amounts.append((fdc_id, float(amount)))

    total = sum(amount for _, amount in amounts)
    return Recipe(
        name=name,
        foods=[food.strip() for food in foods],
        ingredients=[Ingredient(fdc_id=fdc_id, share=amount / total) for fdc_id, amount in amounts],
    )
