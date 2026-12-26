"""What `make analyze-cloud` prints for an answer of the function, and that its figures are the MCP tool's."""
from __future__ import annotations

import io
import json
import re
import sqlite3
from collections import Counter
from datetime import date, timedelta

import pytest
from rich.console import Console

from omni_pilot_cloud import RANGES_KEY, SUPPLEMENTS_KEY
from omni_pilot_cloud.analysis_table import cells, print_answer
from omni_pilot_cloud.config_files import replace_config
from omni_pilot_cloud.full_analysis import full_analysis
from omni_pilot_cloud.server.get_micronutrients import get_micronutrients
from tests_cloud.helpers import connect, export_file, food, food_files, quick_day

FINE = {"failed": 0, "stopped": None, "broken": [], "usda_key": None, "gemini_key": None, "gone": [], "error": None}


def nutrient(name: str = "Iron", category: str = "Minerals", **changes: object) -> dict:
    return {
        "category": category, "name": name, "unit": "mg", "amount": 12.0, "at_least": False, "target": 11, "share": 109,
        "status": "ok", "counted": 28, "wanted": 28, "limit": 45, "limit_covers": None, "supplement": None,
        "usda_data": 100.0, "above": None, "needed": 28, **changes}


def period(wanted: int | None = 28, **changes: object) -> dict:
    """The days up to 25 Dec 2026."""
    days = [(date(2026, 12, 25) - timedelta(days=back)).isoformat() for back in reversed(range(wanted or 3))]
    return {
        "wanted": wanted, "counted": days, "searched": wanted, "left_out": [], "no_data_before": None,
        "partly_logged": False, "not_counted": [], "not_counted_pct": 0, "uncertain_pct": 0, "uncertain": [], **changes}


def uncertain(name: str, *reasons: str, **changes: object) -> dict:
    return {"name": name, "reasons": list(reasons), "usda_name": None, "match_off": None, "estimates": [],
            "recipe_off": None, **changes}


def answer(*nutrients: dict, periods: tuple[dict, ...] | None = None, lookups: dict | None = FINE,
           **changes: object) -> dict:
    """By default for one nutrient over 28 days, with nothing to say about it. As JSON gives it."""
    analysis = {
        "first": None, "last": "2026-12-26", "supplements": "ok", "nutrients": nutrients or (nutrient(),),
        "periods": periods or (period(),), "recipes": [], "skipped": [], "logged_fiber_pct": None, **changes}
    return json.loads(json.dumps({"analysis": analysis, "refused": None, "lookups": lookups}))


def printed(given: dict, width: int = 200, exit_code: int = 0) -> list[str]:
    """The lines without the spaces at their ends, and without the empty ones."""
    file = io.StringIO()
    assert print_answer(given, Console(file=file, width=width)) == exit_code
    return [line.rstrip() for line in file.getvalue().splitlines() if line.strip()]


def after_the_table(given: dict) -> list[str]:
    """What is printed below the last nutrient."""
    lines = printed(given)
    last = given["analysis"]["nutrients"][-1]["name"]
    [row] = [number for number, line in enumerate(lines) if line.startswith(f"{last} ")][:1]
    return lines[row + 1:]


