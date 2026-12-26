"""USDA FoodData Central enrichment with TinyDB caching."""
from __future__ import annotations

import logging
import math
import re
from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from datetime import date
from typing import Any, Literal, TypedDict

import requests
from tinydb import Query, TinyDB
from tinydb.operations import delete
from tinydb.queries import QueryLike
from tinydb.table import Table

from omni_pilot import matcher
from omni_pilot.analysis_inputs import (
    RETINOL_KEY,
    EnrichmentResult,
    LowConfidenceMatch,
    UsdaFood,
    custom_food_match,
    recipe_macros,
)
from omni_pilot.analysis_inputs import CustomFoodMatch as CustomFoodMatch
from omni_pilot.analysis_inputs import RecipePart as RecipePart
from omni_pilot.custom_foods import CustomFoods, Recipe, no_custom_foods
from omni_pilot.food_db_merge import PERSON_MARKS
from omni_pilot.food_entries import (
    MACROS,
    is_kept,
    is_storable_text,
    is_usable_ingredient,
    is_usable_match,
    needs_no_lookup_text,
)
from omni_pilot.matcher import Candidate, LoggedMacros, LoggedTotals, UsdaMacros

logger = logging.getLogger(__name__)

# Bump whenever the candidate-picking logic changes in a way that should
# re-pick cached foods: entries stamped with an older version are re-matched.
MATCH_VERSION = 1
# Days a "not in USDA" answer is reused before the food is searched again,
# in case USDA has added it since.
NOT_FOUND_TTL_DAYS = 30
SEARCH_PAGE_SIZE = 25
# USDA's search endpoint rejects "/" and intermittently rejects brackets (HTTP 400).
_UNSAFE_QUERY_CHARS = re.compile(r"[()\[\]{}/\\]")


class FoodMatch(TypedDict):
    per_100g: dict[str, float | None]
    usda_name: str
    confidence: str  # "good" | "weak" | "no_macros" | "unverified"
    macro_distance: float | None
    usda_macros: UsdaMacros | None  # None for a legacy entry stored without them


# Why get_food_match has no match: USDA answered and has no such food
# ("not_in_usda", cached), or USDA could not be asked ("lookup_failed", never cached).
LookupMiss = Literal["not_in_usda", "lookup_failed"]


# Maps our internal nutrient keys to USDA nutrient numbers.
# Numbers verified against USDA FoodData Central SR Legacy dataset.
USDA_NUTRIENT_MAP: dict[str, str] = {
    # Vitamins
    "vitamin_a_mcg": "320",       # Vitamin A, RAE
    "vitamin_c_mg": "401",        # Vitamin C, total ascorbic acid
    "vitamin_d_mcg": "328",       # Vitamin D (D2 + D3)
    "vitamin_e_mg": "323",        # Vitamin E (alpha-tocopherol)
    "vitamin_k_mcg": "430",       # Vitamin K (phylloquinone)
    "b1_thiamine_mg": "404",      # Thiamin
    "b2_riboflavin_mg": "405",    # Riboflavin
    "b3_niacin_mg": "406",        # Niacin
    "b5_pantothenic_acid_mg": "410",  # Pantothenic acid
    "b6_pyridoxine_mg": "415",    # Vitamin B-6
    "b12_cobalamin_mcg": "418",   # Vitamin B-12
    "folate_mcg": "417",          # Folate, total
    # Minerals
    "calcium_mg": "301",          # Calcium, Ca
    "iron_mg": "303",             # Iron, Fe
    "zinc_mg": "309",             # Zinc, Zn
    "magnesium_mg": "304",        # Magnesium, Mg
    "manganese_mg": "315",        # Manganese, Mn
    "phosphorus_mg": "305",       # Phosphorus, P
    "potassium_mg": "306",        # Potassium, K
    "selenium_mcg": "317",        # Selenium, Se
    "copper_mg": "312",           # Copper, Cu
    "sodium_mg": "307",           # Sodium, Na
    # Other
    "fiber_g": "291",             # Fiber, total dietary
    "choline_mg": "421",          # Choline, total
    "omega3_ala_g": "619",        # PUFA 18:3 (ALA)
    "omega3_epa_mg": "629",       # PUFA 20:5 n-3 (EPA) — in g from USDA
    "omega3_dha_mg": "621",       # PUFA 22:6 n-3 (DHA) — in g from USDA
    # Amino acids (per 100g, in grams)
    "histidine_g": "512",         # Histidine
    "isoleucine_g": "503",        # Isoleucine
    "leucine_g": "504",           # Leucine
    "lysine_g": "505",            # Lysine
    "methionine_g": "506",        # Methionine
    "cysteine_g": "507",          # Cystine
    "phenylalanine_g": "508",     # Phenylalanine
    "tyrosine_g": "509",          # Tyrosine
    "threonine_g": "502",         # Threonine
    "tryptophan_g": "501",        # Tryptophan
    "valine_g": "510",            # Valine
    # Not a reference nutrient: only the analyzer reads it, to tell retinol (the
    # part of vitamin A a vitamin A upper limit covers) from carotenoids.
    "retinol_mcg": "319",         # Retinol
}

