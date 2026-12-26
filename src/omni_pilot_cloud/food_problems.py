"""What is wrong with the food lookups: broken food files, API keys that don't work, foods that keep failing. No I/O.

The texts end up in an email and in index/status.json. So no name of a food or a recipe leaves this module, and no USDA
ID, which tells what food it is. Recipes are named by their number in the file, foods are only counted, and the status
has a hash of a food's name.
"""
from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import date
from typing import NamedTuple

from omni_pilot_cloud import FOOD_FILES, RECIPES_KEY
from omni_pilot_cloud.days import ranges
from omni_pilot_cloud.food_lookup import KeyTrouble, LookedUp
from omni_pilot_cloud.health_index import WaitingFood, waiting_foods
from omni_pilot_cloud.jobs import LookupRun
from omni_pilot_cloud.open_problems import (
    API_KEY,
    FAILING_FOODS,
    FOOD_FILE,
    LOOKUPS,
    MISSING_ID,
    Affected,
    Mornings,
    Problem,
    Status,
    food_file_problem_id,
)
from omni_pilot_cloud.repair import Repaired

REPORTED_AFTER = 3  # mornings in a row

_ASK = "Ask Claude Code in the omni-pilot repo to look at it."
_CORRECT_RECIPES = "Run `make pull` in the omni-pilot repo, correct the file and run `make push`."


class FoodProblems(NamedTuple):
    problems: list[Problem]
    failing: dict[str, Mornings]  # as in Status
    crashed: Mornings | None


class _Service(NamedTuple):
    problem_id: str
    name: str
    state: str  # of the foods that wait for it
    done: str  # what it does with them


_USDA = _Service(f"{API_KEY}:usda", "USDA", "lookup_failed", "looked up")
_GEMINI = _Service(f"{API_KEY}:gemini", "Gemini", "untranslated", "translated")


def find_food_problems(connection: sqlite3.Connection, repaired: Repaired, run: LookupRun, before: Status | None,
                       today: date) -> FoodProblems:
    """The open problems after a lookup step, the worst first, and the mornings counted for the next check.

    `before` is what the last check found. A problem that this run can't tell anything about stays as it was there:
    closing it, only to find it again on the next morning, would send a second "new" email. The others come without
    `since` and `emailed`.
    """
    earlier = {one.id: one for one in before.problems} if before else {}
    failing = before.failing if before else {}
    waiting = waiting_foods(connection)
    # What the run says about the keys and the recipes. It says nothing when it crashed or a food file is broken.
    known = run.found if run.found is not None and run.found.broken is None else None

    problems = list(_food_files(connection, repaired, run))
    if food_file_problem_id(RECIPES_KEY) not in {one.id for one in problems}:
        problems += _missing_ids(known, waiting, earlier)
    problems += _key(_USDA, "unknown" if known is None else known.usda_key, waiting, earlier)
    problems += _key(_GEMINI, "unknown" if known is None else known.gemini_key, waiting, earlier)

    if run.error is not None:
        crashed = _one_more(before.crashed if before else None, today)
        if FAILING_FOODS in earlier:
            problems.append(earlier[FAILING_FOODS])
        if crashed.count >= REPORTED_AFTER:
            problems.append(_crash(crashed.count, run.error, waiting))
        return FoodProblems(problems, failing, crashed)
    if known is not None and not any(one.kind == FOOD_FILE for one in problems):  # else the catalog is an old one
        recipes = {recipe.name for recipe in known.gone}
        # USDA answered for these, so they start again at zero. If they kept their number, a USDA that is down now and
        # then would add up to an email about failing foods, although it never failed for long.
        waiting = [one for one in waiting if one.recipe_name not in recipes]
        left_out = _waiting_for_a_key(waiting, {one.id for one in problems})
        failing = _count(waiting, left_out, failing, today)
        problems += _failing_foods([one for one in waiting if one.name not in left_out
                                    and failing[_hash(one.name)].count >= REPORTED_AFTER])
    return FoodProblems(problems, failing, None)


def _food_files(connection: sqlite3.Connection, repaired: Repaired, run: LookupRun) -> Iterable[Problem]:
    invalid = dict(connection.execute("SELECT source_key, reason FROM food_files WHERE state = 'invalid'"))
    # Without a crash, the lookup step has brought these up to date since.
    failed = {file.key: file.reason for file in repaired.not_indexed} if run.error is not None else {}
    for key in FOOD_FILES:
        reason = invalid.get(key, failed.get(key))
        if reason is None or reason.startswith(tuple(f"{other}: " for other in FOOD_FILES if other != key)):
            continue  # a broken file fails the runs of the other two as well
        yield Problem(
            food_file_problem_id(key), FOOD_FILE, True, f"{key} can't be used: {reason.removeprefix(f'{key}: ')}.",
            _CORRECT_RECIPES if key == RECIPES_KEY else _ASK,
            f"{key} can't be used, so changes to foods don't count yet", (Affected("micronutrients"),))


