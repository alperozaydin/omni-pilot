"""The lookup step: translate and match the logged foods that have no nutrients yet, and save what was found.

It runs the app's own loop on a temporary copy of the database and the mappings, over all days in the Health Index. The
copies go back to S3 only if nothing else wrote the files since. Otherwise what was found is merged into the new version
and the loop runs again, so that a person's change always stays and only what is new is looked up.

No error here names a food, a recipe, a lookup text or a key.
"""
from __future__ import annotations

import re
import sqlite3
from collections import Counter
from collections.abc import Callable, Mapping
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Literal, NamedTuple

from tinydb import TinyDB

from omni_pilot.analysis_inputs import RETINOL_KEY
from omni_pilot.custom_foods import CustomFoods
from omni_pilot.enricher import UsdaRun, enrich_all_foods
from omni_pilot.food_db_merge import INGREDIENTS, MATCHES, lookup_texts, merge_food_db, read_entries
from omni_pilot.food_entries import is_usable_ingredient, text_of_kept_match, with_key_units
from omni_pilot.matcher import LoggedFoods, logged_macros_for_matching
from omni_pilot.translator import GeminiRun, resolve_and_sync_mappings
from omni_pilot_cloud import (
    FOOD_DB_KEY,
    FOOD_FILES,
    FUNCTION_NAME,
    GEMINI_KEY_PARAMETER,
    MAPPINGS_KEY,
    USDA_KEY_PARAMETER,
)
from omni_pilot_cloud.archiver import MAX_ATTEMPTS
from omni_pilot_cloud.errors import IngestError, WriteConflict
from omni_pilot_cloud.food_catalog import FoodFiles, read_food_files
from omni_pilot_cloud.indexer import reading
from omni_pilot_cloud.store import Store, StoredObject

# The metadata of both files when this function wrote them: its own mappings must not start it again.
WRITTEN_BY_US = {"written-by": FUNCTION_NAME}

# For all requests of one step. Lambda ends the function after 15 minutes, and what isn't saved by then is lost. New
# uploads wait meanwhile, because only one run goes at a time.
TIME_LIMIT_S = 5 * 60
# For the requests to Gemini, which come first: USDA must still have its turn, for the foods that have a lookup text. A
# request sent just before this limit can take almost 2 minutes more (GEMINI_ATTEMPTS).
TRANSLATING_LIMIT_S = 2 * 60

# Not from days whose export lacks a needed column: their macros would count as zero and lead to a wrong match.
_LOGGED = """
SELECT food_name, weight_is_placeholder, ifnull(total_weight_g, 0.0) AS total_weight_g,
    ifnull(calories_kcal, 0.0) AS calories_kcal, ifnull(protein_g, 0.0) AS protein_g, ifnull(fat_g, 0.0) AS fat_g,
    ifnull(carbs_g, 0.0) AS carbs_g
FROM food_log_entries JOIN food_log_days USING (date) JOIN macrofactor_exports USING (source_key)
WHERE food_log_complete ORDER BY date, position
"""


class Keys(NamedTuple):
    usda: str | None
    gemini: str | None


def usable_key(text: str) -> str | None:
    """Return the key without white space at both ends, or None when it can't be one.

    That is when it is empty, or has a space or a character that no request could send. `make set-api-keys` refuses
    the same ones.
    """
    key = text.strip()
    return key if re.fullmatch("[!-~]+", key) else None


class Lookups:
    """What the lookup step needs from outside: the keys, and the model that translates."""

    def __init__(self, ssm, gemini_model: str):
        self._ssm = ssm
        self.gemini_model = gemini_model

    def keys(self) -> Keys:
        """Read both keys from SSM, every time, so a new one works at once. One that is missing or unusable is None."""
        found = self._ssm.get_parameters(Names=[USDA_KEY_PARAMETER, GEMINI_KEY_PARAMETER], WithDecryption=True)
        usable = {parameter["Name"]: usable_key(parameter["Value"]) for parameter in found["Parameters"]}
        return Keys(usable.get(USDA_KEY_PARAMETER), usable.get(GEMINI_KEY_PARAMETER))


# What is wrong with a key that foods needed. unknown: no answer tells whether it works.
KeyTrouble = Literal["rejected", "missing", "unknown"]


class GoneRecipe(NamedTuple):
    """A recipe with a USDA ID that USDA doesn't have."""

    number: int  # its place in custom_foods.yaml, from 1
    name: str  # never for a log, an email or the status