def test_the_whole_output():
    given = answer(
        nutrient("Vitamin A", "Vitamins", unit="mcg", amount=912, target=850, share=107, usda_data=96),
        nutrient("Vitamin C", "Vitamins", amount=99.5, target=110, share=90, status="too few days", counted=3, wanted=7,
                 needed=7),
        nutrient("Vitamin D", "Vitamins", unit="mcg", amount=6.1, at_least=True, target=20, share=30,
                 status="far below target", supplement=5, usda_data=70.6),
        nutrient("Sodium", amount=2600, target=1500, share=173, status="above limit", counted=7, wanted=7, limit=2300,
                 needed=7, above={"figure": 2600.0, "sources": [
                     {"name": "bread", "percent": 28.8}, {"name": "feta", "percent": 14.2},
                     {"name": "ramen", "percent": 11}]}),
        periods=(
            period(7, left_out=[{"reason": "partly logged", "days": ["2026-12-26"]}]),
            period(
                left_out=[{"reason": "no data", "days": ["2026-11-29", "2026-12-01"]},
                          {"reason": "partly logged", "days": ["2026-12-26"]}],
                not_counted=[("mochi", "not in USDA"), ("bun", "lookup failed")], not_counted_pct=1.2,
                uncertain_pct=4.7, uncertain=[
                    uncertain("feta", "weak match", usda_name="Cheese, feta", match_off=0.312),
                    uncertain("ramen", "estimated weight", estimates=[{"logged_g": 100, "estimated_g": 419.6}]),
                    uncertain("muesli", "recipe fits poorly", recipe_off=0.28)]),
        ),
        recipes=[{"name": "muesli", "ingredients": [("Cereals, oats, dry", 60), ("raisins", 25), ("almonds", 15)],
                  "foods": [{"name": "muesli", "off": 0.28, "fits_poorly": True},
                            {"name": "bircher", "off": 0.06, "fits_poorly": False}]}],
        skipped=["creatine", "water"], logged_fiber_pct=38, supplements="missing",
        lookups={**FINE, "failed": 5, "stopped": "rate_limited"})
    file = io.StringIO()
    assert print_answer(given, Console(file=file, width=200)) == 0
    assert [line.rstrip() for line in file.getvalue().splitlines()] == """\
4 nutrients from food, per day, up to Sat 26 Dec 2026

Nutrient   Per day           Target   Share  Status            Period       Supplement  USDA data
Vitamins
Vitamin A  912 mcg           850 mcg  107%   ok                28 days      –           96%
Vitamin C  99.5 mg           110 mg   90%    too few days      3 of 7 days  –           100%
Vitamin D  at least 6.1 mcg  20 mcg   30%    far below target  28 days      5 mcg       70.6%
Minerals
Sodium     2600 mg           1500 mg  173%   above limit       7 days       –           100%

Sodium: 2600 mg a day is above the limit of 2300 mg. Most from: bread 29%, feta 14%, ramen 11%.
"Too few days": a status needs 7 fully logged days. Fewer don't show whether intake is enough.
"At least" means that some of the foods eaten weren't counted or that USDA has no value for them, so the true amount \
can only be higher.
supplements.yaml is missing in S3, so supplements aren't counted.
Fiber: 38% from MacroFactor's logged values, the rest from USDA.

7 days: Sat 19 Dec 2026 to Fri 25 Dec 2026
  Left out: Sat 26 Dec 2026 (partly logged)
28 days: Sat 28 Nov 2026 to Fri 25 Dec 2026
  Left out: Sun 29 Nov 2026, Tue 1 Dec 2026 (no data), Sat 26 Dec 2026 (partly logged)
  Not counted: mochi (not in USDA), bun (lookup failed), 1.2% of the food by weight
  Uncertain: 4% of the calories
    feta: weak match with Cheese, feta (off 31%)
    ramen: estimated weight 100 g → 420 g
    muesli: recipe fits poorly (off 28%)

Recipes used:
  muesli: Cereals, oats, dry 60%; raisins 25%; almonds 15%
    for muesli (⚠ off 28%), bircher (off 6%)
Skipped: creatine, water

5 lookups failed. They are tried again at the next run.
USDA's limit of requests per hour is used up.""".splitlines()


def test_nothing_to_say():
    assert printed(answer()) == [
        "1 nutrient from food and supplements, per day, up to Sat 26 Dec 2026",
        "Nutrient  Per day  Target  Share  Status  Period   Supplement  USDA data",
        "Minerals", "Iron      12 mg    11 mg   109%   ok      28 days  –           100%",
        "28 days: Sat 28 Nov 2026 to Fri 25 Dec 2026"]


@pytest.mark.parametrize(("first", "days", "title"), [
    (None, {}, "up to Sat 26 Dec 2026"),
    ("2026-12-26", {"counted": ["2026-12-26"]}, "on Sat 26 Dec 2026"),
    ("2026-12-26", {"counted": ["2026-12-26"], "partly_logged": True}, "on Sat 26 Dec 2026 (partly logged)"),
    ("2026-12-20", {}, "average of 3 fully logged days from Sun 20 Dec 2026 to Sat 26 Dec 2026"),
    ("2026-12-20", {"counted": ["2026-12-26"]},
     "average of 1 fully logged day from Sun 20 Dec 2026 to Sat 26 Dec 2026"),
])
@pytest.mark.parametrize(("state", "source"), [
    ("ok", "food and supplements"), ("missing", "food"), ("invalid", "food")])
