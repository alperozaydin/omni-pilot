"""The Micronutrient Analysis from the Health Index: every nutrient over its own Averaging Period, or over exactly the
days that a question names. No S3.

It picks the days, puts together what the app's Food Enrichment would have found for the foods eaten on them, and runs
the app's own analysis once per period length. Nothing is looked up at USDA. Every connection has rows of sqlite3.Row.

The MCP server runs this and has no `yaml`, and the ingest function runs it and has no server, so it imports neither.
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import Literal, get_args

from omni_pilot.analysis_inputs import (
    CustomFoodMatch,
    EnrichmentResult,
    LowConfidenceMatch,
    UsdaFood,
    custom_food_match,
    get_nutrient_target,
    recipe_macros,
)
from omni_pilot.analyzer import AnalysisResult, NutrientResult, analyze
from omni_pilot.matcher import (
    GOOD_DISTANCE,
    GOOD_FIT_DISTANCE,
    LoggedFoods,
    estimate_weights,
    logged_macros_for_matching,
)
from omni_pilot_cloud import RANGES_KEY, SUPPLEMENTS_KEY
from omni_pilot_cloud.days import day, day_ranges

# Why a day doesn't count. The first one that fits is named.
Reason = Literal["no data", "no food logged", "partly logged", "only its total is known",
                 "its export lacks a column", "none of its foods could be counted"]
STATUS_WORDS = {"ok": "ok", "low": "below target", "deficient": "far below target", "high": "above limit"}

_EDIT_RANGES = f"Run make edit-config NAME={RANGES_KEY.removesuffix('.yaml')} in the omni-pilot repo."
# These may be empty in an export. The analysis needs a number, and an empty fiber stays empty: it means "unknown".
_NUMBERS = ("total_weight_g", "calories_kcal", "protein_g", "fat_g", "carbs_g")

# Of every day that an export covers: whether it is partly logged, and any other reason it doesn't count, NULL for none.
# They are apart because a partly logged day is shown when it is the only one asked for. Two rules need a word:
# - The day's figures and its foods can come from different exports, and a newer one may only have the whole day's
#   calories. So the export with the foods has to call the day finished too, by the same marks. They miss a day that
#   was exported in the evening, when 70% of its expenditure or more was already eaten: what came later is then missing
#   here without a word.
# - The analysis averages over the days that have a food with nutrients, whatever it weighs. So the last rule has to be
#   the same, or the days named here wouldn't be the ones the figures are for.
_WHY_NOT = """
SELECT date, partly_logged OR partial_day = date OR date > made_on AS partly, CASE
    WHEN macros_source IS NULL THEN 'no food logged'
    WHEN source_key IS NULL THEN 'only its total is known'
    WHEN NOT food_log_complete THEN 'its export lacks a column'
    WHEN NOT EXISTS (
        SELECT 1 FROM food_log_entries AS entries JOIN food_catalog USING (food_name)
        WHERE entries.date = daily_nutrition_logs.date AND state IN ('usda', 'recipe')
    ) THEN 'none of its foods could be counted'
