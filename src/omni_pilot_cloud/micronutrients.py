"""The Micronutrient Analysis from the Health Index: every nutrient over its own Averaging Period. No S3.

It picks the days, puts together what the app's Food Enrichment would have found for the foods eaten on them, and runs
the app's own analysis once per period length. Nothing is looked up at USDA. Every connection has rows of sqlite3.Row.

The MCP server runs this and has no `yaml`, and the ingest function will too, so it imports nothing of either.
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal, get_args

from omni_pilot.analysis_inputs import (
    EnrichmentResult,
    LowConfidenceMatch,
    UsdaFood,
    custom_food_match,
    get_nutrient_target,
    recipe_macros,
)
from omni_pilot.analyzer import AnalysisResult, NutrientResult, analyze
from omni_pilot.matcher import LoggedFoods, estimate_weights, logged_macros_for_matching
from omni_pilot_cloud import RANGES_KEY, SUPPLEMENTS_KEY
from omni_pilot_cloud.days import day, day_ranges

# Why a day doesn't count. The first one that fits is named.
Reason = Literal["no data", "no food logged", "partly logged", "only its total is known",
                 "its export lacks a column", "none of its foods could be counted"]
STATUS_WORDS = {"ok": "ok", "low": "below target", "deficient": "far below target", "high": "above limit"}

_EDIT_RANGES = f"Run make edit-config NAME={RANGES_KEY.removesuffix('.yaml')} in the omni-pilot repo."
# These may be empty in an export. The analysis needs a number, and an empty fiber stays empty: it means "unknown".
_NUMBERS = ("total_weight_g", "calories_kcal", "protein_g", "fat_g", "carbs_g")

# Of every day that an export covers, NULL for one that counts. Two rules need a word:
# - The day's figures and its foods can come from different exports, and a newer one may only have the whole day's
#   calories. So the export with the foods has to call the day finished too, by the same marks. They miss a day that
#   was exported in the evening, when 70% of its expenditure or more was already eaten: what came later is then missing
#   here without a word.
# - The analysis averages over the days that have a food with nutrients, whatever it weighs. So the last rule has to be
#   the same, or the days named here wouldn't be the ones the figures are for.
_WHY_NOT = """
SELECT date, CASE
    WHEN macros_source IS NULL THEN 'no food logged'
    WHEN partly_logged OR partial_day = date OR date > made_on THEN 'partly logged'
    WHEN source_key IS NULL THEN 'only its total is known'
    WHEN NOT food_log_complete THEN 'its export lacks a column'
    WHEN NOT EXISTS (
        SELECT 1 FROM food_log_entries AS entries JOIN food_catalog USING (food_name)
        WHERE entries.date = daily_nutrition_logs.date AND state IN ('usda', 'recipe')
    ) THEN 'none of its foods could be counted'