def test_the_title(first, days, title, state, source):
    given = answer(periods=(period(None if first else 28, **days),), first=first, supplements=state)
    assert printed(given)[0] == f"1 nutrient from {source}, per day, {title}"


def test_supplements_that_cannot_be_used():
    assert "supplements.yaml can't be used, so supplements aren't counted." in printed(answer(supplements="invalid"))


@pytest.mark.parametrize(("unit", "covers", "limit", "figure", "line"), [
    ("mg", None, 2300, 2600, "Iron: 2600 mg a day is above the limit of 2300 mg. Most from: bread 100%, tea under 1%."),
    ("mg", "supplements", 250.75, 400.0,
     "Iron: 400 mg a day from supplements is above the limit of 250.75 mg, which covers only supplements."),
    ("mcg", "retinol", 3000, 3200.1, "Iron: 3200.1 mcg of retinol a day is above the limit of 3000 mcg, which covers "
     "only retinol. Most from: bread 100%, tea under 1%."),
])
def test_the_three_kinds_of_limit(unit, covers, limit, figure, line):
    sources = [{"name": "bread", "percent": 99.6}, {"name": "tea", "percent": 0.4}]
    row = nutrient(unit=unit, status="above limit", limit=limit, limit_covers=covers,
                   above={"figure": figure, "sources": sources})
    assert after_the_table(answer(row))[0] == line


@pytest.mark.parametrize(("limit", "covers", "cell"), [
    (45, None, "45 mg"), (3000, "retinol", "3000 mg (retinol only)"), (None, None, "none")])
def test_named_days_have_the_limit_as_a_column(limit, covers, cell):
    given = answer(nutrient(wanted=None, counted=3, limit=limit, limit_covers=covers), first="2026-12-20",
                   periods=(period(None),))
    [_, header, _, row] = printed(given)
    assert re.split(r"\s{2,}", header)[5] == "Limit" and re.split(r"\s{2,}", row)[5] == cell


def test_too_few_days_for_several_lengths():
    rows = [nutrient("Iron", status="too few days"), nutrient("Zinc", status="too few days", needed=7),
            nutrient("Copper", status="no data", needed=14)]
    assert after_the_table(answer(*rows, periods=(period(None),)))[0] == (
        '"Too few days": a status needs 7 or 28 fully logged days, depending on the nutrient. '
        "Fewer don't show whether intake is enough.")


def test_a_period_without_days():
    zinc = nutrient("Zinc", amount=None, share=None, status="no data", counted=0, wanted=7, limit=None, usda_data=None)
    lines = printed(answer(nutrient(), zinc, periods=(
        period(7, counted=[], searched=14, left_out=[{"reason": "no data", "days": ["2026-12-25", "2026-12-26"]}]),
        period())))
    assert re.split(r"\s{2,}", lines[4]) == ["Zinc", "–", "11 mg", "–", "no data", "0 of 7 days", "–", "–"]
    assert lines[5:] == [
        "7 days: no fully logged day in the last 14 days", "  Left out: Fri 25 Dec 2026 to Sat 26 Dec 2026 (no data)",
        "28 days: Sat 28 Nov 2026 to Fri 25 Dec 2026"]


def test_a_period_with_too_few_days():
    given = answer(periods=(period(7, counted=["2026-12-20", "2026-12-24"], searched=14),))
    assert after_the_table(given) == [
        "7 days: only 2 fully logged days in the last 14 days: Sun 20 Dec 2026 to Thu 24 Dec 2026"]


def test_the_lines_about_named_days():
    given = answer(first="2026-11-01", periods=(period(
        None, no_data_before="2026-12-01", left_out=[{"reason": "no food logged", "days": ["2026-12-02"]}]),))
    assert after_the_table(given) == [
        "The days asked for:", "  No data before Tue 1 Dec 2026", "  Left out: Wed 2 Dec 2026 (no food logged)"]