# Reverse map: USDA number -> our key
_USDA_NUMBER_TO_KEY = {v: k for k, v in USDA_NUTRIENT_MAP.items()}

# (connect, read) seconds. The connect timeout applies to each address the host
# resolves to, tried in turn, so it is kept short: an unreachable network then
# fails in seconds instead of minutes.
USDA_TIMEOUT = (5, 30)
# One session for every USDA request, so a run reuses one connection instead of
# opening (and TLS-handshaking) a new one per request.
_SESSION = requests.Session()

USDA_SEARCH_URL = "https://api.nal.usda.gov/fdc/v1/foods/search"
USDA_FOOD_URL = "https://api.nal.usda.gov/fdc/v1/food/{fdc_id}"
USDA_FOODS_URL = "https://api.nal.usda.gov/fdc/v1/foods"
USDA_GROUP = 20  # IDs per request; USDA takes no more
# Ingredients of custom foods, keyed by FDC ID. An ID always names the same
# food, so entries here don't expire. One changes only when a missing value is
# filled in (retinol, `fill_retinol`) or when it is damaged and fetched again;
# the food it names never changes.
USDA_FOODS_TABLE = "usda_foods"


def clean_query(query: str) -> str:
    """Strip characters USDA's search endpoint rejects, collapsing whitespace."""
    return " ".join(_UNSAFE_QUERY_CHARS.sub(" ", query).split())


# Why a run sends USDA nothing more
Stop = Literal["no_key", "key_refused", "rate_limited", "failures", "time"]
# What came of one request: USDA answered it, was not there for it (counts towards
# the failures in a row), or it was turned down or never sent.
Outcome = Literal["answered", "unavailable", "refused"]
USDA_FAILURES_IN_A_ROW = 3


class UsdaRun:
    """The USDA requests of one run: which lookups failed, and whether to ask any further.

    Without a stop, an outage would cost every food its own timeout, and a used-up
    limit or a refused key would be asked in vain for each. Nothing starts a
    stopped run again. `failed` holds the food names and USDA IDs whose last lookup
    failed, `gone` the IDs USDA doesn't have. `key_accepted` says that an answer
    showed the key works, and stays when the key is refused later in the run.
    `time_is_up` is asked before every request; by default a run has all the time
    it needs.
    """

    def __init__(self, stopped: Stop | None = None, time_is_up: Callable[[], bool] = lambda: False):
        self.stopped = stopped
        self.time_is_up = time_is_up
        self.failed: set[str | int] = set()
        self.gone: set[int] = set()
        self.key_accepted = False
        self._failures_in_a_row = 0
        self._outcomes: set[Outcome] = set()

    @contextmanager
    def lookup(self, *labels: str | int) -> Iterator[None]:
        """One food or one group of ingredients, however many requests it takes.

        It failed when any of its requests did, even if the food has a match. A
        lookup without a request changes nothing about the failures in a row, and
        neither does one USDA only refused: three bad lookup texts would otherwise
        block all foods after them.
        """
        self._outcomes.clear()
        yield
        if self._outcomes <= {"answered"}:
            self.failed.difference_update(labels)
        else:
            self.failed.update(labels)
        if "unavailable" in self._outcomes:
            self._failures_in_a_row += 1
            if self._failures_in_a_row >= USDA_FAILURES_IN_A_ROW and self.stopped is None:
                self.stopped = "failures"
        elif self._outcomes == {"answered"}:
            self._failures_in_a_row = 0

    def note(self, outcome: Outcome) -> None:
        """Add what came of a request to the lookup it belongs to."""
        self._outcomes.add(outcome)


def _ask_usda(
    send: Callable[..., requests.Response], url: str, api_key: str, run: UsdaRun | None = None, **question: dict,
) -> requests.Response:
    """Send USDA a request, unless the run has stopped, and tell the run what came of it.

    `send` is `_SESSION.get` with `params` as the question, or `_SESSION.post` with `json`.
    A rate limit (429) is not tried again: USDA counts per hour. The key goes in a
    header, not the query string: requests includes the URL in its error messages,
    which are logged. The errors for a character that can't be sent hold the lookup
    text or the key too, so they never leave here.
    """
    run = run or UsdaRun()
    if run.stopped is None and run.time_is_up():
        run.stopped = "time"
    if run.stopped is not None:
        run.note("refused")
        raise requests.RequestException(f"not sent, the run has stopped ({run.stopped})")
    resp = None
    try:
        resp = send(url, headers={"X-Api-Key": api_key}, timeout=USDA_TIMEOUT, **question)
    except (UnicodeError, requests.exceptions.InvalidHeader):  # raised again below, without it as the context
        run.note("refused")
    except requests.RequestException:
        run.note("unavailable")
        raise
    if resp is None:
        raise requests.RequestException("not sent, the request has a character that can't be sent")
    status = resp.status_code
    if status < 500 and status not in (401, 403, 429):
        run.key_accepted = True
    # Asked for foods by their IDs, a 404 says that USDA doesn't have them
    if status < 400 or (status == 404 and url != USDA_SEARCH_URL):
        run.note("answered")
    elif status >= 500:
        run.note("unavailable")
    else:
        run.note("refused")
        if status == 429:
            run.stopped = "rate_limited"
        elif status in (401, 403):
            run.stopped = "key_refused"
    return resp