END AS reason
FROM daily_nutrition_logs LEFT JOIN food_log_days USING (date) LEFT JOIN macrofactor_exports USING (source_key)
WHERE date BETWEEN ? AND ? ORDER BY date
"""


class NoFigures(Exception):
    """There is nothing to show. The text is for the user and may name dates."""

    def __init__(self, text: str, reason: str, first: date | None = None) -> None:
        super().__init__(text)
        self.reason = reason  # a fixed word for the log
        self.first = first  # the first day asked for or else looked at, None when no day was


@dataclass(frozen=True)
class Days:
    """The days of an Averaging Period or the ones a question names, oldest first."""

    wanted: int | None  # None for named days
    counted: tuple[date, ...]
    left_out: dict[Reason, tuple[date, ...]]  # from the first day looked at, only reasons that a day has
    searched: int  # calendar days looked at, for named days from the first one with data
    partly_logged: bool = False  # the only day asked for isn't finished, and counted all the same
    no_data_before: date | None = None  # the first day with data, when earlier days were asked for


@dataclass(frozen=True)
class DoubtfulFood:
    name: str
    kcal: float  # of its uncertain entries, over all counted days
    reasons: tuple[str, ...]  # "weak match", "estimated weight", "recipe fits poorly", in this order


@dataclass(frozen=True)
class Doubts:
    """How much of the food that was counted has an uncertain match or weight."""

    kcal_pct: float  # of the calories of all counted foods, not rounded, 0 when they have none
    foods: tuple[DoubtfulFood, ...]  # by calories, largest first


@dataclass(frozen=True)
class Period:
    days: Days
    result: AnalysisResult | None  # None without a counted day
    doubts: Doubts | None = None  # None without a counted day


@dataclass(frozen=True)
class Nutrient:
    key: str
    name: str
    unit: str
    target: float | None
    supplement: float | None  # None when supplements.yaml doesn't list it
    period: Period
    figures: NutrientResult | None  # None without a counted day
    needed: int  # the days of its Averaging Period

    @property
    def judged(self) -> bool:
        """Whether its status can be shown. Over named days it needs as many full ones as its Averaging Period has."""
        days = self.period.days
        return days.wanted is not None or (not days.partly_logged and len(days.counted) >= self.needed)


@dataclass(frozen=True)
class Micronutrients:
    nutrients: tuple[Nutrient, ...]  # as in the ranges
    periods: tuple[Period, ...]  # shortest first
    config_states: dict[str, str]  # of both config files


def choose_days(why_not: Mapping[date, Reason | None], first_data: date, last: date, wanted: int) -> Days:
    """Go back from `last` until enough days count: over at most twice as many days, and not before the first data.

    In `why_not`, None means that the day counts, and a day that isn't in it has no data.
    """
    return _sort_days(why_not, _back_from(last, first_data, wanted), wanted)


def nutrient_names(connection: sqlite3.Connection) -> dict[str, str]:
    """The name of every nutrient in the Reference Ranges, by its key. Raises NoFigures."""
    ranges = _ranges(_configs(connection), None)
    return {key: nutrient["name"] for key, nutrient in ranges["nutrients"].items()}


def analyze_periods(connection: sqlite3.Connection, last: date, *, first: date | None = None,
                    keys: Collection[str] | None = None) -> Micronutrients:
    """The nutrients of the Reference Ranges, or only those of `keys`. Raises NoFigures.

    Each is averaged over its own number of days up to `last`. With `first`, all are averaged over the days from
    `first` to `last` instead, which are then the only period.
    """
    configs = _configs(connection)
    ranges = _ranges(configs, first)
    _check_catalog(connection, first)
    first_data = _first_data(connection, first, last)

    needed = {key: nutrient["averaging_period_days"] for key, nutrient in ranges["nutrients"].items()
              if keys is None or key in keys}
    if first is None:
        lengths = sorted(set(needed.values()))
        *_, begin = _back_from(last, first_data, lengths[-1])
        why_not = _why_not(connection, begin, last)
        chosen = [choose_days(why_not, first_data, last, wanted) for wanted in lengths]
    else:
        begin = max(first, first_data)
        chosen = [_named_days(connection, first, begin, last)]
    if not chosen[-1].counted:  # the longest one has all days of the others
        raise _no_day_counts(connection, chosen[-1], first, begin, last)

    supplements = json.loads(configs[SUPPLEMENTS_KEY]["content_json"] or "{}")  # only a valid file has content
    entries = _entries(connection, begin.isoformat(), last.isoformat())
    # The analysis always gets the full ranges: it treats fiber differently when they don't have it.
    periods = {days.wanted: _period(connection, entries, days, ranges, supplements) for days in chosen}
    nutrients = []
    for key, length in needed.items():
        nutrient = ranges["nutrients"][key]
        period = periods[length if first is None else None]
        target, _, _ = get_nutrient_target(key, ranges)
        nutrients.append(Nutrient(key, nutrient["name"], nutrient["unit"], target, supplements.get(key), period,
                                  period.result["nutrients"][key] if period.result else None, length))
    return Micronutrients(tuple(nutrients), tuple(periods.values()),
                          {key: row["state"] for key, row in configs.items()})


def _named_days(connection: sqlite3.Connection, first: date, begin: date, last: date) -> Days:
    """All days from `first` to `last`. `begin` is the first of them that isn't before the first data."""
    why_not = _why_not(connection, begin, last)
    partly_logged = first == last and why_not.get(last) == "partly logged"
    if partly_logged:
        why_not = _why_not(connection, last, last, with_partly_logged=True)
    days = _sort_days(why_not, _back_from(last, begin, (last - begin).days + 1), None)
    return replace(days, partly_logged=partly_logged, no_data_before=None if first == begin else begin)