def _missing_ids(known: LookedUp | None, waiting: Sequence[WaitingFood],
                 earlier: Mapping[str, Problem]) -> Iterable[Problem]:
    """All recipes with one are the same problem as an invalid file, so correcting one mistake and finding the next is
    no new problem."""
    problem_id = food_file_problem_id(RECIPES_KEY)
    if known is not None and known.gone:
        names = {recipe.name for recipe in known.gone}
        yield Problem(
            problem_id, MISSING_ID, True, _recipes([recipe.number for recipe in known.gone]),
            "Ask Claude Code in the omni-pilot repo to find another one.",
            "a recipe uses a USDA food that no longer exists, so its foods aren't counted",
            _days_of(one for one in waiting if one.recipe_name in names))
    elif (known is None or known.gone_unknown) and problem_id in earlier and earlier[problem_id].kind == MISSING_ID:
        yield earlier[problem_id]


def _recipes(numbers: Sequence[int]) -> str:
    *others, last = map(str, numbers)
    if not others:
        return f"Recipe {last} in {RECIPES_KEY} uses a USDA food that no longer exists."
    return f"Recipes {', '.join(others)} and {last} in {RECIPES_KEY} use USDA foods that no longer exist."


def _key(service: _Service, trouble: KeyTrouble | None, waiting: Sequence[WaitingFood],
         earlier: Mapping[str, Problem]) -> Iterable[Problem]:
    if trouble == "unknown" and service.problem_id in earlier:
        yield earlier[service.problem_id]
    if trouble not in ("rejected", "missing"):
        return
    what = f"{service.name} rejects the API key" if trouble == "rejected" else f"the {service.name} key is missing"
    yield Problem(
        service.problem_id, API_KEY, True, f"{what[0].upper()}{what[1:]}, so new foods can't be {service.done}.",
        "Run `make set-api-keys` in the omni-pilot repo.", f"{what}, so new foods aren't counted",
        _days_of(one for one in waiting if one.state == service.state))


def _waiting_for_a_key(waiting: Sequence[WaitingFood], open_ids: Collection[str]) -> set[str]:
    """The foods that fail because of a key whose problem is open already."""
    states = {service.state for service in (_USDA, _GEMINI) if service.problem_id in open_ids}
    return {one.name for one in waiting if one.state in states}


def _count(waiting: Sequence[WaitingFood], left_out: Collection[str], before: Mapping[str, Mornings],
           today: date) -> dict[str, Mornings]:
    """This morning says nothing about a food that is left out, so its number stays. One that isn't waiting any more
    has none."""
    failing = {}
    for name in {one.name for one in waiting}:
        key = _hash(name)
        if name not in left_out:
            failing[key] = _one_more(before.get(key), today)
        elif key in before:
            failing[key] = before[key]
    return failing


def _one_more(before: Mornings | None, today: date) -> Mornings:
    """A day counts once, however often the check runs."""
    if before is not None and before.last == today.isoformat():
        return before
    return Mornings(before.count + 1 if before else 1, today.isoformat())


def _failing_foods(failing: Sequence[WaitingFood]) -> Iterable[Problem]:
    """One problem for all, so another food that fails causes no email of its own."""
    count = len({one.name for one in failing})
    if count == 0:
        return
    foods, counted = ("1 food", "it isn't counted") if count == 1 else (f"{count} foods", "they aren't counted")
    yield Problem(
        FAILING_FOODS, FAILING_FOODS, True,
        f"{foods} still can't be looked up or translated after {REPORTED_AFTER} mornings or more.",
        "Nothing, if USDA or Gemini has an outage.\n"
        "Otherwise ask Claude Code in the omni-pilot repo to give them a lookup text or a recipe.",
        f"{foods} still can't be looked up, so {counted}", _days_of(failing))


def _crash(mornings: int, error: str, waiting: Sequence[WaitingFood]) -> Problem:
    return Problem(
        LOOKUPS, LOOKUPS, True, f"The food lookups haven't worked for {mornings} mornings: {error}.", _ASK,
        "the food lookups don't work at the moment, so new foods aren't counted", _days_of(waiting))


def _days_of(foods: Iterable[WaitingFood]) -> tuple[Affected, ...]:
    days = sorted({date.fromisoformat(one.date) for one in foods})
    return tuple(Affected("micronutrients", first.isoformat(), last.isoformat()) for first, last in ranges(days))


def _hash(name: str) -> str:
    return hashlib.sha256(name.encode()).hexdigest()[:8]
