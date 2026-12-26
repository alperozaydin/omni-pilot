"""The tool get_micronutrients: nutrients against the user's targets and limits, and what the figures lack.

The figures and the statuses are the analysis's own (`micronutrients.py`). Here they only become text.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import date, timedelta
from math import floor

from omni_pilot.analyzer import NutrientResult, determine_status
from omni_pilot_cloud import SUPPLEMENTS_KEY
from omni_pilot_cloud.days import day, day_ranges
from omni_pilot_cloud.micronutrients import (
    STATUS_WORDS,
    Micronutrients,
    NoFigures,
    Nutrient,
    Period,
    analyze_periods,
    nutrient_names,
)
from omni_pilot_cloud.server.answer import Notes, ReadableError, Section, Table, write
from omni_pilot_cloud.server.data_age import DataAge, data_age
from omni_pilot_cloud.server.formats import letters, load, one_line, whole

_NO_DATA = "no data"
_ORDER = (*(STATUS_WORDS[status] for status in ("high", "deficient", "low", "ok")), _NO_DATA)
_COLUMNS = ("Nutrient", "Per day", "Target", "Share", "Status", "Period", "Supplement")
_MOST_SOURCES = 3  # of a nutrient, or of a figure above its limit
_MOST_NAMED = 30  # foods per period that weren't counted
_UNCOUNTED = (("lookup_failed", "lookup failed"), ("untranslated", "not translated"), ("not_in_usda", "not in USDA"))
_FEWEST_UNCERTAIN = 10  # percent of a period's calories, below that its doubts aren't mentioned
_MOST_UNCERTAIN = 3  # foods per period
_AT_LEAST = ('"At least" means that some of the foods eaten weren\'t counted or that USDA has no value for them, so '
             'the true amount can only be higher. "USDA data" is the share of the food, by weight, that has a value.')
_NOTES = Notes(
    sections=lambda names: f"The notes on the averages of {', '.join(names)} don't fit in this answer.",
    rows=lambda count: f"{count} more nutrients don't fit in this answer.",  # never needed: all texts in it are short
)


def get_micronutrients(connection: sqlite3.Connection, today: date, nutrients: list[str] | None = None) -> str:
    """`today` is the Berlin day of the call. An empty list of nutrients counts as not given."""
    try:
        keys = _keys(nutrient_names(connection), nutrients) if nutrients else None
        found = analyze_periods(connection, today, keys=keys)
    except NoFigures as error:
        raise ReadableError(str(error), age=_age(connection, error.first, today), reason=error.reason) from None
    searched = found.periods[-1].days.searched  # the longest period
    age = _age(connection, today - timedelta(days=searched - 1), today)
    return write([_overview(found, today, with_foods=keys is not None), *map(_period, found.periods)], age, _NOTES)


def _age(connection: sqlite3.Connection, first: date | None, today: date) -> DataAge:
    return data_age(connection, ("nutrition", "micronutrients"), first and first.isoformat(), today.isoformat())


def _keys(names: dict[str, str], asked: list[str]) -> set[str]:
    """The nutrients that these names mean. `names` has the name of every nutrient by its key."""
    keys: set[str] = set()
    for text in asked:
        wanted = letters(text)
        matches = {key for key, name in names.items() if letters(name) == wanted}
        matches = matches or {key for key, name in names.items() if wanted in map(letters, _parts(name))}
        if not wanted or not matches:
            raise ReadableError(f'There is no nutrient "{one_line(text, 50)}". '
                                f"There are: {', '.join(map(one_line, names.values()))}.", reason="unknown_nutrient")
        keys |= matches
    return keys


def _parts(name: str) -> tuple[str, ...]:
    """What stands before the brackets at the end of a name, and in them: each can be used alone."""
    before, bracket, inside = name.strip().removesuffix(")").rpartition("(")
    return (before, inside) if bracket else ()


def _overview(found: Micronutrients, today: date, *, with_foods: bool) -> Section:
    nutrients = sorted(found.nutrients, key=_place)  # keeps the order of the ranges for equal ones
    supplements = found.config_states[SUPPLEMENTS_KEY]
    count, each = ("1 nutrient", "It") if len(nutrients) == 1 else (f"{len(nutrients)} nutrients", "Each")
    title = (f"{count} from food{' and supplements' if supplements == 'ok' else ''}, per day, "
             f"up to {day(today.isoformat())}.\n{each} is averaged over its own number of fully logged days.")
    without = "" if any(one.supplement is not None for one in nutrients) else None  # None in all: no column
    table = Table(_COLUMNS, [_row(one, without) for one in nutrients], title, frozenset({"Supplement"}))

    notes = [_limit(one.name, one.figures, with_foods) for one in nutrients
             if one.figures and one.figures["status"] == "high"]
    if with_foods:
        notes += [_foods(one, one.figures) for one in nutrients if one.figures]
    if any(one.figures and one.figures["is_floor"] for one in nutrients):
        notes.append(_AT_LEAST)
    if supplements != "ok":
        what = "is missing in S3" if supplements == "missing" else "can't be used"
        notes.append(f"{SUPPLEMENTS_KEY} {what}, so supplements aren't counted.")
    return Section("nutrients", [table, "\n".join(notes)] if notes else [table])


def _place(one: Nutrient) -> tuple[int, bool, int]:
    share = _share(one)
    return _ORDER.index(_status(one)), share is None, share or 0


def _row(one: Nutrient, without_supplement: str | None) -> tuple[str | None, ...]:
    share = _share(one)
    supplement = without_supplement if one.supplement is None else f"{_amount(one.supplement)} {one.unit}"
    counted, wanted = len(one.period.days.counted), one.period.days.wanted
    return (one_line(one.name), _per_day(one), f"{load(one.target)} {one.unit}", None if share is None else f"{share}%",
            _status(one), _days(wanted) if counted == wanted else f"{counted} of {_days(wanted)}", supplement)


def _per_day(one: Nutrient) -> str | None:
    """The amount. When it may be too low, also how much of the food USDA has a value for."""
    if one.figures is None:
        return None
    amount = f"{_amount(_eaten(one.figures))} {one.unit}"
    if not one.figures["is_floor"]:
        return amount
    measured = one.figures["coverage_pct"]  # None when no food has a weight
    return f"at least {amount}" + ("" if measured is None else f" (USDA data: {_amount(measured)}%)")


def _status(one: Nutrient) -> str:
    return _NO_DATA if one.figures is None else STATUS_WORDS[one.figures["status"]]


def _share(one: Nutrient) -> int | None:
    """In percent of the target, from the amount as shown and rounded down: 99.6% isn't "100%, below target"."""
    if one.figures is None or not one.target:
        return None
    return floor(100 * _eaten(one.figures) / one.target + 1e-9)


