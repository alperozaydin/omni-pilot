"""Gemini AI food translation and mapping synchronization."""
from __future__ import annotations

import json
import logging
import os
from collections import deque
from collections.abc import Callable, Iterator

import requests
from tenacity import (
    retry,
    retry_if_exception_type,
    retry_if_not_exception_type,
    stop_after_attempt,
    wait_exponential,
)
from tinydb import Query, TinyDB

from omni_pilot.config import load_food_mappings
from omni_pilot.food_entries import is_storable_text, needs_no_lookup_text, text_of_kept_match
from omni_pilot.parser import generate_food_mappings

logger = logging.getLogger(__name__)

# (connect, read) seconds. The connect timeout applies to each address the host
# resolves to, tried in turn, and Gemini's host resolves to 16 of them: at 30s
# each, an unreachable network kept the CLI waiting for minutes. The read
# timeout leaves room for the model to think (~5-20s for a few foods at low
# thinking, see GEMINI_THINKING_LEVEL) but not for a stalled request: Gemini
# sometimes sends nothing for over a minute, while a fresh request answers in
# seconds, so a stall is cut off and asked again (GEMINI_ATTEMPTS). Two 60s
# attempts once both timed out on the iPhone.
GEMINI_TIMEOUT = (5, 30)
GEMINI_ATTEMPTS = 3

# Foods per request: a long answer could run into the read timeout.
GEMINI_GROUP = 25

# gemini-flash-latest thinks for 30-60s at its default level before sending a
# byte, which ran into the read timeout on the iPhone; "low" answers in 5-20s
# with translations as good. Gemini 3 models take this setting, 2.5 models
# don't.
GEMINI_THINKING_LEVEL = "low"

GEMINI_PROMPT_TEMPLATE = """
You are an expert nutritionist translating food log entries (mostly German or branded) into optimal USDA FoodData Central (SR Legacy and Foundation datasets) search queries.

CRITICAL RULES FOR USDA SEARCH OPTIMIZATION:
1. USDA TAXONOMY: Format queries to match USDA staple naming conventions so whole staple foods rank #1 over processed byproducts (powders, baby food, crackers, flours, breads).
2. STATE & FORM: Always specify state ('raw', 'cooked', 'fluid', 'frozen', 'canned') when applicable:
   - VEGETABLES/FRUITS: 'tomatoes, red, ripe, raw' (never plain 'tomatoes'), 'potatoes, raw', 'vegetables, mixed, frozen, unprepared', 'olives, ripe, canned'.
   - LIQUID MILK: Must include 'fluid' and fat % (e.g. 'milk, reduced fat, fluid, 2% milkfat' or 'milk, whole, fluid'). Never plain 'milk' or 'low fat milk'.
   - GRAINS/CEREALS: Specify grain/cereal (e.g. 'rice, white, long-grain, regular, raw', 'rice, brown, long-grain, raw', 'cereals, oats, regular and quick, not fortified, dry'). Never plain 'rice' or 'oats'.
   - MEAT/POULTRY: Specify whole meat cut (e.g. 'chicken, broilers or fryers, breast, meat only, raw', 'chicken, liver, raw', 'beef, ground, 85% lean, raw'). Never plain 'chicken breast' (matches sliced lunchmeat).
   - OILS & BUTTER: 'oil, olive, salad or cooking', 'butter, without salt'.
   - CHEESES: 'cheese, swiss', 'cheese, feta', 'cheese, mozzarella, whole milk', 'cheese, gruyere'.
3. NOISE CLEANING: Remove prices, package weights, store names (e.g., Rewe, Edeka, Bio, XXL, 250g, 1.29€).
4. EXCLUSIONS & BASE FOOD MAPPING:
   - ALWAYS return 'skip' for 'Quick Add', water, and non-food entries (e.g., pill/capsule supplements).
   - For branded cereals/muesli/granola (e.g., 'Protein Müsli', 'Krunchy Chocolate Chunks'), map to base cereal: 'muesli' or 'cereals ready-to-eat, granola'.
   - For puddings/desserts (e.g., 'High-Protein-Pudding - Schoko'), map to base dessert: 'puddings, chocolate, ready-to-eat'.
   - For protein bars/bites, map to: 'protein bar' or 'snacks, granola bars, hard, almond'.
   - Return 'skip' for ultra-processed plant-based meat substitutes without whole-food equivalents (e.g., 'Like Tender Crunch').

EXAMPLES:
- "Frische Fettarme Bio Alpenmilch Laktosefrei" -> "milk, reduced fat, fluid, 2% milkfat"
- "Die Feinen Speisekartoffeln, Qualität I, Festkochend" -> "potatoes, raw, skin"
- "Haferflocken" -> "cereals, oats, regular and quick, not fortified, dry"
- "Tomaten" -> "tomatoes, red, ripe, raw, year round average"
- "Königsgemüse" / "Suppengemüse" -> "vegetables, mixed, frozen, unprepared"
- "Jasmin-Reis" -> "rice, white, long-grain, regular, raw, unenriched"
- "Hähnchen Brustfilet" -> "chicken, broilers or fryers, breast, meat only, raw"
- "Einfach Bio Hackfleisch Rind Zum Braten" -> "beef, ground, raw"
- "Rinder Rumpsteak" -> "beef, top sirloin, steak, raw"
- "Oliven Schwarze Oliven" -> "olives, ripe, canned (small-extra large)"
- "Protein Müsli 2" -> "muesli"
- "Krunchy Chocolate Chunks Mit Cornflakes" -> "cereals ready-to-eat, granola"
- "High-Protein-Pudding - Schoko" -> "puddings, chocolate, ready-to-eat"
- "Like Tender Crunch Original" -> "skip"
- "Quick Add" -> "skip"

Input foods:
{foods_json}
"""