def _sort_days(why_not: Mapping[date, Reason | None], looked_at: Iterable[date], wanted: int | None) -> Days:
    """Which of these days count, and why the others don't. The latest comes first, and `wanted` days are enough."""
    counted: list[date] = []
    left_out: dict[Reason, list[date]] = {reason: [] for reason in get_args(Reason)}
    searched = 0
    for one in looked_at:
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


def _back_from(last: date, first_data: date, wanted: int) -> Iterator[date]:
    """The days that may be looked at, `last` first. No date is worked out from `wanted`, which may be any number."""
    for back in range(min(2 * wanted, (last - first_data).days + 1)):
        yield last - timedelta(days=back)


def _why_not(connection: sqlite3.Connection, first: date, last: date, *,
             with_partly_logged: bool = False) -> dict[date, Reason | None]:
    """For `choose_days`, in order. A partly logged day counts only `with_partly_logged`."""
    found: dict[date, Reason | None] = {}
    for row in connection.execute(_WHY_NOT, (first.isoformat(), last.isoformat())):
        partly = row["partly"] and not with_partly_logged and row["reason"] != "no food logged"
        found[date.fromisoformat(row["date"])] = "partly logged" if partly else row["reason"]
    return found


def _first_data(connection: sqlite3.Connection, first: date | None, last: date) -> date:
    [found] = connection.execute("SELECT MIN(date) FROM daily_nutrition_logs").fetchone()
    if found is None:
        raise NoFigures("There is no nutrition data in the Health Index yet.", "no_data", first)
    first_data = date.fromisoformat(found)
    if first_data > last:
        raise NoFigures(f"There is no nutrition data up to {day(last.isoformat())}."
                        f"{_nearest_days(connection, last, last)}", "no_data", first)
    return first_data


def _no_day_counts(connection: sqlite3.Connection, days: Days, first: date | None, begin: date,
                   last: date) -> NoFigures:
    """`first` is the day asked for, `begin` the first one looked at."""
    asked = first or begin
    if first == last:
        [reason] = days.left_out
        text = f"There are no figures for {day(last.isoformat())}: {reason}."
    else:
        text = (f"No day from {day(asked.isoformat())} to {day(last.isoformat())} has foods that can be counted, "
                "so there are no figures.")
        if days.no_data_before:
            text += f" No data before {day(days.no_data_before.isoformat())}."
        left_out = ", ".join(f"{day_ranges(list(those))} ({reason})" for reason, those in days.left_out.items())
        text += f" Left out: {left_out}."
        if first is not None and "partly logged" in days.left_out:
            text += " A partly logged day is shown when it is the only day asked for."
    return NoFigures(text + _nearest_days(connection, begin, last), "no_days", asked)


def _nearest_days(connection: sqlite3.Connection, first: date, last: date) -> str:
    """A sentence with the last day before these and the first one after them that count, empty without any."""
    counting = [one for one, reason in _why_not(connection, date.min, date.max).items() if reason is None]
    nearest = [one for one in counting if one < first][-1:] + [one for one in counting if one > last][:1]
    if not nearest:
        return ""
    names = " and ".join(day(one.isoformat()) for one in nearest)
    return f" Nearest day{'' if len(nearest) == 1 else 's'} that can be counted: {names}."


