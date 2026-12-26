"""From a nutrient of the analysis to the figures and words that are shown. No I/O.

The MCP tool and `make analyze-cloud` both use this, so that their answers never differ.
"""
from __future__ import annotations

from collections.abc import Callable
from math import floor

from omni_pilot.analyzer import CoverageResult, NutrientResult, determine_status
from omni_pilot_cloud.micronutrients import STATUS_WORDS, Nutrient

NO_DATA = "no data"
TOO_FEW_DAYS = "too few days"
MOST_SOURCES = 3  # of a nutrient, or of a figure above its limit
_UNCOUNTED = (("lookup_failed", "lookup failed"), ("untranslated", "not translated"), ("not_in_usda", "not in USDA"))


def eaten(figures: NutrientResult) -> float:
    """The daily average as it was judged against the target, and against a limit that covers all of it."""
    limit = figures["ul"] if figures["ul_applies_to"] is None else None
    return _as_judged(figures["daily_avg"],
                      lambda value: determine_status(value, figures["target"], limit) == figures["status"])


def share(one: Nutrient) -> int | None:
    """In percent of the target, from the amount as shown and rounded down: 99.6% isn't "100%, below target"."""
    if one.figures is None or not one.target:
        return None
    return floor(100 * eaten(one.figures) / one.target + 1e-9)


def is_lower_bound(one: Nutrient) -> bool:
    """Whether the true amount can be higher and the answer has to say so.

    With a status, the analysis decides it: only below target, because a target that is reached stays reached. Without
    one, the amount is the whole answer, so every gap in the data counts.
    """
    if one.figures is None:
        return False
    return one.figures["is_floor"] or (not one.judged and one.figures["coverage_pct"] != 100)


def status(one: Nutrient) -> str:
    if one.figures is None:
        return NO_DATA
    return STATUS_WORDS[one.figures["status"]] if one.judged else TOO_FEW_DAYS


def figure_above_limit(figures: NutrientResult) -> float:
    """The intake that the limit covers, for a nutrient above it."""
    return _as_judged(figures["ul_figure"], lambda value: value > figures["ul"])


def not_counted(coverage: CoverageResult) -> tuple[list[tuple[str, str]], float]:
    """The foods that weren't counted, each with the reason, and their share of the food by weight in percent."""
    foods = [(food, reason) for kind, reason in _UNCOUNTED for food in coverage[f"{kind}_foods"]]
    return foods, sum(coverage[f"{kind}_weight_pct"] for kind, _ in _UNCOUNTED)


def _as_judged(value: float, agrees: Callable[[float], bool]) -> float:
    """The figure with one decimal that the analysis judged. It gives the figure with two, and rounding that again can
    end on the other side of a target or a limit: 109.9499 was judged as 109.9, but 109.95 would read 110.

    `agrees` says whether a figure fits the status. None does when the status is about another figure.
    """
    nearest = round(value, 1)
    return next(filter(agrees, (nearest, round(value - 0.004, 1), round(value + 0.004, 1))), nearest)