def _usda_json(resp: requests.Response, is_usable: Callable[[Any], bool], run: UsdaRun | None = None) -> Any:
    """The JSON of a successful answer. One that is no JSON, or not what was asked for, counts as no answer."""
    try:
        answer = resp.json()
    except ValueError:  # no JSON, or a number too long to read
        answer = None
    if not is_usable(answer):
        if run is not None:
            run.note("unavailable")
        raise requests.RequestException("the answer can't be read")
    return answer


def _is_amount(value: Any) -> bool:
    """Whether a nutrient's value can be used: a number, also as text, or None for "not measured"."""
    if value is None or isinstance(value, bool):
        return value is None
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _is_food(raw: Any, amount_field: str) -> bool:
    """Whether every field we read of a food has a usable type; any other would stop the whole run later."""
    if not isinstance(raw, dict):
        return False
    fdc_id, nutrients = raw.get("fdcId"), raw.get("foodNutrients", [])
    return (
        isinstance(fdc_id, int) and not isinstance(fdc_id, bool)
        and all(is_storable_text(raw.get(field, "")) for field in ("description", "dataType"))
        and isinstance(nutrients, list)
        and all(isinstance(n, dict) and _is_amount(n.get(amount_field)) for n in nutrients)
    )


def _is_search_result(raw: Any) -> bool:
    """Without a list of foods it is no "nothing found", which would be kept for NOT_FOUND_TTL_DAYS."""
    foods = raw.get("foods") if isinstance(raw, dict) else None
    return isinstance(foods, list) and all(_is_food(food, "value") for food in foods)


def _is_abridged_food(raw: Any) -> bool:
    """Whether this is a food as `/food/{id}` and `/foods` give it.

    It needs its nutrients, because an ingredient stored without them is never fetched again.
    """
    return _is_food(raw, "amount") and "foodNutrients" in raw


def search_usda(query: str, api_key: str, run: UsdaRun | None = None) -> list[dict] | None:
    """Search USDA FoodData Central (SR Legacy and Foundation datasets).

    Returns up to SEARCH_PAGE_SIZE foods in USDA's ranking order, an empty
    list when there are no results (including an empty query after
    cleaning), or None when the request fails or its answer can't be read.
    None is kept distinct from [] so a caller can tell "nothing more to find"
    from "couldn't ask".
    """
    cleaned = clean_query(query)
    if not cleaned:
        logger.warning("Empty USDA query after cleaning: '%s'", query)
        return []

    params = {
        "query": cleaned,
        "dataType": "SR Legacy,Foundation",
        "pageSize": SEARCH_PAGE_SIZE,
    }

    try:
        resp = _ask_usda(_SESSION.get, USDA_SEARCH_URL, api_key, run, params=params)
        resp.raise_for_status()
        foods = _usda_json(resp, _is_search_result, run)["foods"]
    except requests.RequestException as e:
        logger.error("USDA API request failed for '%s': %s", cleaned, e)
        return None

    if not foods:
        logger.warning("No USDA results for query: '%s'", cleaned)
    return foods


def _nutrient_value(usda_food: dict, number: str) -> float | None:
    for fn in usda_food.get("foodNutrients", []):
        if str(fn.get("nutrientNumber", "")) == number and fn.get("value") is not None:
            return float(fn["value"])
    return None


def get_food_candidates(query: str, api_key: str, run: UsdaRun | None = None) -> tuple[list[Candidate], bool]:
    """Collect USDA candidates for a query, ranked, without duplicates.

    Hits for the query itself come first, then hits for its head words alone
    (e.g. "chickpea"), which surface forms the full query ranks out of view.

    Also returns whether the set is complete: False when any search failed
    outright (as opposed to running and finding nothing). A pick made from an
    incomplete set should not be trusted as final, and no candidates from an
    incomplete set mean USDA could not be asked, not that it has no such food.
    """
    hits = search_usda(query, api_key, run)
    if hits is None:
        return [], False
    if not hits:
        return [], True
    head, _ = matcher.head_words(query)
    head_query = " ".join(head)
    complete = True
    if head_query and head_query != clean_query(query).lower():
        head_hits = search_usda(head_query, api_key, run)
        if head_hits is None:
            complete = False
        else:
            hits = hits + head_hits

    candidates: list[Candidate] = []
    seen_ids: set = set()
    for hit in hits:
        fdc_id = hit.get("fdcId")
        if fdc_id in seen_ids:
            continue
        seen_ids.add(fdc_id)
        candidates.append(Candidate(
            fdc_id=fdc_id,
            description=hit.get("description", ""),
            data_type=hit.get("dataType", ""),
            rank=len(candidates),
            protein_g=_nutrient_value(hit, "203"),
            fat_g=_nutrient_value(hit, "204"),
            carbs_g=_nutrient_value(hit, "205"),
            fiber_g=_nutrient_value(hit, "291"),
            raw=hit,
        ))
    return candidates, complete


