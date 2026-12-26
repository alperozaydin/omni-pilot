"""The whole Micronutrient Analysis as data, for `make analyze-cloud`: every nutrient, and everything behind the
figures. No S3.

The Mac draws a table from it (`analysis_table.py`). Days are ISO texts and all values are JSON. After a change of the
form, the ingest function has to be deployed, or the two don't fit.
"""
from __future__ import annotations

import sqlite3
from datetime import date
from typing import TypedDict

from omni_pilot.analysis_inputs import NUTRIENT_CATEGORIES
from omni_pilot.analyzer import LOGGED_NUTRIENT, CoverageResult, CustomRecipeUse, NutrientResult
from omni_pilot_cloud import SUPPLEMENTS_KEY
from omni_pilot_cloud.micronutrients import Doubts, Nutrient, Period, analyze_periods
from omni_pilot_cloud.shown_figures import (
    MOST_SOURCES,
    eaten,
    figure_above_limit,
    is_lower_bound,
    not_counted,
    share,
    status,
)


class Source(TypedDict):
    name: str
    percent: float  # of the figure above the limit, not rounded


class Above(TypedDict):
    figure: float
    sources: list[Source]  # at most MOST_SOURCES


class NutrientRow(TypedDict):
    category: str
    name: str
    unit: str
    amount: float | None  # None without a counted day, like the share, the limit and the USDA data
    at_least: bool
    target: float | None
    share: int | None  # in percent
    status: str  # as shown
    counted: int  # days of its period
    wanted: int | None  # None for named days
    limit: float | None
    limit_covers: str | None  # "supplements", "retinol", None for all of the intake
    supplement: float | None  # None when supplements.yaml doesn't list it
    usda_data: float | None  # percent of the food by weight
    above: Above | None  # only with the status "above limit"
    needed: int  # days of its Averaging Period


class Estimate(TypedDict):
    logged_g: float
    estimated_g: float | None  # None when there is nothing to fit against


class Uncertain(TypedDict):
    name: str
    reasons: list[str]  # as in DoubtfulFood
    usda_name: str | None  # of a weak match
    match_off: float | None  # how far its macros are off, 0.31 for 31%
    estimates: list[Estimate]
    recipe_off: float | None  # the same for a recipe that fits poorly


class LeftOut(TypedDict):
    reason: str
    days: list[str]


class PeriodData(TypedDict):
    wanted: int | None  # None for named days
    counted: list[str]
    searched: int
    left_out: list[LeftOut]
    no_data_before: str | None
    partly_logged: bool
    not_counted: list[tuple[str, str]]  # food and reason
    not_counted_pct: float  # of the food by weight
    uncertain_pct: float  # of the calories, not rounded
    uncertain: list[Uncertain]


class RecipeFood(TypedDict):
    name: str
    off: float | None  # None when there is nothing to compare the recipe with
    fits_poorly: bool


class Recipe(TypedDict):
    name: str
    ingredients: list[tuple[str, float]]  # USDA name, share in percent
    foods: list[RecipeFood]


class FullAnalysis(TypedDict):
    first: str | None  # None without named days
    last: str
    supplements: str  # the state of supplements.yaml
    nutrients: list[NutrientRow]  # by category, in the app's order
    periods: list[PeriodData]  # shortest first
    recipes: list[Recipe]  # of the longest period, which has the days of the others, like the next one
    skipped: list[str]
    logged_fiber_pct: float | None  # of the period that fiber is judged over


def full_analysis(connection: sqlite3.Connection, first: date | None, last: date) -> FullAnalysis:
    """All nutrients over their Averaging Periods up to `last`, or over the days from `first` to `last`.

    The connection has rows of sqlite3.Row. Raises NoFigures.
    """
    found = analyze_periods(connection, last, first=first)
    nutrients = {one.key: one for one in found.nutrients}
    fiber = nutrients[LOGGED_NUTRIENT].period.result
    longest = found.periods[-1]  # it has a day, or there would be no figures
    coverage = longest.result["coverage"]
    return FullAnalysis(
        first=first and first.isoformat(),
        last=last.isoformat(),
        supplements=found.config_states[SUPPLEMENTS_KEY],
        nutrients=[_row(category, nutrients[key]) for category, keys in NUTRIENT_CATEGORIES.items() for key in keys],
        periods=[_period(one) for one in found.periods],
        recipes=[_recipe(one, _poor_recipes(longest.doubts)) for one in coverage["custom_recipes"]],
        skipped=coverage["skipped_foods"],
        logged_fiber_pct=fiber["coverage"]["logged_fiber_pct"] if fiber else None,
    )