class LookedUp(NamedTuple):
    failed: int  # lookups to try again, those that a stop kept from being sent included
    counts: dict[str, int]  # of what was saved and what else happened, without zeros
    stopped: str | None  # why USDA was asked nothing more, or "time" when only Gemini wasn't
    broken: str | None  # why the food files can't be used, safe to log
    saved: bool = False  # whether a food file was written, which can happen without anything to count
    # With a broken food file, the rest keeps its defaults.
    usda_key: KeyTrouble | None = None  # None: it works, or no food needed it
    gemini_key: KeyTrouble | None = None
    gone: tuple[GoneRecipe, ...] = ()  # in the file's order
    gone_unknown: bool = False  # whether an ingredient couldn't be asked for, so `gone` may lack a recipe


class _TimeLimit:
    """Asked before every request whether the time is up. After a yes, `reached` says that a request wasn't sent."""

    def __init__(self, seconds: int):
        self._end = monotonic() + seconds
        self.reached = False

    def __call__(self) -> bool:
        self.reached = monotonic() >= self._end
        return self.reached


class _Logged(NamedTuple):
    names: list[str]  # of all foods, in the order they are looked up
    macros: LoggedFoods


def look_up_foods(store: Store, keys: Keys, gemini_model: str) -> LookedUp:
    """Look up every logged food that needs it, and save the database and the mappings where they changed.

    What failed, or wasn't reached within TIME_LIMIT_S, is counted, not raised, together with what is known of the
    reasons. With a broken food file, nothing is looked up. Raises WriteConflict when S3's files changed during each of
    MAX_ATTEMPTS attempts, and IngestError without a usable Health Index.
    """
    translating_is_up = _TimeLimit(TRANSLATING_LIMIT_S)  # both limits are for all attempts together, like `usda`
    time_is_up = _TimeLimit(TIME_LIMIT_S)
    logged = _logged(store)
    settings = {"usda_api_key": keys.usda, "gemini_api_key": keys.gemini, "gemini_model": gemini_model}
    usda = UsdaRun(None if keys.usda else "no_key", time_is_up)  # for all attempts: once stopped, it stays stopped
    gemini = GeminiRun()
    counts: Counter[str] = Counter()
    kept: set[str | int] = set()
    base = mine = None  # the database as it was in S3 last, and with what was found since
    wrote = False

    def answer(untranslated: int = 0, broken: str | None = None) -> LookedUp:
        stopped = usda.stopped if usda.failed else None  # without a key, only when there was something to ask
        if stopped is None and untranslated and translating_is_up.reached:
            stopped = "time"
        happened = {**counts, "gone": len(usda.gone), "kept": len(kept)}
        return LookedUp(
            failed=len(usda.failed) + untranslated,
            counts={what: number for what, number in happened.items() if number},
            stopped=stopped,
            broken=broken,
            saved=wrote,
        )

    def causes(recipes: CustomFoods, untranslated: int) -> dict[str, object]:
        stored = read_entries(mine)[INGREDIENTS]
        return {
            "usda_key": _usda_key(usda),
            "gemini_key": _gemini_key(keys, gemini) if untranslated else None,
            "gone": tuple(GoneRecipe(number, recipe["name"])
                          for number, recipe in enumerate(recipes["recipes"].values(), start=1)
                          if any(ingredient["fdc_id"] in usda.gone for ingredient in recipe["ingredients"])),
            # A stored ingredient fails too when its retinol can't be filled in, but USDA has it
            "gone_unknown": any(isinstance(failed, int) and not is_usable_ingredient(stored.get(failed, {}))
                                for failed in usda.failed),
        }

    for _ in range(MAX_ATTEMPTS):
        usda.failed.clear()  # every attempt goes through all foods again
        found = {key: store.get(key) for key in FOOD_FILES}
        files = read_food_files({key: stored and stored.body for key, stored in found.items()})
        if files.error is not None:
            return answer(broken=files.error)
        theirs = found[FOOD_DB_KEY].body if found[FOOD_DB_KEY] else b"{}"
        start = theirs
        if mine is not None:
            start, lost = merge_food_db(base, mine, theirs, winner="theirs")
            kept.update(lost)
        mappings = found[MAPPINGS_KEY].body if found[MAPPINGS_KEY] else None
        base = theirs
        mine, new_mappings, untranslated = _run_app(start, mappings, files.recipes, logged, settings, usda,
                                                     gemini, translating_is_up)
        if untranslated:
            settings["gemini_api_key"] = None  # like USDA: what it didn't answer isn't asked again in this run
        try:
            saved = merge_food_db(theirs, mine, theirs, winner="theirs").body
            if saved != theirs:
                _put(store, FOOD_DB_KEY, saved, found)
                wrote = True
                counts.update(_changes(files, saved))
                base = mine = saved  # or it would be written again after a person takes it back
            if new_mappings != mappings:
                _put(store, MAPPINGS_KEY, new_mappings, found)
                wrote = True
        except WriteConflict:
            continue
        return answer(len(untranslated))._replace(**causes(files.recipes, len(untranslated)))
    raise WriteConflict("the food files in S3 kept changing")