class GeminiKeyRefused(requests.RequestException):
    """Gemini doesn't take the API key, so no other request would work either."""


class GeminiRun:
    """What the requests of one run told about the Gemini key. Neither is set when there was none, or no answer tells."""

    def __init__(self):
        self.key_refused = False
        self.key_accepted = False  # stays when the key is refused later in the run, so ask for a refusal first


@retry(
    stop=stop_after_attempt(GEMINI_ATTEMPTS),
    wait=wait_exponential(multiplier=1, min=2, max=5),
    # A server that can't be reached now won't be two seconds later either, and a refused key stays refused.
    retry=(
        retry_if_exception_type((requests.RequestException, json.JSONDecodeError, KeyError, IndexError))
        & retry_if_not_exception_type((requests.ConnectionError, GeminiKeyRefused))
    ),
    reraise=True,
)
def translate_new_foods(
    foods_list: list[str], api_key: str, model: str = "gemini-flash-latest", run: GeminiRun | None = None,
) -> list[str]:
    """Translate and clean food log queries for USDA FoodData Central search using Gemini REST API.

    Notes in `run` what the answer says about the key. Raises GeminiKeyRefused when Gemini refuses it.
    """
    run = run or GeminiRun()
    prompt = GEMINI_PROMPT_TEMPLATE.format(foods_json=json.dumps(foods_list))
    # The key goes in a header, not the URL: requests includes the URL in its
    # error messages, which are logged.
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.0,
            "thinkingConfig": {"thinkingLevel": GEMINI_THINKING_LEVEL},
            "responseMimeType": "application/json",
            "responseSchema": {
                "type": "ARRAY",
                "items": {"type": "STRING"}
            }
        }
    }
    resp = requests.post(url, json=payload, headers={"x-goog-api-key": api_key}, timeout=GEMINI_TIMEOUT)
    if _refuses_key(resp):
        run.key_refused = True
        raise GeminiKeyRefused("Gemini refused the API key")  # nothing of the answer, because this is logged
    if resp.status_code < 500 and resp.status_code != 429:
        run.key_accepted = True
    resp.raise_for_status()
    data = resp.json()
    raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
    return json.loads(raw_text)


def _refuses_key(resp: requests.Response) -> bool:
    """Gemini answers a wrong key with a 400, like a request it can't read, and gives the reason in the details."""
    if resp.status_code != 400:
        return resp.status_code in (401, 403)
    try:
        details = resp.json()["error"]["details"]
        return any(isinstance(one, dict) and one.get("reason") == "API_KEY_INVALID" for one in details)
    except (ValueError, KeyError, TypeError, RecursionError):  # no JSON, or not in this form
        return False


def normalise_query(query: str) -> str:
    """A lookup text as stored: stripped, and "skip" in any case as "skip" (what the enricher compares)."""
    query = query.strip()
    return "skip" if query.lower() == "skip" else query


def stored_mappings(db_path: str, mappings_path: str) -> dict[str, str]:
    """Every stored lookup text: the YAML's, overridden by the database's; empty values dropped.

    A missing database reads as empty and is not created.
    """
    db_mappings: dict[str, str] = {}
    if os.path.exists(db_path):
        with TinyDB(db_path) as db:
            db_mappings = _database_texts(db)
    merged = {**load_food_mappings(mappings_path), **db_mappings}
    return {k: str(v).strip() for k, v in merged.items() if v and str(v).strip()}


def _database_texts(db: TinyDB) -> dict[str, str]:
    """The lookup texts in the database. An empty one, or what is no text, counts as none."""
    texts = {doc["german"]: doc.get("english") for doc in db.table("translations").all()}
    return {food: text.strip() for food, text in texts.items() if isinstance(text, str) and text.strip()}


def _store_texts(db: TinyDB, texts: dict[str, str]) -> None:
    """Write the lookup texts the database doesn't have yet; without one, its file stays as it is."""
    stored = _database_texts(db)
    for food, text in texts.items():
        if stored.get(food) != text:
            db.table("translations").upsert({"german": food, "english": text}, Query().german == food)