def _row(category: str, one: Nutrient) -> NutrientRow:
    figures, days = one.figures, one.period.days
    return NutrientRow(
        category=category,
        name=one.name,
        unit=one.unit,
        amount=eaten(figures) if figures else None,
        at_least=is_lower_bound(one),
        target=one.target,
        share=share(one),
        status=status(one),
        counted=len(days.counted),
        wanted=days.wanted,
        limit=figures["ul"] if figures else None,
        limit_covers=figures["ul_applies_to"] if figures else None,
        supplement=one.supplement,
        usda_data=figures["coverage_pct"] if figures else None,
        above=_above(figures) if figures and one.judged and figures["status"] == "high" else None,
        needed=one.needed,
    )


def _above(figures: NutrientResult) -> Above:
    return Above(
        figure=figure_above_limit(figures),
        sources=[Source(name=source["name"], percent=100 * source["amount"] / figures["ul_figure"])
                 for source in figures["high_sources"][:MOST_SOURCES]],
    )


def _period(period: Period) -> PeriodData:
    days = period.days
    data = PeriodData(
        wanted=days.wanted,
        counted=[one.isoformat() for one in days.counted],
        searched=days.searched,
        left_out=[LeftOut(reason=reason, days=[one.isoformat() for one in those])
                  for reason, those in days.left_out.items()],
        no_data_before=days.no_data_before and days.no_data_before.isoformat(),
        partly_logged=days.partly_logged,
        not_counted=[],
        not_counted_pct=0,
        uncertain_pct=0,
        uncertain=[],
    )
    if period.result is not None:
        coverage = period.result["coverage"]
        data["not_counted"], data["not_counted_pct"] = not_counted(coverage)
        data["uncertain_pct"] = period.doubts.kcal_pct
        data["uncertain"] = _uncertain(period.doubts, coverage)
    return data


def _uncertain(doubts: Doubts, coverage: CoverageResult) -> list[Uncertain]:
    """With what the analysis knows about each. It leaves foods without a weight out of its lists."""
    weak = {food["name"]: food for food in coverage["low_confidence_foods"]}
    estimated = {food["name"]: food["estimates"] for food in coverage["estimated_weights"]}
    poor_recipes = _poor_recipes(doubts)
    poor = {food["name"]: food["macro_distance"] for recipe in coverage["custom_recipes"] for food in recipe["foods"]
            if food["name"] in poor_recipes}
    return [Uncertain(
        name=food.name,
        reasons=list(food.reasons),
        usda_name=weak[food.name]["usda_name"] if food.name in weak else None,
        match_off=weak[food.name]["macro_distance"] if food.name in weak else None,
        estimates=[Estimate(logged_g=one["logged_g"], estimated_g=one["estimated_g"])
                   for one in estimated.get(food.name, [])],
        recipe_off=poor.get(food.name),
    ) for food in doubts.foods]


def _poor_recipes(doubts: Doubts) -> set[str]:
    """The foods whose recipe fits poorly."""
    return {food.name for food in doubts.foods if "recipe fits poorly" in food.reasons}


def _recipe(recipe: CustomRecipeUse, poor_recipes: set[str]) -> Recipe:
    return Recipe(
        name=recipe["recipe"],
        ingredients=[(one["usda_name"], one["share_pct"]) for one in recipe["ingredients"]],
        foods=[RecipeFood(name=food["name"], off=food["macro_distance"], fits_poorly=food["name"] in poor_recipes)
               for food in recipe["foods"]],
    )