def _usda_key(usda: UsdaRun) -> KeyTrouble | None:
    if not usda.failed:
        return None
    if usda.stopped in ("no_key", "key_refused"):
        return "missing" if usda.stopped == "no_key" else "rejected"
    return None if usda.key_accepted else "unknown"


def _gemini_key(keys: Keys, gemini: GeminiRun) -> KeyTrouble | None:
    """For a run with foods that have no lookup text."""
    if keys.gemini is None:
        return "missing"
    if gemini.key_refused:
        return "rejected"
    return None if gemini.key_accepted else "unknown"


def _logged(store: Store) -> _Logged:
    with reading(store) as connection:
        if connection is not None:
            connection.row_factory = sqlite3.Row
            entries = [dict(row) for row in connection.execute(_LOGGED)]
            return _Logged(sorted({entry["food_name"] for entry in entries}), logged_macros_for_matching(entries))
    raise IngestError("no foods can be looked up without a usable Health Index")


def _run_app(database: bytes, mappings: bytes | None, recipes: CustomFoods, logged: _Logged, settings: dict,
             usda: UsdaRun, gemini: GeminiRun,
             translating_is_up: Callable[[], bool]) -> tuple[bytes, bytes | None, set[str]]:
    """Run the app's loop on copies of the database and the mappings.

    Returns both as it left them, the mappings None when there are still none, and the foods without a lookup text.
    """
    with TemporaryDirectory() as folder:
        db_path, mappings_path = Path(folder) / FOOD_DB_KEY, Path(folder) / MAPPINGS_KEY
        db_path.write_bytes(database)
        if mappings is not None:
            mappings_path.write_bytes(mappings)
        without_recipe = [name for name in logged.names if name not in recipes["by_food"]]
        texts, untranslated = resolve_and_sync_mappings(without_recipe, str(db_path), str(mappings_path), settings,
                                                        translating_is_up, gemini)
        with TinyDB(db_path) as db:
            enrich_all_foods(logged.names, texts, logged.macros["per_100g"], db, settings["usda_api_key"], recipes,
                             logged.macros["weight_unknown"], usda)
        return db_path.read_bytes(), mappings_path.read_bytes() if mappings_path.exists() else None, untranslated


def _put(store: Store, key: str, body: bytes, found: Mapping[str, StoredObject | None]) -> None:
    """Write the file, unless S3 no longer has what was found."""
    stored = found[key]
    store.put(key, body, if_match=stored.etag if stored else None, if_absent=stored is None, metadata=WRITTEN_BY_US)


def _changes(before: FoodFiles, saved: bytes) -> Counter[str]:
    """What a saved database has that the food files didn't. A text that only the mappings had, or that an approved
    match gave its food back, is no translation, and a conversion of old units doesn't count."""
    new_texts = lookup_texts(saved).keys() - before.texts.keys()
    counts = Counter(translated=sum(text_of_kept_match(before.matches.get(food, {})) is None for food in new_texts))
    entries = read_entries(saved)
    for kind, old, new in (("matched", before.matches, entries[MATCHES]),
                           ("ingredients", before.ingredients, entries[INGREDIENTS])):
        for key, entry in new.items():
            old_entry = with_key_units(old.get(key, {}))
            if entry == old_entry:
                continue
            if entry.get("not_found"):
                counts["not_in_usda"] += 1
            elif _without_retinol(entry) == old_entry:
                counts["retinol"] += 1
            else:
                counts[kind] += 1
    return counts


def _without_retinol(entry: dict) -> dict:
    return {**entry, "per_100g": {key: value for key, value in entry["per_100g"].items() if key != RETINOL_KEY}}