def test_everything_is_named():
    """Claude's answers stop after some foods and some stretches of days."""
    days = [(date(2026, 1, 1) + timedelta(days=2 * number)).isoformat() for number in range(60)]
    foods = [(f"food {number}", "lookup failed") for number in range(60)]
    lines = printed(answer(periods=(period(
        left_out=[{"reason": "no data", "days": days}], not_counted=foods, not_counted_pct=50, uncertain_pct=5,
        uncertain=[uncertain(name, "weak match") for name, _ in foods]),)))
    text = "\n".join(lines)
    assert "Fri 1 May 2026, " not in text and text.count("(lookup failed)") == 60
    assert text.count("2026, ") == 59 and text.count("weak match") == 60 and "more" not in text


@pytest.mark.parametrize(("percent", "text"), [
    (0, "0%"), (0.0004, "under 1%"), (0.99, "under 1%"), (0.9999999999, "1%"), (1.99, "1%"),
    (9.999999999999998, "10%"), (100, "100%")])
def test_the_share_of_uncertain_calories(percent, text):
    given = answer(periods=(period(uncertain_pct=percent, uncertain=[uncertain("feta", "weak match")]),))
    assert after_the_table(given)[1] == f"  Uncertain: {text} of the calories"


@pytest.mark.parametrize(("percent", "text"), [(0, "0%"), (0.4, "under 1%"), (1, "1%"), (12.34, "12.3%")])
def test_the_share_of_the_foods_that_were_not_counted(percent, text):
    given = answer(periods=(period(not_counted=[("bun", "not translated")], not_counted_pct=percent),))
    assert after_the_table(given)[1] == f"  Not counted: bun (not translated), {text} of the food by weight"


def grams(*pairs: tuple[float, float | None]) -> list[dict]:
    return [{"logged_g": logged, "estimated_g": estimated} for logged, estimated in pairs]


@pytest.mark.parametrize(("food", "text"), [
    (uncertain("x", "weak match", usda_name="Cheese, feta", match_off=0.312), "weak match with Cheese, feta (off 31%)"),
    (uncertain("x", "weak match", usda_name="Cheese, feta"), "weak match with Cheese, feta"),
    (uncertain("x", "weak match", usda_name="", match_off=1.2), "weak match (off 120%)"),
    (uncertain("x", "weak match", usda_name="Cheese, feta", match_off=0.004),
     "weak match with Cheese, feta (off under 1%)"),
    (uncertain("x", "weak match"), "weak match"),
    (uncertain("x", "estimated weight", estimates=grams((100, 420.4), (100, 380), (100, 419.6))),
     "estimated weight 100 g → 420 g ×2, 100 g → 380 g"),
    (uncertain("x", "estimated weight", estimates=grams((100, None), (100, None))),
     "placeholder weight 100 g, not estimated ×2"),
    (uncertain("x", "estimated weight"), "estimated weight"),
    (uncertain("x", "recipe fits poorly", recipe_off=0.28), "recipe fits poorly (off 28%)"),
    (uncertain("x", "recipe fits poorly"), "recipe fits poorly"),
    (uncertain("x", "weak match", "estimated weight", usda_name="Lasagna", match_off=0.4, estimates=grams((100, 500))),
     "weak match with Lasagna (off 40%); estimated weight 100 g → 500 g"),
])
def test_what_is_known_about_an_uncertain_food(food, text):
    given = answer(periods=(period(uncertain_pct=5, uncertain=[food]),))
    assert after_the_table(given)[2:] == [f"    x: {text}"]


def test_a_recipe_that_was_not_checked():
    recipe = {"name": "salad", "ingredients": [("oats", 99.7), ("salt", 0.3)],
              "foods": [{"name": "bowl", "off": None, "fits_poorly": False}]}
    assert after_the_table(answer(recipes=[recipe]))[1:] == [
        "Recipes used:", "  salad: oats 100%; salt under 1%", "    for bowl (not checked)"]


@pytest.mark.parametrize(("percent", "line"), [
    (None, None), (0, None), (0.2, "Fiber: under 1% from MacroFactor's logged values, the rest from USDA."),
    (37.6, "Fiber: 37.6% from MacroFactor's logged values, the rest from USDA.")])
def test_the_share_of_logged_fiber(percent, line):
    assert [one for one in printed(answer(logged_fiber_pct=percent)) if "Fiber" in one] == ([line] if line else [])


GO_ON = "Changes to foods don't count until"