def _configs(connection: sqlite3.Connection) -> dict[str, sqlite3.Row]:
    return {row["source_key"]: row for row in connection.execute("SELECT * FROM config_files")}


def _ranges(configs: Mapping[str, sqlite3.Row], first: date | None) -> dict:
    """`first` is the first day asked for, for the error."""
    row = configs[RANGES_KEY]
    if row["state"] == "missing":
        raise NoFigures(f"{RANGES_KEY} is missing in S3, so there are no targets. {_EDIT_RANGES}", "no_targets", first)
    if row["state"] == "invalid":
        raise NoFigures(f"{RANGES_KEY} can't be used ({row['reason']}), so there are no targets. {_EDIT_RANGES}",
                        "no_targets", first)
    return json.loads(row["content_json"])


def _check_catalog(connection: sqlite3.Connection, first: date | None) -> None:
    """A broken food file keeps the last valid catalog in use, but after a rebuild there is none.

    The rows of the files are in the order of FOOD_FILES, so the reason is the first one, as in the log. `first` is the
    first day asked for, for the error.
    """
    broken = connection.execute("SELECT reason FROM food_files WHERE state = 'invalid' ORDER BY rowid").fetchone()
    if broken is not None and connection.execute("SELECT 1 FROM food_catalog").fetchone() is None:
        raise NoFigures(f"The foods can't be looked at until a file is fixed: {broken['reason']}.", "no_catalog",
                        first)


def _entries(connection: sqlite3.Connection, first: str, last: str) -> list[dict]:
    """The Food Log as the app's parser gives it, by day and then in the order of the file."""
    rows = connection.execute("SELECT * FROM food_log_entries WHERE date BETWEEN ? AND ? ORDER BY date, position",
                              (first, last))
    return [{**dict(row), **{field: row[field] or 0.0 for field in _NUMBERS}} for row in rows]


def _period(connection: sqlite3.Connection, all_entries: list[dict], days: Days, ranges: dict,
            supplements: dict) -> Period:
    """What the app's `analyze` gives for exactly these days, and how much of it is uncertain."""
    if not days.counted:
        return Period(days, None)
    counted = {one.isoformat() for one in days.counted}
    entries = [entry for entry in all_entries if entry["date"] in counted]
    enrichment = _enrichment(connection, entries)
    entries = estimate_weights(entries, enrichment["matched_macros"])
    return Period(days, analyze(entries, enrichment, ranges, supplements), _doubts(entries, enrichment))


def _doubts(entries: list[dict], enrichment: EnrichmentResult) -> Doubts:
    """From the entries that `estimate_weights` returned: only one with a placeholder weight has a `weight_estimate`."""
    poor_recipes = {name for name, match in enrichment["custom"].items() if _fits_poorly(match)}
    total = 0.0
    uncertain: dict[str, float] = {}
    estimated: set[str] = set()
    for entry in entries:
        name, kcal = entry["food_name"], entry["calories_kcal"]
        if name not in enrichment["profiles"] and name not in enrichment["custom"]:
            continue
        total += kcal
        if "weight_estimate" in entry:
            estimated.add(name)
        if "weight_estimate" in entry or name in enrichment["low_confidence"] or name in poor_recipes:
            uncertain[name] = uncertain.get(name, 0.0) + kcal

    doubted = (("weak match", enrichment["low_confidence"]), ("estimated weight", estimated),
               ("recipe fits poorly", poor_recipes))
    foods = [DoubtfulFood(name, kcal, tuple(reason for reason, names in doubted if name in names))
             for name, kcal in sorted(uncertain.items(), key=lambda food: (-food[1], food[0]))]
    return Doubts(100 * sum(uncertain.values()) / total if total else 0.0, tuple(foods))


def _fits_poorly(match: CustomFoodMatch) -> bool:
    """By the app's own thresholds, as its report marks a recipe."""
    distance = match["macro_distance"]  # None when there is nothing to compare the recipe with
    return distance is not None and distance > (GOOD_FIT_DISTANCE if match["weight_unknown"] else GOOD_DISTANCE)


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