def _eaten(figures: NutrientResult) -> float:
    """The daily average as it was judged against the target, and against a limit that covers all of it."""
    limit = figures["ul"] if figures["ul_applies_to"] is None else None
    return _as_judged(figures["daily_avg"],
                      lambda value: determine_status(value, figures["target"], limit) == figures["status"])


def _as_judged(value: float, agrees: Callable[[float], bool]) -> float:
    """The figure with one decimal that the analysis judged. It gives the figure with two, and rounding that again can
    end on the other side of a target or a limit: 109.9499 was judged as 109.9, but 109.95 would read 110.

    `agrees` says whether a figure fits the status. None does when the status is about another figure.
    """
    nearest = round(value, 1)
    return next(filter(agrees, (nearest, round(value - 0.004, 1), round(value + 0.004, 1))), nearest)


def _amount(value: float) -> str:
    """With one decimal, and none when it is zero."""
    return f"{round(value, 1):.1f}".removesuffix(".0")


def _foods(one: Nutrient, figures: NutrientResult) -> str:
    """The line for the foods with the most of a nutrient. The supplement counts in the shares, and has a column."""
    foods = figures["food_amounts"]
    if not foods:
        return f"{one_line(one.name)}: none from food."
    total = sum(food["amount"] for food in foods) + (one.supplement or 0)
    shares = ", ".join(f"{one_line(food['name'])} {whole(100 * food['amount'] / total)}%"
                       for food in foods[:_MOST_SOURCES])
    return f"{one_line(one.name)}: most from {shares}."