@pytest.mark.parametrize(("trouble", "lines"), [
    ({}, []),
    ({"error": "ClientError SlowDown"}, ["The food lookups didn't work: ClientError SlowDown."]),
    ({"broken": ["custom_foods.yaml: recipe 3 isn't valid", "food_db.json: not valid"]},
     [f"custom_foods.yaml can't be used: recipe 3 isn't valid. {GO_ON} it is corrected.",
      f"food_db.json can't be used: not valid. {GO_ON} it is corrected."]),
    ({"broken": ["the food files have a text: made up"]},
     [f"The food files can't be used: the food files have a text: made up. {GO_ON} they are corrected."]),
    ({"failed": 1}, ["1 lookup failed. It is tried again at the next run."]),
    ({"failed": 5}, ["5 lookups failed. They are tried again at the next run."]),
    ({"usda_key": "rejected"}, ["USDA rejects the API key. Run `make set-api-keys`."]),
    ({"usda_key": "missing"}, ["The USDA key is missing. Run `make set-api-keys`."]),
    ({"gemini_key": "rejected"}, ["Gemini rejects the API key. Run `make set-api-keys`."]),
    ({"gemini_key": "missing"}, ["The Gemini key is missing. Run `make set-api-keys`."]),
    ({"usda_key": "unknown", "gemini_key": "unknown"}, []),
    ({"stopped": "rate_limited"}, ["USDA's limit of requests per hour is used up."]),
    ({"stopped": "failures"}, ["USDA didn't answer."]),
    ({"stopped": "time"}, ["The time for lookups was used up."]),
    ({"stopped": "no_key"}, []),
    ({"stopped": "key_refused"}, []),
    ({"gone": ["salad", "muesli"]},
     ['The recipe "salad" uses a USDA food that no longer exists, so its foods aren\'t counted.',
      'The recipe "muesli" uses a USDA food that no longer exists, so its foods aren\'t counted.']),
], ids=str)
def test_the_lines_about_failed_lookups(trouble, lines):
    given = answer(lookups={**FINE, **trouble})
    assert after_the_table(given)[1:] == lines
    refused = {"analysis": None, "refused": "There are no figures.", "lookups": given["lookups"]}
    assert printed(refused, exit_code=1) == ["There are no figures.", *lines]


def test_a_refusal_without_lookups():
    assert printed({"analysis": None, "refused": "It is switched off.", "lookups": None}, exit_code=1) == [
        "It is switched off."]


def test_the_colours():
    colours = {"ok": "32", "below target": "33", "far below target": "31", "above limit": "38;5;208",
               "too few days": "2", "no data": "2"}
    file = io.StringIO()
    console = Console(file=file, width=200, force_terminal=True, color_system="256")
    print_answer(answer(*(nutrient(f"N{number}", status=status) for number, status in enumerate(colours))), console)
    lines = file.getvalue().splitlines()
    for number, (status, colour) in enumerate(colours.items()):
        [row] = [line for line in lines if line.startswith(f"N{number} ")]
        assert re.search(re.escape(f"\x1b[{colour}m{status}") + r" *\x1b\[0m", row)
    assert any(line.startswith("\x1b[1mMinerals") for line in lines)


def test_names_are_printed_as_they_are():
    """Nothing in a name is formatting, and a name never breaks its line."""
    soup, cake = "Soup [bold]x[/bold]", "Cake\r\n  [red]y |"
    given = answer(
        nutrient(soup, soup, status="above limit", above={
            "figure": 50, "sources": [{"name": soup, "percent": 60}, {"name": cake, "percent": 40}]}),
        periods=(period(not_counted=[(cake, "not in USDA")], uncertain_pct=5, uncertain=[
            uncertain(cake, "weak match", usda_name=soup)]),),
        recipes=[{"name": cake, "ingredients": [(soup, 100)], "foods": [
            {"name": cake, "off": None, "fits_poorly": False}]}],
        skipped=[cake, soup], lookups={**FINE, "gone": [cake]})
    assert printed(given)[2:] == [
        f"{soup}", f"{soup}  12 mg    11 mg   109%   above limit  28 days  –           100%",
        f"{soup}: 50 mg a day is above the limit of 45 mg. Most from: {soup} 60%, Cake [red]y | 40%.",
        "28 days: Sat 28 Nov 2026 to Fri 25 Dec 2026", "  Not counted: Cake [red]y | (not in USDA), 0% of the food "
        "by weight", "  Uncertain: 5% of the calories", f"    Cake [red]y |: weak match with {soup}", "Recipes used:",
        f"  Cake [red]y |: {soup} 100%", "    for Cake [red]y | (not checked)", f"Skipped: Cake [red]y |, {soup}",
        'The recipe "Cake [red]y |" uses a USDA food that no longer exists, so its foods aren\'t counted.']