END AS reason
FROM daily_nutrition_logs LEFT JOIN food_log_days USING (date) LEFT JOIN macrofactor_exports USING (source_key)
WHERE date BETWEEN ? AND ?
"""


class NoFigures(Exception):
    """There is nothing to show. The text is for the user and may name dates."""

    def __init__(self, text: str, reason: str, first: date | None = None) -> None:
        super().__init__(text)
        self.reason = reason  # a fixed word for the log
        self.first = first  # the first day looked at, None when no day was


@dataclass(frozen=True)
class Days:
    """The days of an Averaging Period, oldest first."""

    wanted: int
    counted: tuple[date, ...]
    left_out: dict[Reason, tuple[date, ...]]  # from the first day looked at, only reasons that a day has
    searched: int  # calendar days looked at, up to today


@dataclass(frozen=True)
class Period:
    days: Days
    result: AnalysisResult | None  # None without a counted day


@dataclass(frozen=True)
class Nutrient:
    key: str
    name: str
    unit: str
    target: float | None
    supplement: float | None  # None when supplements.yaml doesn't list it
    period: Period
    figures: NutrientResult | None  # None without a counted day


@dataclass(frozen=True)
class Micronutrients:
    nutrients: tuple[Nutrient, ...]  # as in the ranges
    periods: tuple[Period, ...]  # shortest first
    config_states: dict[str, str]  # of both config files


def choose_days(why_not: Mapping[date, Reason | None], first_data: date, last: date, wanted: int) -> Days:
    """Go back from `last` until enough days count: over at most twice as many days, and not before the first data.

    In `why_not`, None means that the day counts, and a day that isn't in it has no data.
    """
    counted: list[date] = []
    left_out: dict[Reason, list[date]] = {reason: [] for reason in get_args(Reason)}
    searched = 0
    for one in _back_from(last, first_data, wanted):
        searched += 1
        reason = why_not.get(one, "no data")
        if reason is not None:
            left_out[reason].append(one)
            continue
        counted.append(one)
        if len(counted) == wanted:
            break
    return Days(wanted, tuple(reversed(counted)),
                {reason: tuple(reversed(days)) for reason, days in left_out.items() if days}, searched)


def analyze_periods(connection: sqlite3.Connection, today: date) -> Micronutrients:
    """Every nutrient of the Reference Ranges, averaged over its own number of days up to today. Raises NoFigures."""
    configs = {row["source_key"]: row for row in connection.execute("SELECT * FROM config_files")}
    ranges = _ranges(configs[RANGES_KEY])
    _check_catalog(connection)
    [first] = connection.execute("SELECT MIN(date) FROM daily_nutrition_logs WHERE date <= ?",
                                 (today.isoformat(),)).fetchone()
    if first is None:
        raise NoFigures("There is no nutrition data in the Health Index yet.", "no_data")
    first_data = date.fromisoformat(first)

    lengths = sorted({nutrient["averaging_period_days"] for nutrient in ranges["nutrients"].values()})
    *_, begin = _back_from(today, first_data, lengths[-1])
    stretch = (begin.isoformat(), today.isoformat())
    why_not = {date.fromisoformat(row["date"]): row["reason"] for row in connection.execute(_WHY_NOT, stretch)}
    chosen = [choose_days(why_not, first_data, today, wanted) for wanted in lengths]
    if not chosen[-1].counted:  # the longest one has all days of the others
        left_out = ", ".join(f"{day_ranges(list(days))} ({reason})" for reason, days in chosen[-1].left_out.items())
        raise NoFigures(f"No day from {day(stretch[0])} to {day(stretch[1])} has foods that can be counted, "
                        f"so there are no figures. Left out: {left_out}.", "no_days", begin)

    supplements = json.loads(configs[SUPPLEMENTS_KEY]["content_json"] or "{}")  # only a valid file has content
    entries = _entries(connection, *stretch)
    periods = {days.wanted: Period(days, _result(connection, entries, days, ranges, supplements)) for days in chosen}
    nutrients = []
    for key, nutrient in ranges["nutrients"].items():
        period = periods[nutrient["averaging_period_days"]]
        target, _, _ = get_nutrient_target(key, ranges)
        nutrients.append(Nutrient(key, nutrient["name"], nutrient["unit"], target, supplements.get(key), period,
                                  period.result["nutrients"][key] if period.result else None))
    return Micronutrients(tuple(nutrients), tuple(periods.values()),
                          {key: row["state"] for key, row in configs.items()})


def _back_from(last: date, first_data: date, wanted: int) -> Iterator[date]:
    """The days that may be looked at, `last` first. No date is worked out from `wanted`, which may be any number."""
    for back in range(min(2 * wanted, (last - first_data).days + 1)):
        yield last - timedelta(days=back)


def _ranges(row: sqlite3.Row) -> dict:
    if row["state"] == "missing":
        raise NoFigures(f"{RANGES_KEY} is missing in S3, so there are no targets. {_EDIT_RANGES}", "no_targets")
    if row["state"] == "invalid":
        raise NoFigures(f"{RANGES_KEY} can't be used ({row['reason']}), so there are no targets. {_EDIT_RANGES}",
                        "no_targets")
    return json.loads(row["content_json"])


def _check_catalog(connection: sqlite3.Connection) -> None:
    """A broken food file keeps the last valid catalog in use, but after a rebuild there is none.

    The rows of the files are in the order of FOOD_FILES, so the reason is the first one, as in the log.
    """
    broken = connection.execute("SELECT reason FROM food_files WHERE state = 'invalid' ORDER BY rowid").fetchone()
    if broken is not None and connection.execute("SELECT 1 FROM food_catalog").fetchone() is None:
        raise NoFigures(f"The foods can't be looked at until a file is fixed: {broken['reason']}.", "no_catalog")


def _entries(connection: sqlite3.Connection, first: str, last: str) -> list[dict]:
    """The Food Log as the app's parser gives it, by day and then in the order of the file."""
    rows = connection.execute("SELECT * FROM food_log_entries WHERE date BETWEEN ? AND ? ORDER BY date, position",
                              (first, last))
    return [{**dict(row), **{field: row[field] or 0.0 for field in _NUMBERS}} for row in rows]