def extract_micros_from_usda(usda_food: dict) -> dict[str, float | None]:
    """Extract per-100g micro values from a USDA food response.

    Returns a dict mapping our nutrient keys to values.
    Missing nutrients are set to None.
    """
    # Build lookup: USDA number -> amount
    nutrient_lookup: dict[str, float] = {}
    for fn in usda_food.get("foodNutrients", []):
        number = str(fn.get("nutrientNumber", ""))
        value = fn.get("value")
        if number and value is not None:
            nutrient_lookup[number] = float(value)

    # Map to our keys
    result: dict[str, float | None] = {}
    for our_key, usda_number in USDA_NUTRIENT_MAP.items():
        result[our_key] = nutrient_lookup.get(usda_number)

    return result


def _usda_macros(usda_food: dict) -> UsdaMacros:
    return UsdaMacros(
        protein_g=_nutrient_value(usda_food, "203"),
        fat_g=_nutrient_value(usda_food, "204"),
        carbs_g=_nutrient_value(usda_food, "205"),
        fiber_g=_nutrient_value(usda_food, "291"),
    )


FetchMiss = Literal["gone", "rate_limited", "failed"]


def _in_search_shape(food: dict) -> dict:
    """An abridged food in the form of a search hit, so the search-hit helpers read it unchanged.

    The abridged form names nutrients "number"/"amount", the search
    "nutrientNumber"/"value".
    """
    return {
        "fdcId": food["fdcId"],
        "description": food.get("description", ""),
        "dataType": food.get("dataType", ""),
        "foodNutrients": [
            {"nutrientNumber": str(n.get("number", "")), "value": n.get("amount")}
            for n in food["foodNutrients"]
        ],
    }


def fetch_usda_food_or_miss(fdc_id: int, api_key: str, run: UsdaRun | None = None) -> dict | FetchMiss:
    """Fetch one USDA food by its FoodData Central ID, or say why it could not be had.

    The food has the form of a search hit. A miss is "gone" (404: USDA has no
    food with this ID), "rate_limited" (429) or "failed" (any other error, an
    answer that can't be read, or a stopped `run`).
    """
    params = {"format": "abridged"}
    try:
        resp = _ask_usda(_SESSION.get, USDA_FOOD_URL.format(fdc_id=fdc_id), api_key, run, params=params)
        if resp.status_code == 404:
            return "gone"
        if resp.status_code == 429:
            logger.error("USDA request for FDC ID %s hit the rate limit", fdc_id)
            return "rate_limited"
        resp.raise_for_status()
        food = _usda_json(resp, lambda raw: _is_abridged_food(raw) and raw["fdcId"] == fdc_id, run)
    except requests.RequestException as e:
        logger.error("USDA request failed for FDC ID %s: %s", fdc_id, e)
        return "failed"
    return _in_search_shape(food)


def fetch_usda_food(fdc_id: int, api_key: str, run: UsdaRun | None = None) -> dict | None:
    """Fetch one USDA food by ID; None on any failure.

    A 404 means the ID itself is wrong, which goes into the run's `gone`.
    """
    food = fetch_usda_food_or_miss(fdc_id, api_key, run)
    if food == "gone":
        logger.error("USDA has no food with FDC ID %s — check custom_foods.yaml", fdc_id)
        if run is not None:
            run.gone.add(fdc_id)
    return food if isinstance(food, dict) else None


def _fetch_group(fdc_ids: list[int], api_key: str, run: UsdaRun) -> list[dict] | None:
    """The usable foods USDA gives for up to USDA_GROUP IDs, in the form of search hits; None when the request failed.

    A group that USDA refuses has none, because a single mistyped ID can be the reason. Neither has one whose IDs USDA
    doesn't know at all: its answer is {} then, not an empty list.
    """
    try:
        resp = _ask_usda(
            _SESSION.post, USDA_FOODS_URL, api_key, run, json={"fdcIds": fdc_ids, "format": "abridged"},
        )
        if 400 <= resp.status_code < 500 and run.stopped is None:
            logger.warning("USDA gave no foods for a group of FDC IDs (%s), asking for each alone", resp.status_code)
            return []
        resp.raise_for_status()
        foods = _usda_json(resp, lambda raw: isinstance(raw, list) or raw == {}, run)
    except requests.RequestException as e:
        logger.error("USDA request failed for FDC IDs %s: %s", ", ".join(map(str, fdc_ids)), e)
        return None
    return [_in_search_shape(food) for food in foods if _is_abridged_food(food)]


def fetch_missing_ingredients(custom_foods: CustomFoods, db: TinyDB, api_key: str, run: UsdaRun) -> None:
    """Store every ingredient of every recipe that the `usda_foods` table lacks or has damaged.

    An ID without a usable food in its group's answer is asked for alone: one
    bad ID must not block the others, and only then does a 404 say that USDA
    doesn't have it. One it doesn't have isn't asked for again in this run. A
    failed request stores nothing, so the next run retries it.
    """
    table = db.table(USDA_FOODS_TABLE)
    stored = [entry.get("fdc_id") for entry in table.all() if is_usable_ingredient(entry)]
    recipes = custom_foods["recipes"].values()
    wanted = {ingredient["fdc_id"] for recipe in recipes for ingredient in recipe["ingredients"]}
    missing = sorted(fdc_id for fdc_id in wanted - run.gone if fdc_id not in stored)
    for start in range(0, len(missing), USDA_GROUP):
        group = missing[start:start + USDA_GROUP]
        with run.lookup(*group):
            foods = _fetch_group(group, api_key, run)
        if foods is None:
            continue
        found = {food["fdcId"]: food for food in foods}
        for fdc_id in group:
            food = found.get(fdc_id)
            if food is None:
                with run.lookup(fdc_id):
                    food = fetch_usda_food(fdc_id, api_key, run)
            if food is not None:
                _store_ingredient(table, food)