@pytest.mark.parametrize("wanted", [28, None])
def test_a_narrow_terminal_cuts_nothing(wanted):
    row = nutrient("Phenylalanine + Tyrosine", amount=123456.7, at_least=True, target=1234.56, share=9999,
                   status="far below target", limit=12345.67, limit_covers="supplements", supplement=1234.5,
                   usda_data=99.9, wanted=wanted, counted=5)
    given = answer(row, periods=(period(wanted, not_counted=[("a long name " * 10, "not in USDA")]),),
                   first=None if wanted else "2026-12-20")
    lines = printed(given, width=80)
    text = "\n".join(lines)
    assert "…" not in text
    for figure in ("123456.7", "1234.56", "9999%", "1234.5", "99.9%", "28" if wanted else "12345.67"):
        assert figure in text  # in one piece
    end = next(number for number, line in enumerate(lines) if line.startswith('"At least"'))
    assert max(map(len, lines[1:end])) <= 80
    # Nothing is lost in a very narrow one either, though a figure can take two lines there.
    very_narrow, wide = (Counter("".join("".join(printed(given, width)).split())) for width in (40, 200))
    assert very_narrow == wide
    assert ("a long name " * 10).strip() in text  # the terminal wraps this one, so that it can be copied


def test_output_that_is_no_terminal_keeps_its_width(capsys, monkeypatch):
    """Such as on the switch day, when an agent reads it."""
    monkeypatch.setenv("COLUMNS", "60")
    names = [f"Phenylalanine + Tyrosine {number}" for number in range(35)]
    rows = [nutrient(name, amount=123456.7, at_least=True, status="far below target", wanted=None, counted=5,
                     limit=3000, limit_covers="supplements", supplement=1234.5) for name in names]
    assert print_answer(answer(*rows, first="2026-12-20", periods=(period(None),))) == 0
    lines = capsys.readouterr().out.splitlines()
    for name in names:
        [line] = [one for one in lines if one.startswith(f"{name} ")]
        assert re.split(r"\s{2,}", line.strip()) == [
            name, "at least 123456.7 mg", "11 mg", "109%", "far below target", "3000 mg (supplements only)",
            "1234.5 mg", "100%"]


# The figures against those of get_micronutrients

TODAY = date(2026, 1, 5)


def back(days: int) -> date:
    return TODAY - timedelta(days=days)


def tool_rows(connection: sqlite3.Connection, first: date | None, last: date) -> dict[str, list[str]]:
    """The cells after the name, by nutrient."""
    text = get_micronutrients(connection, TODAY, None, first and first.isoformat(), last.isoformat())
    lines = text.split("\n\n")[0].splitlines()
    [header] = [number for number, line in enumerate(lines) if line.startswith("Nutrient ")]
    with_supplements = "Supplement" in lines[header]
    rows = {}
    for line in lines[header + 1:]:
        name, *rest = (cell.strip() for cell in line.split("|"))
        supplement = rest.pop() if with_supplements else ""
        rows[name] = [rest[0].partition(" (USDA data")[0], *rest[1:], supplement or "–"]
    return rows


def limit_sentences(text: str) -> set[str]:
    return {line for line in text.splitlines() if "above the limit of" in line}