def cached_food_names(db_path: str) -> set[str]:
    """The foods with a USDA cache entry (a match or a not-found record); empty when there is no database."""
    if not os.path.exists(db_path):
        return set()
    with TinyDB(db_path) as db:
        return {entry["original_name"] for entry in db.all() if "original_name" in entry}


def set_mapping(food: str, query: str, db_path: str, mappings_path: str) -> None:
    """Store a food's lookup text in the database and the YAML, and drop its USDA cache entry.

    The cache entry goes now rather than on the next analyze, because the daily
    review reads the cache without analyzing and would keep reviewing the old
    match. Its review and defer marks go with it: they judged that match.
    """
    os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
    with TinyDB(db_path) as db:
        db.table("translations").upsert({"german": food, "english": query}, Query().german == food)
        db.remove(Query().original_name == food)
    mappings = load_food_mappings(mappings_path)
    mappings[food] = query
    generate_food_mappings([], mappings, mappings_path)


def gemini_key(settings: dict) -> str | None:
    """The Gemini key in the settings; None when it is missing or still the example's placeholder."""
    key = settings.get("gemini_api_key")
    return key if key and key != "YOUR_GEMINI_API_KEY_HERE" else None


def _translated_groups(
    foods: list[str], api_key: str, model: str, time_is_up: Callable[[], bool], run: GeminiRun | None,
) -> Iterator[dict[str, str]]:
    """Ask Gemini for the foods' lookup texts, GEMINI_GROUP at a time, and yield each group's usable ones.

    A request that failed ends it, because the next one would most likely fail
    too, after waiting as long. A group whose answer can't be used is asked for
    again in halves, after all others: a single bad name must not keep the other
    foods from being translated, now and in every run after this one. Once the
    time is up, no other group is asked for.
    """
    groups = deque(foods[start:start + GEMINI_GROUP] for start in range(0, len(foods), GEMINI_GROUP))
    while groups and not time_is_up():
        group = groups.popleft()
        try:
            answers = translate_new_foods(group, api_key, model=model, run=run)
        # First, because requests' JSONDecodeError and a key that can't be encoded are ValueErrors too
        except (requests.RequestException, UnicodeError) as e:
            # Only these two quote the key; the others name the URL or the status
            quotes_key = isinstance(e, (requests.exceptions.InvalidHeader, UnicodeError))
            logger.warning("Gemini request failed: %s. No more foods are translated in this run.",
                           type(e).__name__ if quotes_key else e)
            return
        except (ValueError, KeyError, IndexError, TypeError) as e:
            problem = type(e).__name__
        else:
            usable = isinstance(answers, list) and len(answers) == len(group)
            problem = None if usable else "no list of as many translations"
        if problem:
            logger.warning("No usable answer from Gemini for %d foods: %s", len(group), problem)
            if len(group) > 1:
                half = (len(group) + 1) // 2
                groups += group[:half], group[half:]
            continue
        texts = {food: normalise_query(answer) for food, answer in zip(group, answers) if is_storable_text(answer)}
        yield {food: text for food, text in texts.items() if text and text != "ERROR"}


def resolve_and_sync_mappings(
    foods: list[str],
    db_path: str,
    mappings_path: str,
    settings: dict,
    time_is_up: Callable[[], bool] = lambda: False,
    run: GeminiRun | None = None,
) -> tuple[dict[str, str], set[str]]:
    """Resolve food mappings from DB & YAML, translate unknown foods via Gemini, and sync persistence.

    Returns every stored mapping and those of `foods` that still have none:
    there is no Gemini key, a request failed, an answer was unusable or
    `time_is_up` said so before a request. They are retried next run, and USDA is
    not searched under their own name.
    A food whose approved match was found by its own name needs no mapping, so
    it is neither translated nor returned, unless that match is damaged. One
    whose approved match was found by a text that both files have lost gets that
    text back, because a new one from Gemini would replace the match.
    `run` learns what Gemini thinks of the key.

    Prints nothing, and leaves both files as they are when nothing is new.
    """
    known_mappings = stored_mappings(db_path, mappings_path)

    os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
    with TinyDB(db_path) as db:
        entries = db.all()
        needs_none = {entry.get("original_name") for entry in entries if needs_no_lookup_text(entry)}
        lost = {entry.get("original_name"): text for entry in entries if (text := text_of_kept_match(entry))}
        known_mappings.update({f: lost[f] for f in foods if f in lost and f not in known_mappings})
        new_foods = [f for f in foods if f not in known_mappings and f not in needs_none]
        api_key = gemini_key(settings)
        if api_key:
            model = settings.get("gemini_model", "gemini-flash-latest")
            for texts in _translated_groups(new_foods, api_key, model, time_is_up, run):
                _store_texts(db, texts)  # before the next request, so a run that is cut off keeps them
                known_mappings.update(texts)
        _store_texts(db, known_mappings)  # what only the YAML has

    if known_mappings:
        generate_food_mappings(foods, known_mappings, mappings_path)

    return known_mappings, {f for f in new_foods if f not in known_mappings}