def _limit(name: str, figures: NutrientResult, with_foods: bool) -> str:
    """The line for a nutrient above its limit. `with_foods` says that the nutrient has a line for its foods too."""
    limit, unit = figures["ul"], figures["unit"]
    amount = f"{one_line(name)}: {_amount(_as_judged(figures['ul_figure'], lambda value: value > limit))} {unit}"
    above = f"is above the limit of {load(limit)} {unit}"
    if figures["ul_applies_to"] == "supplements":
        return f"{amount} a day from supplements {above}, which covers only supplements."
    if figures["ul_applies_to"] is None and with_foods:  # they would be the same foods
        return f"{amount} a day {above}."
    sources = ", ".join(f"{one_line(source['name'])} {whole(100 * source['amount'] / figures['ul_figure'])}%"
                        for source in figures["high_sources"][:_MOST_SOURCES])
    most = f" Most from: {sources}." if sources else ""
    if figures["ul_applies_to"] == "retinol":
        return f"{amount} of retinol a day {above}, which covers only retinol.{most}"
    return f"{amount} a day {above}.{most}"


def _period(period: Period) -> Section:
    """Which days an average is made of, which foods are missing from it, and how much of the rest is uncertain."""
    days = period.days
    name, counted = _days(days.wanted), len(days.counted)
    if counted:
        first, last = days.counted[0], days.counted[-1]
        span = day(first.isoformat()) + ("" if first == last else f" to {day(last.isoformat())}")
    if counted == days.wanted:
        lines = [f"{name}: {span}."]
    elif counted:
        lines = [f"{name}: only {counted} fully logged day{'' if counted == 1 else 's'} in the last "
                 f"{_days(days.searched)}: {span}."]
    else:
        lines = [f"{name}: no fully logged day in the last {_days(days.searched)}."]
    if days.left_out:
        reasons = ", ".join(f"{day_ranges(list(left_out))} ({reason})" for reason, left_out in days.left_out.items())
        lines.append(f"Left out: {reasons}.")
    lines += _not_counted(period) + _uncertain(period)
    return Section(name, ["\n".join(lines)])


def _not_counted(period: Period) -> list[str]:
    if period.result is None:
        return []
    coverage = period.result["coverage"]
    foods = [f"{one_line(food)} ({reason})" for kind, reason in _UNCOUNTED for food in coverage[f"{kind}_foods"]]
    if not foods:
        return []
    more = f" and {len(foods) - _MOST_NAMED} more" if len(foods) > _MOST_NAMED else ""
    share = sum(coverage[f"{kind}_weight_pct"] for kind, _ in _UNCOUNTED)
    return [f"Not counted: {', '.join(foods[:_MOST_NAMED])}{more}, {_amount(share)}% of the food by weight."]


def _uncertain(period: Period) -> list[str]:
    if period.doubts is None:
        return []
    percent = floor(period.doubts.kcal_pct + 1e-9)  # 0.9 of 9 calories can be 9.999999999999998% for Python
    if percent < _FEWEST_UNCERTAIN:
        return []
    foods = ", ".join(f"{one_line(food.name)} ({', '.join(food.reasons)})"
                      for food in period.doubts.foods[:_MOST_UNCERTAIN] if food.kcal > 0)
    return [f"Uncertain: {percent}% of the calories, most from {foods}."]


def _days(count: int) -> str:
    return "1 day" if count == 1 else f"{count} days"