def _store_ingredient(table: Table, food: dict) -> None:
    ingredient = UsdaFood(
        fdc_id=food["fdcId"],
        usda_name=food["description"],
        usda_dataset=food["dataType"],
        per_100g=extract_micros_from_usda(food),
        usda_macros=_usda_macros(food),
    )
    table.upsert({**ingredient, "last_updated": str(date.today())}, Query().fdc_id == food["fdcId"])


def fill_retinol(
    table: Table | TinyDB,
    cond: QueryLike,
    per_100g: dict,
    fdc_id: int | None,
    api_key: str,
    label: str,
    run: UsdaRun | None = None,
) -> tuple[dict, FetchMiss | None]:
    """Add retinol to a cached profile written before it was stored.

    A profile without the `retinol_mcg` key (not one with a None value, which
    says USDA has no figure) is extended from the food's USDA ID, without
    re-matching, and written back to the entries `cond` selects in `table`:
    only `per_100g`, since `upsert` merges top-level fields only. A 404 stores
    None, so a gone ID is not fetched again every run; any other miss writes
    nothing, leaving the key absent for the next run. Returns the profile to use
    and the miss, if any. An entry without a USDA ID is left as it is.
    """
    if RETINOL_KEY in per_100g or fdc_id is None:
        return per_100g, None
    raw = fetch_usda_food_or_miss(fdc_id, api_key, run)
    return _write_retinol(table, cond, per_100g, fdc_id, raw, label)


def _write_retinol(
    table: Table | TinyDB,
    cond: QueryLike,
    per_100g: dict,
    fdc_id: int,
    raw: dict | FetchMiss,
    label: str,
) -> tuple[dict, FetchMiss | None]:
    """Write the outcome of a retinol fetch back: the one place that rule lives.

    `raw` is what `fetch_usda_food_or_miss` returned for `fdc_id`. A food stores
    its retinol, a "gone" ID stores None, any other miss writes nothing.
    """
    if raw == "gone":
        logger.warning("Retinol for '%s' not filled: its USDA ID %s no longer exists", label, fdc_id)
        retinol = None
    elif isinstance(raw, dict):
        retinol = extract_micros_from_usda(raw)[RETINOL_KEY]
    else:
        logger.warning("Retinol for '%s' not filled (USDA lookup %s); retrying next run", label, raw)
        return per_100g, raw
    extended = {**per_100g, RETINOL_KEY: retinol}
    table.update({"per_100g": extended}, cond)
    return extended, ("gone" if raw == "gone" else None)


class BackfillReport(TypedDict):
    filled: int
    no_usda_id: list[str]
    failed: list[str]
    gone: list[str]
    rate_limited: bool
    stopped_after_failures: bool


BACKFILL_MAX_CONSECUTIVE_FAILURES = 5
BACKFILL_PROGRESS_EVERY = 25


def backfill_retinol(
    db: TinyDB, api_key: str, progress: Callable[[int, int], None] | None = None
) -> BackfillReport:
    """Fill retinol into every cached profile that lacks it, fetching each USDA ID once.

    Covers the matches of the main table (not-found records have no profile and
    are skipped) and then the `usda_foods` entries. An ID shared by several
    entries is fetched once and written to each. After a rate-limit answer, or
    `BACKFILL_MAX_CONSECUTIVE_FAILURES` failed fetches in a row, nothing more is
    fetched (the entries not reached are left without the key, not listed as
    failed); what was filled stays written. `progress(done, total)` is called
    after every `BACKFILL_PROGRESS_EVERY` fetches, `total` being the distinct
    IDs to fetch.
    """
    report = BackfillReport(
        filled=0, no_usda_id=[], failed=[], gone=[], rate_limited=False, stopped_after_failures=False
    )
    fetched: dict[int, dict | FetchMiss] = {}
    sources: list[tuple[Table | TinyDB, list[dict]]] = [
        (db, db.all()),
        (db.table(USDA_FOODS_TABLE), db.table(USDA_FOODS_TABLE).all()),
    ]
    total = len({
        e["usda_fdc_id"] if table is db else e["fdc_id"]
        for table, entries in sources
        for e in entries
        if isinstance(e.get("per_100g"), dict)
        and RETINOL_KEY not in e["per_100g"]
        and (e.get("usda_fdc_id") if table is db else e["fdc_id"]) is not None
    })
    failures_in_a_row = 0
    for table, entries in sources:
        for entry in entries:
            per_100g = entry.get("per_100g")
            if not isinstance(per_100g, dict) or RETINOL_KEY in per_100g:
                continue
            if table is db:
                label, fdc_id = entry["original_name"], entry.get("usda_fdc_id")
                cond = Query().original_name == label
            else:
                label, fdc_id = f"FDC {entry['fdc_id']}", entry["fdc_id"]
                cond = Query().fdc_id == fdc_id
            if fdc_id is None:
                report["no_usda_id"].append(label)
                continue
            if fdc_id not in fetched:
                if report["rate_limited"] or report["stopped_after_failures"]:
                    continue
                fetched[fdc_id] = fetch_usda_food_or_miss(fdc_id, api_key)
                if progress is not None and len(fetched) % BACKFILL_PROGRESS_EVERY == 0:
                    progress(len(fetched), total)
                if fetched[fdc_id] == "failed":
                    failures_in_a_row += 1
                    if failures_in_a_row >= BACKFILL_MAX_CONSECUTIVE_FAILURES:
                        report["stopped_after_failures"] = True
                elif fetched[fdc_id] != "rate_limited":
                    failures_in_a_row = 0
            raw = fetched[fdc_id]
            if raw == "rate_limited":
                report["rate_limited"] = True
                continue
            _, miss = _write_retinol(table, cond, per_100g, fdc_id, raw, label)
            if miss == "gone":
                report["gone"].append(label)
            elif miss is not None:
                report["failed"].append(label)
            else:
                report["filled"] += 1
    return report


