"""What the Micronutrient Analysis takes in, and the calculations shared with it.

Standard library and matcher.py only: the MCP server runs the analysis too, and
its package has none of the app's dependencies. The modules these names came
from (enricher.py, parser.py, config.py, custom_foods.py, reporter.py) still
offer them.
"""
from __future__ import annotations

from typing import TypedDict

from omni_pilot.matcher import LoggedMacros, LoggedTotals, UsdaMacros, fitted_distance, macro_distance

RETINOL_KEY = "retinol_mcg"

# Nutrient category grouping by key
NUTRIENT_CATEGORIES = {
    "Vitamins": [
        "vitamin_a_mcg", "vitamin_c_mg", "vitamin_d_mcg", "vitamin_e_mg",
        "vitamin_k_mcg", "b1_thiamine_mg", "b2_riboflavin_mg", "b3_niacin_mg",
        "b5_pantothenic_acid_mg", "b6_pyridoxine_mg", "b12_cobalamin_mcg",
        "folate_mcg",
    ],
    "Minerals": [
        "calcium_mg", "iron_mg", "zinc_mg", "magnesium_mg", "manganese_mg",
        "phosphorus_mg", "potassium_mg", "selenium_mcg", "copper_mg", "sodium_mg",
    ],
    "Other": [
        "fiber_g", "choline_mg", "omega3_ala_g", "omega3_epa_dha_mg",
    ],
    "Amino Acids": [
        "histidine_g", "isoleucine_g", "leucine_g", "lysine_g",
        "methionine_cysteine_g", "phenylalanine_tyrosine_g",
        "threonine_g", "tryptophan_g", "valine_g",
    ],
}

# What a nutrient's `ul` is compared with, when not the whole daily average.
UL_APPLIES_TO: frozenset[str] = frozenset({"supplements", "retinol"})


class LowConfidenceMatch(TypedDict):
    usda_name: str
    macro_distance: float | None


class UsdaFood(TypedDict):
    fdc_id: int
    usda_name: str
    usda_dataset: str
    per_100g: dict[str, float | None]
    usda_macros: UsdaMacros


class RecipePart(TypedDict):
    share: float
    fdc_id: int
    usda_name: str
    per_100g: dict[str, float | None]


class CustomFoodMatch(TypedDict):
    recipe: str
    parts: list[RecipePart]
    macro_distance: float | None
    # The food's logged weight is a placeholder, so macro_distance was taken at
    # the grams fitted to the recipe (matcher.fitted_distance).
    weight_unknown: bool


class EnrichmentResult(TypedDict):
    """Outcome of enriching a set of foods.

    "Deliberately skipped", "USDA has no such food" and "USDA could not be
    asked" are different facts and are kept in separate sets, so profiles
    never carries None for any of them.
    """

    profiles: dict[str, dict[str, float | None]]
    skipped: set[str]
    # The USDA search ran and found nothing: the food needs a custom recipe.
    not_in_usda: set[str]
    # USDA could not be asked, or a recipe ingredient could not be fetched:
    # retried next run.
    lookup_failed: set[str]
    # Gemini gave no translation this run: not searched in USDA under the
    # German name (that finds nothing, or a wrong food), retried next run.
    untranslated: set[str]
    # Resolved foods whose USDA match fits the logged macros poorly. They stay
    # in profiles and are counted; the report names them.
    low_confidence: dict[str, LowConfidenceMatch]
    # Foods covered by a custom recipe, built from its ingredients. They are
    # never in profiles: the analyzer counts them ingredient by ingredient, so
    # an ingredient missing a nutrient costs only its own share of coverage.
    custom: dict[str, CustomFoodMatch]
    # Per-100 g macros of each resolved food's match: the USDA food's, or the
    # recipe's combined ones. Placeholder weights are fitted against them
    # (matcher.estimate_weights). A USDA food without stored macros is absent.
    matched_macros: dict[str, UsdaMacros]


class LastDayCheck(TypedDict):
    date: str
    logged_kcal: float
    # The day's MacroFactor expenditure (TDEE); None when the export has none for it.
    expenditure_kcal: float | None
    # Logged under PARTIAL_DAY_SHARE of the expenditure: the day was still being logged.
    partial: bool


def get_nutrient_target(
    nutrient_key: str,
    ref_ranges: dict,
) -> tuple[float | None, float | None, str]:
    """Get the daily target and UL for a nutrient.

    For RDA/AI nutrients, returns the rda/ai value directly.
    For WHO per-kg amino acids, computes target from body weight.

    Returns:
        (target_value, ul_value, target_type)
        target_value is None if it cannot be computed (e.g. missing body weight).
    """
    nutrient = ref_ranges["nutrients"][nutrient_key]
    nutrient_type = nutrient["type"]
    ul = nutrient.get("ul")

    if nutrient_type == "rda":
        return nutrient["rda"], ul, "rda"
    elif nutrient_type == "ai":
        return nutrient["ai"], ul, "ai"
    elif nutrient_type == "who_per_kg":
        body_weight = ref_ranges["demographic"].get("body_weight_kg")
        if body_weight is None:
            return None, ul, "who_per_kg"
        # safe_mg_per_kg * body_weight_kg / 1000 to convert mg to g
        target_g = nutrient["safe_mg_per_kg"] * body_weight / 1000
        return target_g, ul, "who_per_kg"
    else:
        return None, ul, nutrient_type


def recipe_macros(ingredients: list[tuple[float, UsdaMacros]]) -> UsdaMacros:
    """Share-weighted macros of a recipe, from (share, macros) pairs.

    A macro that any ingredient lacks is None: a partial sum would look like a
    real, lower value.
    """
    def combined(key: str) -> float | None:
        values = [macros[key] for _, macros in ingredients]
        if any(value is None for value in values):
            return None
        return sum(share * value for (share, _), value in zip(ingredients, values))

    return UsdaMacros(
        protein_g=combined("protein_g"),
        fat_g=combined("fat_g"),
        carbs_g=combined("carbs_g"),
        fiber_g=combined("fiber_g"),
    )


def custom_food_match(
    recipe_name: str, ingredients: list[tuple[float, UsdaFood]], logged: LoggedMacros | None,
    totals: LoggedTotals | None = None,
) -> CustomFoodMatch:
    """A food's match built from its recipe's (share, USDA food) pairs, with the macro check.

    The check uses `totals` when the food's logged weight is a placeholder, else `logged`.
    """
    macros = recipe_macros([(share, food["usda_macros"]) for share, food in ingredients])
    if totals is not None:
        distance = fitted_distance(totals, macros)
    else:
        distance = macro_distance(logged, macros) if logged is not None else None
    return CustomFoodMatch(
        recipe=recipe_name,
        parts=[
            RecipePart(share=share, fdc_id=food["fdc_id"], usda_name=food["usda_name"], per_100g=food["per_100g"])
            for share, food in ingredients
        ],
        macro_distance=distance,
        weight_unknown=totals is not None,
    )