def sample_index(tmp_path, **changes: dict) -> sqlite3.Connection:
    """40 days with a complete food, one that USDA knows little about, and one it doesn't know. Today is partly logged.
    `changes` are changes to nutrients in the ranges."""
    files = food_files({
        "Test Bread": {"nutrients": {"iron_mg": 1.27, "vitamin_c_mg": 109.9499, "zinc_mg": 40.0502, "sodium_mg": 2600,
                                     "calcium_mg": 999.96, "vitamin_a_mcg": 5000, "retinol_mcg": 3000.0502,
                                     "magnesium_mg": 100, "potassium_mg": 0.04}},
        "Test Rice": {"nutrients": {"iron_mg": 0.4}}, "Test Shake": {"text": "shake", "not_found": True}})
    foods = [food(back(one).isoformat(), name, 300 if one == 0 else 2300, grams=weight)
             for one in range(40) for name, weight in (("Test Bread", 100), ("Test Rice", 30), ("Test Shake", 7))
             if one or name == "Test Bread"]
    export = export_file([quick_day(back(one).isoformat(), expenditure=2400) for one in range(40)], foods)
    connection = connect(tmp_path, export, food=files)
    replace_config(connection, SUPPLEMENTS_KEY, {"magnesium_mg": 400.25, "vitamin_a_mcg": 0, "iron_mg": 5}, '"e"')
    [content] = connection.execute("SELECT content_json FROM config_files WHERE source_key = ?",
                                   (RANGES_KEY,)).fetchone()
    ranges = json.loads(content)
    for key, fields in changes.items():
        ranges["nutrients"][key].update(fields)
    replace_config(connection, RANGES_KEY, ranges, '"e"')
    return connection


@pytest.mark.parametrize(("first", "last"), [
    (None, TODAY), (None, back(5)), (back(30), TODAY), (back(5), back(3)), (TODAY, TODAY), (back(1), back(1)),
], ids=["no dates", "only an end", "enough days", "too few days", "a partly logged day", "one day"])
@pytest.mark.parametrize("supplements", [True, False])
def test_the_same_figures_as_the_tool(tmp_path, first, last, supplements):
    connection = sample_index(tmp_path, potassium_mg={"ai": 0}, copper_mg={"averaging_period_days": 60})
    if not supplements:
        connection.execute("UPDATE config_files SET state = 'missing', content_json = NULL WHERE source_key = ?",
                           (SUPPLEMENTS_KEY,))
    found = json.loads(json.dumps(full_analysis(connection, first, last)))
    rows = {name: rest[:-1] for name, *rest in map(cells, found["nutrients"])}
    assert len(rows) == 35 and rows == tool_rows(connection, first, last)

    sentences = limit_sentences("\n".join(printed(answer(**found))))
    assert sentences == limit_sentences(
        get_micronutrients(connection, TODAY, None, first and first.isoformat(), last.isoformat()))
    if first is None:  # two of the figures lie so close to their limits that rounding them again would reach it
        assert {"Zinc", "Sodium", "Vitamin A"} <= {line.partition(":")[0] for line in sentences}


def test_the_same_figures_as_the_tool_when_a_period_has_no_day(tmp_path):
    connection = connect(tmp_path, export_file(foods=[food(back(20).isoformat(), "Test Bread")]),
                         food=food_files({"Test Bread": {"nutrients": {"iron_mg": 1}}}))
    rows = {name: rest[:-1] for name, *rest in map(cells, full_analysis(connection, None, TODAY)["nutrients"])}
    assert rows == tool_rows(connection, None, TODAY)
    assert {cells[3] for cells in rows.values()} >= {"no data", "far below target"}


@pytest.mark.parametrize(("key", "eaten", "changes"), [
    *(("vitamin_c_mg", eaten, {"rda": target}) for eaten, target in (
        (109.96, 110), (109.94, 110), (109.9499, 110), (54.9, 110), (55, 110), (109.6, 110), (2.3, 0.1), (2.7, 2.725),
        (0.04, 110), (5, 0), (0, 0))),
    ("zinc_mg", 40.04, {}), ("zinc_mg", 40.0502, {}),
])
def test_the_same_figures_as_the_tool_near_a_target_or_a_limit(tmp_path, key, eaten, changes):
    foods = [food(back(one).isoformat(), "Test Bread", grams=100) for one in range(28)]
    files = food_files({"Test Bread": {"nutrients": {key: eaten}}})
    connection = connect(tmp_path, export_file(foods=foods), food=files)
    [content] = connection.execute("SELECT content_json FROM config_files WHERE source_key = ?",
                                   (RANGES_KEY,)).fetchone()
    ranges = json.loads(content)
    ranges["nutrients"][key].update(changes)
    replace_config(connection, RANGES_KEY, ranges, '"e"')
    found = full_analysis(connection, None, TODAY)
    assert {name: rest[:-1] for name, *rest in map(cells, found["nutrients"])} == tool_rows(connection, None, TODAY)