def _stored_ingredient(fdc_id: int, db: TinyDB, api_key: str, run: UsdaRun) -> UsdaFood | None:
    """An ingredient from the `usda_foods` table; None when it isn't there or is damaged.

    One written before retinol was stored gets it filled in (`fill_retinol`),
    as a lookup of its own.
    """
    table = db.table(USDA_FOODS_TABLE)
    cond = Query().fdc_id == fdc_id
    entry = next(filter(is_usable_ingredient, table.search(cond)), None)
    if entry is None:
        return None
    with run.lookup(fdc_id):
        per_100g, _ = fill_retinol(table, cond, entry["per_100g"], fdc_id, api_key, f"FDC {fdc_id}", run)
    return UsdaFood(
        fdc_id=fdc_id,
        usda_name=entry.get("usda_name") or "",
        usda_dataset=entry.get("usda_dataset") or "",
        per_100g=per_100g,
        usda_macros=entry["usda_macros"],
    )


def _is_current(entry: dict) -> bool:
    """Whether a cache entry's match_version is at least the current one.

    ">=", not "==": a device running older code must not re-pick an entry a
    newer device already stamped (and vice versa after the next version
    bump), or the two would keep rewriting each other's matches forever.
    What is no number counts as an old version.
    """
    version = entry.get("match_version")
    return isinstance(version, (int, float)) and version >= MATCH_VERSION


def _is_fresh_not_found(entry: dict) -> bool:
    """Whether a not-found record can still be trusted without asking USDA again."""
    try:
        checked = date.fromisoformat(entry["last_updated"])
    except (KeyError, TypeError, ValueError):
        return False
    return _is_current(entry) and (date.today() - checked).days < NOT_FOUND_TTL_DAYS


def _match_from_entry(entry: dict, confidence: str | None = None) -> FoodMatch:
    """A usable cache entry as a match. A single macro it lacks has no value, because matcher.py reads all of them."""
    macros = entry.get("usda_macros")
    return FoodMatch(
        per_100g=entry["per_100g"],
        usda_name=entry.get("usda_name") or "",
        confidence=confidence or entry.get("confidence") or "",
        macro_distance=entry.get("macro_distance"),
        usda_macros=None if macros is None else UsdaMacros(**{key: macros.get(key) for key in MACROS}),
    )


def _with_retinol(
    entry: dict, db: TinyDB, food_name: str, api_key: str, confidence: str | None = None,
    run: UsdaRun | None = None,
) -> FoodMatch:
    """The cached match, with retinol filled into an entry written without it.

    A failed fill leaves the entry as it was: the food is still used, with its
    retinol counted as zero for the run.
    """
    per_100g, _ = fill_retinol(
        db, Query().original_name == food_name, entry["per_100g"],
        entry.get("usda_fdc_id"), api_key, food_name, run,
    )
    return _match_from_entry({**entry, "per_100g": per_100g}, confidence)


def _matched_by(weight_is_placeholder: bool) -> str:
    """How a pick is made: by proportions when the logged weight is a placeholder."""
    return "proportions" if weight_is_placeholder else "per_100g"


def _cached_entry(food_name: str, db: TinyDB) -> dict | None:
    cached = db.search(Query().original_name == food_name)
    return cached[0] if cached else None


def _is_reused(entry: dict, matched_by: str) -> bool:
    """Whether a cache entry for the food's current lookup text answers without asking USDA.

    `matched_by` is how this run would pick a match. An entry without the field
    predates it and was made by per-100 g figures.
    """
    if entry.get("not_found"):
        return _is_fresh_not_found(entry)
    if not is_usable_match(entry):
        return False
    return is_kept(entry) or (_is_current(entry) and entry.get("matched_by", "per_100g") == matched_by)


