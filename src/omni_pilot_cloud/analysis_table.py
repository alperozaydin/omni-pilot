"""Prints what the function answers to `make analyze-cloud`: the table, everything behind the figures, and what is known
about failed lookups. Only on the Mac.

What the MCP tool says too has its words (`server/get_micronutrients.py`). Unlike there, nothing is left out for being
long or small. Names from files go through `Text`, so nothing in them is read as formatting.
"""
from __future__ import annotations

import sys
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from datetime import date
from math import floor

from rich.console import Console
from rich.table import Table
from rich.text import Text

from omni_pilot_cloud import FOOD_FILES, SUPPLEMENTS_KEY
from omni_pilot_cloud.analyze_job import Answer, LookupTrouble
from omni_pilot_cloud.days import day, day_ranges
from omni_pilot_cloud.full_analysis import Estimate, FullAnalysis, NutrientRow, PeriodData, Recipe, Uncertain
from omni_pilot_cloud.server.formats import amount, load, whole
from omni_pilot_cloud.server.get_micronutrients import (
    AT_LEAST,
    above_limit,
    averaged_over,
    limit_cell,
    period_days,
    too_few_days,
    which_days,
)
from omni_pilot_cloud.shown_figures import TOO_FEW_DAYS

_COLUMNS = ("Nutrient", "Per day", "Target", "Share", "Status", "Period", "Supplement", "USDA data")
_GAP = "–"
_COLOURS = {"ok": "green", "below target": "yellow", "far below target": "red", "above limit": "dark_orange"}
_FULL_WIDTH = 200  # wider than the table gets. Without a terminal, Rich would use 80 columns
_KEYS = "Run `make set-api-keys`."
_STOPPED = {  # the other two reasons are told by the keys
    "rate_limited": "USDA's limit of requests per hour is used up.",
    "failures": "USDA didn't answer.",
    "time": "The time for lookups was used up.",
}


def print_answer(answer: Answer, console: Console | None = None) -> int:
    """Returns the exit code: 0 with figures, whatever is missing from them."""
    if console is None:
        console = Console() if sys.stdout.isatty() else Console(width=_FULL_WIDTH)
    analysis = answer["analysis"]
    if analysis is None:
        _print(console, [answer["refused"]])
    else:
        _print(console, [_title(analysis), ""])
        console.print(_table(analysis["nutrients"]))
        parts = (_notes(analysis), _periods(analysis["periods"]), _foods(analysis))
        for lines in filter(None, map(list, parts)):
            _print(console, ["", *lines])
    lines = list(_failed_lookups(answer["lookups"])) if answer["lookups"] else []
    if lines:
        _print(console, ["", *lines])
    return 1 if analysis is None else 0


def cells(one: NutrientRow) -> tuple[str, ...]:
    """The row of a nutrient. With named days it has the limit in place of the period, as in Claude's answer."""
    unit = _plain(one["unit"])

    def with_unit(value: float | None, show: Callable[[float], str]) -> str:
        return _GAP if value is None else f"{show(value)} {unit}"

    per_day = with_unit(one["amount"], amount)
    return (
        _plain(one["name"]),
        f"at least {per_day}" if one["at_least"] else per_day,
        with_unit(one["target"], load),
        _GAP if one["share"] is None else f"{one['share']}%",
        one["status"],
        limit_cell(one["limit"], unit, one["limit_covers"]) if one["wanted"] is None
        else averaged_over(one["counted"], one["wanted"]),
        with_unit(one["supplement"], amount),
        _GAP if one["usda_data"] is None else _percent(one["usda_data"], amount),
    )


def _title(analysis: FullAnalysis) -> str:
    nutrients = len(analysis["nutrients"])
    source = "food and supplements" if analysis["supplements"] == "ok" else "food"
    if analysis["first"] is None:
        days = f"up to {day(analysis['last'])}"
    else:
        [period] = analysis["periods"]
        first, last = date.fromisoformat(analysis["first"]), date.fromisoformat(analysis["last"])
        days = which_days(len(period["counted"]), first, last, period["partly_logged"])
    return f"{nutrients} nutrient{'' if nutrients == 1 else 's'} from {source}, per day, {days}"


def _table(nutrients: list[NutrientRow]) -> Table:
    """One table for all categories, so that their columns line up. In a narrow terminal its texts wrap."""
    table = Table(box=None, pad_edge=False)
    named_days = nutrients[0]["wanted"] is None
    for name in _COLUMNS:  # without a smallest width: when those don't fit, Rich cuts off the last columns
        table.add_column("Limit" if named_days and name == "Period" else name, overflow="fold")
    category = None
    for one in nutrients:
        if one["category"] != category:
            category = one["category"]
            table.add_row(Text(_plain(category), "bold"))
        table.add_row(*(Text(cell, _COLOURS.get(cell, "dim") if name == "Status" else "")
                        for name, cell in zip(_COLUMNS, cells(one))))
    return table


def _notes(analysis: FullAnalysis) -> Iterator[str]:
    """The lines about the table."""
    for one in analysis["nutrients"]:
        if one["above"] is not None:
            sources = [f"{_plain(source['name'])} {_percent(source['percent'])}" for source in one["above"]["sources"]]
            yield above_limit(_plain(one["name"]), one["above"]["figure"], one["limit"], _plain(one["unit"]),
                              one["limit_covers"], sources)
    needed = sorted({one["needed"] for one in analysis["nutrients"] if one["status"] == TOO_FEW_DAYS})
    if needed:
        yield too_few_days(needed)
    if any(one["at_least"] for one in analysis["nutrients"]):
        yield AT_LEAST
    if analysis["supplements"] != "ok":
        what = "is missing in S3" if analysis["supplements"] == "missing" else "can't be used"
        yield f"{SUPPLEMENTS_KEY} {what}, so supplements aren't counted."
    if analysis["logged_fiber_pct"]:
        share = _percent(analysis["logged_fiber_pct"], amount)
        yield f"Fiber: {share} from MacroFactor's logged values, the rest from USDA."