def _result(connection: sqlite3.Connection, all_entries: list[dict], days: Days, ranges: dict,
            supplements: dict) -> AnalysisResult | None:
    """What the app's `analyze` gives for exactly these days."""
    if not days.counted:
        return None
    counted = {one.isoformat() for one in days.counted}
    entries = [entry for entry in all_entries if entry["date"] in counted]
    enrichment = _enrichment(connection, entries)
    return analyze(estimate_weights(entries, enrichment["matched_macros"]), enrichment, ranges, supplements)


def _enrichment(connection: sqlite3.Connection, entries: list[dict]) -> EnrichmentResult:
    """What `enricher.enrich_all_foods` would give for these entries, from the Food Catalog."""
    logged = logged_macros_for_matching(entries)
    result = EnrichmentResult(profiles={}, skipped=set(), not_in_usda=set(), lookup_failed=set(), untranslated=set(),
                              low_confidence={}, custom={}, matched_macros={})
    for name in sorted({entry["food_name"] for entry in entries}):
        food = connection.execute("SELECT * FROM food_catalog WHERE food_name = ?", (name,)).fetchone()
        state = "lookup_failed" if food is None else food["state"]
        if state == "usda":
            _add_match(result, food)
        elif state == "recipe":
            _add_recipe(result, food, _ingredients(connection, food["recipe_name"]), logged)
        else:
            result[state].add(name)  # the other states are called like the sets
    return result


def _add_match(result: EnrichmentResult, food: sqlite3.Row) -> None:
    name = food["food_name"]
    result["profiles"][name] = json.loads(food["per_100g_json"])
    if food["macros_json"] is not None:  # an older match may have none
        result["matched_macros"][name] = json.loads(food["macros_json"])
    if food["confidence"] == "weak":
        result["low_confidence"][name] = LowConfidenceMatch(
            usda_name=food["usda_name"] or "", macro_distance=food["macro_distance"])


def _add_recipe(result: EnrichmentResult, food: sqlite3.Row, ingredients: list[tuple[float, UsdaFood]],
                logged: LoggedFoods) -> None:
    name = food["food_name"]
    result["custom"][name] = custom_food_match(
        food["recipe_name"], ingredients, logged["per_100g"].get(name), logged["weight_unknown"].get(name))
    result["matched_macros"][name] = recipe_macros([(share, one["usda_macros"]) for share, one in ingredients])


def _ingredients(connection: sqlite3.Connection, recipe_name: str) -> list[tuple[float, UsdaFood]]:
    """With their shares. All of them have nutrients and macros, or the foods of the recipe had another state."""
    rows = connection.execute("SELECT * FROM recipe_ingredients WHERE recipe_name = ? ORDER BY position",
                              (recipe_name,))
    return [(row["share"], UsdaFood(
        fdc_id=row["fdc_id"], usda_name=row["usda_name"] or "",
        usda_dataset="",  # the index doesn't have it, and the analysis doesn't use it
        per_100g=json.loads(row["per_100g_json"]), usda_macros=json.loads(row["macros_json"]),
    )) for row in rows]