def _write_entry(db: TinyDB, entry: dict, old: dict | None) -> None:
    """Write a food's cache entry over the `old` one, if any.

    A usable match is updated in place, which keeps the fields the app doesn't
    write. Its `match_version` goes when the new pick has none, or that pick
    would count as final. Of a not-found record or a damaged match only the
    marks of a person or the daily review stay: a leftover `not_found` or
    damaged field would count for the new entry too, and a lost mark would read
    as a person's edit when `push` merges.
    """
    cond = Query().original_name == entry["original_name"]
    if old is not None and (old.get("not_found") or not is_usable_match(old)):
        db.remove(cond)
        entry = {**{mark: old[mark] for mark in PERSON_MARKS if mark in old}, **entry}
    elif old is not None and "match_version" in old and "match_version" not in entry:
        db.update(delete("match_version"), cond)
    db.upsert(entry, cond)


def get_food_match(
    food_name: str,
    usda_query: str,
    logged: LoggedMacros | None,
    db: TinyDB,
    api_key: str,
    totals: LoggedTotals | None = None,
    run: UsdaRun | None = None,
) -> FoodMatch | LookupMiss:
    """Get the USDA match and per-100g micro profile for a food.

    A cache entry is reused only when both its query is current and its
    match_version is at least the current one (see `_is_current`). An entry
    picked by older matching logic is re-picked, but kept (as "unverified")
    if the re-pick fails, so a network hiccup never turns a known food into
    an unresolved one. An approved match is never re-picked while its query
    is current. A damaged match counts as none.

    A search that ran and found nothing is cached as a not-found record
    (`not_found: True`, no profile) and answered from the cache for
    NOT_FOUND_TTL_DAYS. A failed request caches nothing, so it is retried
    next run. Without a match, returns "not_in_usda" or "lookup_failed".

    A pick made from an incomplete candidate set (the head-word search
    failed) is cached but left without `match_version`, so it is treated as
    outdated and retried on the next run instead of being trusted as final.

    With `totals` (the food's logged weight is a placeholder) candidates are
    scored by proportions. Each pick records how it was made (`matched_by`),
    and an entry made the other way is re-picked like an outdated one: a food
    whose weight was fixed in MacroFactor must not keep a proportions pick.
    """
    matched_by = _matched_by(totals is not None)
    old = _cached_entry(food_name, db)
    if old is not None and old.get("usda_query") != usda_query:
        # Mapping changed: the old entry describes a different query
        logger.info("Mapping changed for '%s', refetching...", food_name)
        db.remove(Query().original_name == food_name)
        old = None
    was_not_found = old is not None and bool(old.get("not_found"))
    if old is not None and _is_reused(old, matched_by):
        return "not_in_usda" if was_not_found else _with_retinol(old, db, food_name, api_key, run=run)

    candidates, complete = get_food_candidates(usda_query, api_key, run)
    pick = matcher.pick_best(candidates, usda_query, logged, totals)
    if pick is None:
        if old is not None and not was_not_found and is_usable_match(old):
            logger.warning("Re-matching '%s' failed; keeping its previous USDA match", food_name)
            return _with_retinol(old, db, food_name, api_key, confidence="unverified", run=run)
        if not complete:
            # USDA could not be asked; an expired not-found record is still its last answer
            return "not_in_usda" if was_not_found else "lookup_failed"
        _write_entry(db, {
            "original_name": food_name,
            "usda_query": usda_query,
            "not_found": True,
            "match_version": MATCH_VERSION,
            "last_updated": str(date.today()),
        }, old)
        return "not_in_usda"

    candidate = pick["candidate"]
    micros = extract_micros_from_usda(candidate["raw"])
    usda_macros = UsdaMacros(
        protein_g=candidate["protein_g"],
        fat_g=candidate["fat_g"],
        carbs_g=candidate["carbs_g"],
        fiber_g=candidate["fiber_g"],
    )
    entry_to_cache = {
        "original_name": food_name,
        "usda_query": usda_query,
        "usda_name": candidate["description"],
        "usda_fdc_id": candidate["fdc_id"],
        "usda_dataset": candidate["data_type"],
        "per_100g": micros,
        "confidence": pick["confidence"],
        "macro_distance": pick["macro_distance"],
        "usda_macros": usda_macros,
        # Always written: upsert merges, so a stale value would otherwise survive.
        "matched_by": matched_by,
        "last_updated": str(date.today()),
    }
    if complete:
        entry_to_cache["match_version"] = MATCH_VERSION
    else:
        logger.warning(
            "Caching an unstamped pick for '%s': the candidate set was incomplete", food_name
        )
    _write_entry(db, entry_to_cache, old)

    return FoodMatch(
        per_100g=micros,
        usda_name=candidate["description"],
        confidence=pick["confidence"],
        macro_distance=pick["macro_distance"],
        usda_macros=usda_macros,
    )


def count_outdated_matches(
    food_names: list[str], mappings: dict[str, str], db: TinyDB, weight_unknown: Collection[str] = frozenset(),
) -> int:
    """Count cached foods whose query is current but which get_food_match will look up again.

    `weight_unknown` holds the foods matched by proportions. A food without a
    lookup text is never looked up, so it doesn't count.
    """
    outdated = 0
    for food_name in food_names:
        query = mappings.get(food_name)
        if not query or query == "skip":
            continue
        entry = _cached_entry(food_name, db)
        if entry is not None and entry.get("usda_query") == query:
            outdated += not _is_reused(entry, _matched_by(food_name in weight_unknown))
    return outdated