def _periods(periods: list[PeriodData]) -> Iterator[str]:
    for period in periods:
        lines = list(_period(period))
        if period["wanted"] is not None:
            counted = list(map(date.fromisoformat, period["counted"]))
            yield period_days(period["wanted"], counted, period["searched"])
        elif lines:
            yield "The days asked for:"
        yield from lines


def _period(period: PeriodData) -> Iterator[str]:
    """What is missing from the days, and everything that is uncertain."""
    if period["no_data_before"] is not None:
        yield f"  No data before {day(period['no_data_before'])}"
    if period["left_out"]:
        left_out = ((list(map(date.fromisoformat, one["days"])), one["reason"]) for one in period["left_out"])
        yield "  Left out: " + ", ".join(f"{day_ranges(days, most=len(days))} ({reason})" for days, reason in left_out)
    if period["not_counted"]:
        foods = ", ".join(f"{_plain(food)} ({reason})" for food, reason in period["not_counted"])
        yield f"  Not counted: {foods}, {_percent(period['not_counted_pct'], amount)} of the food by weight"
    if period["uncertain"]:
        yield f"  Uncertain: {_percent(period['uncertain_pct'], lambda value: str(floor(value)))} of the calories"
    for food in period["uncertain"]:
        yield f"    {_plain(food['name'])}: {'; '.join(_doubt(food, reason) for reason in food['reasons'])}"


def _doubt(food: Uncertain, reason: str) -> str:
    """The reason with what is known about it. For a food without a weight that is nothing."""
    if reason == "weak match":
        name = f" with {_plain(food['usda_name'])}" if food["usda_name"] else ""
        return reason + name + _off(food["match_off"])
    if reason == "recipe fits poorly":
        return reason + _off(food["recipe_off"])
    if food["estimates"]:
        counted = Counter(map(_estimate, food["estimates"]))
        texts = [text + (f" ×{count}" if count > 1 else "") for text, count in counted.items()]
        fitted = any(one["estimated_g"] is not None for one in food["estimates"])  # it is all of them or none
        return f"{reason if fitted else 'placeholder weight'} {', '.join(texts)}"
    return reason


def _estimate(one: Estimate) -> str:
    if one["estimated_g"] is None:
        return f"{whole(one['logged_g'])} g, not estimated"
    return f"{whole(one['logged_g'])} g → {whole(one['estimated_g'])} g"


def _off(distance: float | None) -> str:
    return "" if distance is None else f" (off {_percent(100 * distance)})"


def _foods(analysis: FullAnalysis) -> Iterator[str]:
    if analysis["recipes"]:
        yield "Recipes used:"
    for recipe in analysis["recipes"]:
        yield from _recipe(recipe)
    if analysis["skipped"]:
        yield f"Skipped: {', '.join(map(_plain, analysis['skipped']))}"


def _recipe(recipe: Recipe) -> Iterable[str]:
    ingredients = ", ".join(f"{_plain(name)} {_percent(share)}" for name, share in recipe["ingredients"])
    foods = ", ".join(
        _plain(food["name"])
        + (" (not checked)" if food["off"] is None
           else f" ({'⚠ ' if food['fits_poorly'] else ''}off {_percent(100 * food['off'])})")
        for food in recipe["foods"])
    return f"  {_plain(recipe['name'])}: {ingredients}", f"    for {foods}"


def _failed_lookups(trouble: LookupTrouble) -> Iterator[str]:
    """One line per cause. They are about all logged foods, not only those of the shown days."""
    if trouble["error"] is not None:
        yield f"The food lookups didn't work: {trouble['error']}."
    for reason in trouble["broken"]:
        key, _, rest = reason.partition(": ")
        what, corrected = (f"{key} can't be used: {rest}", "it is") if key in FOOD_FILES else (
            f"The food files can't be used: {reason}", "they are")
        yield f"{what}. Changes to foods don't count until {corrected} corrected."
    if trouble["failed"]:
        what, again = ("1 lookup", "It is") if trouble["failed"] == 1 else (f"{trouble['failed']} lookups", "They are")
        yield f"{what} failed. {again} tried again at the next run."
    for service in ("USDA", "Gemini"):
        state = trouble[f"{service.lower()}_key"]
        if state == "rejected":
            yield f"{service} rejects the API key. {_KEYS}"
        if state == "missing":
            yield f"The {service} key is missing. {_KEYS}"
    if trouble["stopped"] in _STOPPED:
        yield _STOPPED[trouble["stopped"]]
    for recipe in trouble["gone"]:
        yield (f'The recipe "{_plain(recipe)}" uses a USDA food that no longer exists, '
               "so its foods aren't counted.")


def _percent(value: float, show: Callable[[float], str | None] = whole) -> str:
    """A small share is never shown as 0%."""
    value += 1e-9  # 10% can be 9.999999999999998% for Python
    if value < 1:
        return "0%" if value < 2e-9 else "under 1%"
    return f"{show(value)}%"


def _plain(text: str) -> str:
    """A text from a file in one line."""
    return " ".join(text.split())


def _print(console: Console, lines: Iterable[str]) -> None:
    """The terminal wraps long lines, not Rich, so that they can be copied as one."""
    for line in lines:
        console.print(Text(line), soft_wrap=True)