def _usda_query(food_name: str, mappings: Mapping[str, str], db: TinyDB) -> str | None:
    """What to look the food up by; None without a lookup text.

    Its own name would find nothing, or a wrong food. It only names the match
    that stays because it was found by it and then approved.
    """
    query = mappings.get(food_name)
    if query:
        return query
    entry = _cached_entry(food_name, db)
    return food_name if entry is not None and needs_no_lookup_text(entry) else None


def _recipe_ingredients(
    recipe: Recipe, db: TinyDB, api_key: str, read: dict[int, UsdaFood | None], run: UsdaRun,
) -> list[tuple[float, UsdaFood]] | None:
    """Each ingredient's share and USDA food, or None if any is unavailable.

    `read` keeps the ingredients for the foods after this one, so retinol that
    couldn't be filled in isn't asked for again.
    """
    ingredients = []
    for ingredient in recipe["ingredients"]:
        fdc_id = ingredient["fdc_id"]
        if fdc_id not in read:
            read[fdc_id] = _stored_ingredient(fdc_id, db, api_key, run)
        food = read[fdc_id]
        if food is None:
            logger.error("Recipe '%s': USDA food %s is unavailable", recipe["name"], fdc_id)
            return None
        ingredients.append((ingredient["share"], food))
    return ingredients


def enrich_all_foods(
    food_names: list[str],
    mappings: dict[str, str],
    logged_macros: dict[str, LoggedMacros],
    db: TinyDB,
    api_key: str,
    custom_foods: CustomFoods | None = None,
    weight_unknown: dict[str, LoggedTotals] | None = None,
    run: UsdaRun | None = None,
) -> EnrichmentResult:
    """Enrich all foods with USDA micro data.

    First, the ingredients that the database lacks are fetched for all recipes.
    A food covered by a custom recipe is built from the recipe's ingredients
    and goes into custom, whatever its mapping says (even "skip"). Otherwise:
    resolved foods go into profiles, foods mapped to "skip" into skipped,
    foods USDA has no match for into not_in_usda, and foods whose lookup
    failed into lookup_failed. Foods without a mapping go into untranslated
    without a USDA search or cache write, except those whose approved match
    was found by their own name. Resolved foods whose match is weak are also
    listed in low_confidence.

    A food in `weight_unknown` (every logged weight a placeholder) is matched
    by the proportions of its summed macros instead of `logged_macros`.

    Once `run` stops, what the database can't answer goes into lookup_failed
    without a request. Pass one to learn what failed and why, or to go on with it.
    """
    if custom_foods is None:
        custom_foods = no_custom_foods()
    result: EnrichmentResult = {
        "profiles": {}, "skipped": set(), "not_in_usda": set(), "lookup_failed": set(),
        "untranslated": set(), "low_confidence": {}, "custom": {}, "matched_macros": {},
    }
    if weight_unknown is None:
        weight_unknown = {}
    if run is None:
        run = UsdaRun()
    fetch_missing_ingredients(custom_foods, db, api_key, run)
    ingredients_read: dict[int, UsdaFood | None] = {}

    for food_name in food_names:
        recipe_name = custom_foods["by_food"].get(food_name)
        if recipe_name is not None:
            ingredients = _recipe_ingredients(custom_foods["recipes"][recipe_name], db, api_key, ingredients_read, run)
            if ingredients is None:
                result["lookup_failed"].add(food_name)
                logger.warning(
                    "Could not resolve '%s': an ingredient of recipe '%s' is unavailable",
                    food_name, recipe_name,
                )
            else:
                result["custom"][food_name] = custom_food_match(
                    recipe_name, ingredients, logged_macros.get(food_name), weight_unknown.get(food_name),
                )
                result["matched_macros"][food_name] = recipe_macros(
                    [(share, food["usda_macros"]) for share, food in ingredients]
                )
            continue

        query = _usda_query(food_name, mappings, db)
        if query is None:
            result["untranslated"].add(food_name)
            logger.warning("'%s' has no lookup text — not looked up, retried next run", food_name)
            continue
        if query == "skip":
            result["skipped"].add(food_name)
            logger.info("Skipping '%s' (mapped to 'skip')", food_name)
            continue

        with run.lookup(food_name):
            match = get_food_match(
                food_name, query, logged_macros.get(food_name), db, api_key, weight_unknown.get(food_name), run,
            )

        if match == "not_in_usda":
            result["not_in_usda"].add(food_name)
            logger.warning("USDA has no match for '%s' (query: '%s')", food_name, query)
            continue
        if match == "lookup_failed":
            result["lookup_failed"].add(food_name)
            logger.warning("Could not look up '%s' (query: '%s') — retried next run", food_name, query)
            continue

        result["profiles"][food_name] = match["per_100g"]
        if match["usda_macros"] is not None:
            result["matched_macros"][food_name] = match["usda_macros"]
        if match["confidence"] == "weak":
            result["low_confidence"][food_name] = LowConfidenceMatch(
                usda_name=match["usda_name"],
                macro_distance=match["macro_distance"],
            )

    return result
