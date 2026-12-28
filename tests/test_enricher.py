from __future__ import annotations

import json
from collections.abc import Collection
from datetime import date, timedelta

import pytest
import requests
from tinydb import Query, TinyDB

from omni_pilot import enricher
from omni_pilot.custom_foods import recipe_macros
from omni_pilot.enricher import (
    MATCH_VERSION,
    NOT_FOUND_TTL_DAYS,
    SEARCH_PAGE_SIZE,
    UNIT_BY_NUMBER,
    USDA_FOODS_URL,
    USDA_NUTRIENT_MAP,
    USDA_SEARCH_URL,
    USDA_TIMEOUT,
    UsdaRun,
    _ask_usda,
    clean_query,
    enrich_all_foods,
    extract_micros_from_usda,
    fetch_missing_ingredients,
    fetch_usda_food,
    fetch_usda_food_or_miss,
    fill_retinol,
    get_food_candidates,
    get_food_match,
    search_usda,
)
from omni_pilot.food_db_merge import PERSON_MARKS
from omni_pilot.food_entries import MACROS, is_usable_ingredient, is_usable_match
from omni_pilot.matcher import GOOD_DISTANCE, LoggedTotals, fitted_distance
from tests.helpers import usda_unit


def _usda_hit(
    fdc_id: int,
    description: str,
    protein: float = 10.0,
    fat: float = 5.0,
    carbs: float = 20.0,
    *,
    data_type: str = "SR Legacy",
    vitamin_a: float = 149.0,
    nutrients: dict[str, float] | None = None,
) -> dict:
    """A USDA search hit; `nutrients` adds {USDA nutrient number: value} entries."""
    return {
        "fdcId": fdc_id,
        "description": description,
        "dataType": data_type,
        "foodNutrients": [
            {"nutrientNumber": number, "value": value, "unitName": usda_unit(number)}
            for number, value in {
                "203": protein, "204": fat, "205": carbs, "320": vitamin_a, **(nutrients or {}),
            }.items()
        ],
    }


def _abridged(hit: dict) -> dict:
    """The food of a search hit as `/food/{id}` and `/foods` give it."""
    nutrients = [
        {"number": n["nutrientNumber"], "amount": n["value"], "unitName": n["unitName"]} for n in hit["foodNutrients"]
    ]
    return {**hit, "foodNutrients": nutrients}


def _candidate(fdc_id: int, description: str, protein: float, fat: float, carbs: float, rank: int = 0) -> dict:
    """A matcher Candidate, as get_food_candidates would build it."""
    return {
        "fdc_id": fdc_id, "description": description, "data_type": "SR Legacy", "rank": rank,
        "protein_g": protein, "fat_g": fat, "carbs_g": carbs, "fiber_g": None,
        "raw": _usda_hit(fdc_id, description, protein, fat, carbs),
    }


EGG_LOGGED = {"kcal": 155.0, "protein_g": 12.6, "fat_g": 10.6, "carbs_g": 1.1}


# An abridged /food/{id} response, as USDA returns it (trimmed).
ABRIDGED_TOMATO = {
    "fdcId": 170457,
    "description": "Tomatoes, red, ripe, raw, year round average",
    "dataType": "SR Legacy",
    "publicationDate": "2019-04-01",
    "foodNutrients": [
        {"number": "203", "name": "Protein", "amount": 0.88, "unitName": "G"},
        {"number": "204", "name": "Total lipid (fat)", "amount": 0.2, "unitName": "G"},
        {"number": "205", "name": "Carbohydrate, by difference", "amount": 3.89, "unitName": "G"},
        {"number": "291", "name": "Fiber, total dietary", "amount": 1.2, "unitName": "G"},
        {"number": "430", "name": "Vitamin K (phylloquinone)", "amount": 7.9, "unitName": "UG"},
        # Listed without an amount: not measured
        {"number": "418", "name": "Vitamin B-12", "unitName": "UG"},
    ],
}


def looked_up_again(food: str, db: TinyDB, *, weight_unknown: bool = False) -> bool:
    """Whether the next lookup of the food picks a new match, although its lookup text is the same."""
    return not enricher._is_reused(enricher._cached_entry(food, db), enricher._matched_by(weight_unknown))


class TestFetchUsdaFood:
    def test_requests_the_abridged_food_and_returns_it_in_search_shape(self, mocker):
        mock_get = mocker.patch("omni_pilot.enricher._SESSION.get")
        mock_get.return_value.status_code = 200
        mock_get.return_value.json.return_value = ABRIDGED_TOMATO

        food = fetch_usda_food(170457, "fake-key")

        assert mock_get.call_args.args[0] == "https://api.nal.usda.gov/fdc/v1/food/170457"
        assert mock_get.call_args.kwargs["params"] == {"format": "abridged"}
        assert mock_get.call_args.kwargs["headers"] == {"X-Api-Key": "fake-key"}
        assert food["fdcId"] == 170457
        assert food["description"] == "Tomatoes, red, ripe, raw, year round average"
        assert food["dataType"] == "SR Legacy"
        micros = extract_micros_from_usda(food)
        assert micros["vitamin_k_mcg"] == 7.9
        # A nutrient listed without an amount is not measured, never 0.0
        assert micros["b12_cobalamin_mcg"] is None

    def test_unknown_id_returns_none(self, mocker):
        mock_get = mocker.patch("omni_pilot.enricher._SESSION.get")
        mock_get.return_value.status_code = 404
        assert fetch_usda_food(999999999, "fake-key") is None

    def test_server_error_returns_none(self, mocker):
        mock_get = mocker.patch("omni_pilot.enricher._SESSION.get")
        mock_get.return_value.status_code = 500
        mock_get.return_value.raise_for_status.side_effect = requests.HTTPError("500")
        assert fetch_usda_food(170457, "fake-key") is None

    def test_request_failure_returns_none(self, mocker):
        mocker.patch("omni_pilot.enricher._SESSION.get", side_effect=requests.ConnectionError("offline"))
        assert fetch_usda_food(170457, "fake-key") is None

    def test_rate_limit_is_not_retried(self, mocker):
        # USDA's limit is per hour, so a second try a few seconds later is refused too.
        mock_get = mocker.patch("omni_pilot.enricher._SESSION.get")
        mock_get.return_value.status_code = 429

        assert fetch_usda_food(170457, "fake-key") is None
        assert mock_get.call_count == 1


class TestFetchUsdaFoodOrMiss:
    def test_returns_the_food_on_success(self, mocker):
        mock_get = mocker.patch("omni_pilot.enricher._SESSION.get")
        mock_get.return_value.status_code = 200
        mock_get.return_value.json.return_value = ABRIDGED_TOMATO
        assert fetch_usda_food_or_miss(170457, "fake-key")["fdcId"] == 170457

    def test_404_is_gone(self, mocker, caplog):
        mock_get = mocker.patch("omni_pilot.enricher._SESSION.get")
        mock_get.return_value.status_code = 404
        assert fetch_usda_food_or_miss(999999999, "fake-key") == "gone"
        # The advice about recipes belongs to the fetch_usda_food wrapper
        assert "custom_foods.yaml" not in caplog.text

    def test_429_is_rate_limited(self, mocker):
        mock_get = mocker.patch("omni_pilot.enricher._SESSION.get")
        mock_get.return_value.status_code = 429
        mock_get.return_value.raise_for_status.side_effect = requests.HTTPError("429")
        assert fetch_usda_food_or_miss(170457, "fake-key") == "rate_limited"
        assert mock_get.call_count == 1

    def test_500_and_connection_error_are_failed(self, mocker):
        mock_get = mocker.patch("omni_pilot.enricher._SESSION.get")
        mock_get.return_value.status_code = 500
        mock_get.return_value.raise_for_status.side_effect = requests.HTTPError("500")
        assert fetch_usda_food_or_miss(170457, "fake-key") == "failed"
        mock_get.side_effect = requests.ConnectionError("offline")
        assert fetch_usda_food_or_miss(170457, "fake-key") == "failed"


class TestSearchUsda:
    def test_cleans_query_and_requests_a_full_page(self, mocker):
        mock_get = mocker.patch("omni_pilot.enricher._SESSION.get")
        mock_get.return_value.status_code = 200
        mock_get.return_value.json.return_value = {"foods": [{"fdcId": 1}]}

        foods = search_usda("beef, ground, 80% lean meat / 20% fat, raw", "fake-key")

        params = mock_get.call_args.kwargs["params"]
        assert params["query"] == "beef, ground, 80% lean meat 20% fat, raw"
        assert params["pageSize"] == SEARCH_PAGE_SIZE
        assert foods == [{"fdcId": 1}]

    def test_request_failure_returns_none(self, mocker):
        # None is distinguishable from "no results" ([]): a failed search-2
        # must not be treated as "the food has no more candidates".
        mocker.patch(
            "omni_pilot.enricher._SESSION.get", side_effect=requests.ConnectionError("offline")
        )
        assert search_usda("honey", "fake-key") is None

    def test_api_key_is_sent_in_a_header_never_the_url(self, mocker):
        # requests puts the URL, query string included, into its error
        # messages, which get logged: a key in the params would be printed.
        mock_get = mocker.patch("omni_pilot.enricher._SESSION.get")
        mock_get.return_value.status_code = 200
        mock_get.return_value.json.return_value = {"foods": []}

        search_usda("honey", "fake-key")

        assert "api_key" not in mock_get.call_args.kwargs["params"]
        assert mock_get.call_args.kwargs["headers"] == {"X-Api-Key": "fake-key"}

    def test_gives_up_connecting_quickly(self, mocker):
        # The connect timeout applies to each address the host resolves to,
        # tried one after another, so it must be short for an unreachable
        # network to fail in seconds rather than minutes.
        mock_get = mocker.patch("omni_pilot.enricher._SESSION.get")
        mock_get.return_value.status_code = 200
        mock_get.return_value.json.return_value = {"foods": []}

        search_usda("honey", "fake-key")

        connect_timeout, read_timeout = mock_get.call_args.kwargs["timeout"]
        assert connect_timeout <= 5
        assert read_timeout >= 30

    def test_query_empty_after_cleaning_makes_no_request(self, mocker):
        mock_get = mocker.patch("omni_pilot.enricher._SESSION.get")
        assert search_usda("( / )", "fake-key") == []
        mock_get.assert_not_called()


class TestCleanQuery:
    @pytest.mark.parametrize(("query", "expected"), [
        ("olives, ripe, canned (small-extra large)", "olives, ripe, canned small-extra large"),
        ("beef, ground, 80% lean meat / 20% fat, raw", "beef, ground, 80% lean meat 20% fat, raw"),
        ("honey", "honey"),
    ])
    def test_strips_characters_usda_rejects(self, query, expected):
        assert clean_query(query) == expected


class TestGetFoodCandidates:
    def test_query_hits_rank_before_head_word_hits_and_duplicates_drop(self, mocker):
        by_query = {
            "chickpeas, cooked, boiled": [_usda_hit(1, "Lentils, cooked"), _usda_hit(2, "Chickpeas, cooked")],
            "chickpea": [_usda_hit(2, "Chickpeas, cooked"), _usda_hit(3, "Chickpeas, canned")],
        }
        mocker.patch("omni_pilot.enricher.search_usda", side_effect=lambda q, key, run: by_query[q])

        candidates, complete = get_food_candidates("chickpeas, cooked, boiled", "fake-key")

        assert [c["fdc_id"] for c in candidates] == [1, 2, 3]
        assert [c["rank"] for c in candidates] == [0, 1, 2]
        assert candidates[0]["protein_g"] == 10.0
        assert candidates[0]["fiber_g"] is None
        assert complete is True

    def test_single_word_query_is_searched_once(self, mocker):
        mock_search = mocker.patch("omni_pilot.enricher.search_usda", return_value=[_usda_hit(1, "Honey")])
        get_food_candidates("Honey", "fake-key")
        mock_search.assert_called_once_with("Honey", "fake-key", None)

    def test_head_word_search_with_no_results_keeps_query_hits_and_is_complete(self, mocker):
        # search 2 ran and simply found nothing more — that is not a failure.
        by_query = {"chickpeas, canned": [_usda_hit(3, "Chickpeas, canned")], "chickpea": []}
        mocker.patch("omni_pilot.enricher.search_usda", side_effect=lambda q, key, run: by_query[q])
        candidates, complete = get_food_candidates("chickpeas, canned", "fake-key")
        assert [c["fdc_id"] for c in candidates] == [3]
        assert complete is True

    def test_failed_head_word_search_keeps_query_hits_but_marks_incomplete(self, mocker):
        # search 2 failed outright (None) — the set is missing data, not empty.
        by_query = {"chickpeas, canned": [_usda_hit(3, "Chickpeas, canned")], "chickpea": None}
        mocker.patch("omni_pilot.enricher.search_usda", side_effect=lambda q, key, run: by_query[q])
        candidates, complete = get_food_candidates("chickpeas, canned", "fake-key")
        assert [c["fdc_id"] for c in candidates] == [3]
        assert complete is False

    def test_failed_query_search_returns_nothing_and_is_incomplete(self, mocker):
        # USDA could not be asked: nothing is known about the food.
        mock_search = mocker.patch("omni_pilot.enricher.search_usda", return_value=None)
        assert get_food_candidates("chickpeas, canned", "fake-key") == ([], False)
        mock_search.assert_called_once()

    def test_query_search_with_no_results_is_complete(self, mocker):
        # USDA answered and has no such food: that answer is final.
        mock_search = mocker.patch("omni_pilot.enricher.search_usda", return_value=[])
        assert get_food_candidates("chickpeas, canned", "fake-key") == ([], True)
        mock_search.assert_called_once()


class TestUsdaNutrientMap:
    def test_stores_retinol(self):
        assert USDA_NUTRIENT_MAP["retinol_mcg"] == "319"

    def test_has_all_vitamin_keys(self):
        expected_keys = [
            "vitamin_a_mcg", "vitamin_c_mg", "vitamin_d_mcg", "vitamin_e_mg",
            "vitamin_k_mcg", "b1_thiamine_mg", "b2_riboflavin_mg",
            "b3_niacin_mg", "b5_pantothenic_acid_mg", "b6_pyridoxine_mg",
            "b12_cobalamin_mcg", "folate_mcg",
        ]
        for key in expected_keys:
            assert key in USDA_NUTRIENT_MAP

    def test_has_all_mineral_keys(self):
        expected_keys = [
            "calcium_mg", "iron_mg", "zinc_mg", "magnesium_mg",
            "manganese_mg", "phosphorus_mg", "potassium_mg",
            "selenium_mcg", "copper_mg", "sodium_mg",
        ]
        for key in expected_keys:
            assert key in USDA_NUTRIENT_MAP

    def test_has_amino_acid_keys(self):
        expected_keys = [
            "histidine_g", "isoleucine_g", "leucine_g", "lysine_g",
            "methionine_g", "cysteine_g", "phenylalanine_g", "tyrosine_g",
            "threonine_g", "tryptophan_g", "valine_g",
        ]
        for key in expected_keys:
            assert key in USDA_NUTRIENT_MAP

    def test_every_key_ends_with_a_unit(self):
        assert set(UNIT_BY_NUMBER.values()) == {"g", "mg", "mcg"}
        assert UNIT_BY_NUMBER.keys() == {*USDA_NUTRIENT_MAP.values(), "203", "204", "205"}


class TestExtractMicrosFromUsda:
    def test_extracts_nutrients_from_usda_response(self):
        usda_food = {
            "foodNutrients": [
                {"nutrientNumber": "320", "value": 149.0, "unitName": "UG"},
                {"nutrientNumber": "301", "value": 50.0, "unitName": "MG"},
                {"nutrientNumber": "303", "value": 1.19, "unitName": "MG"},
            ]
        }
        result = extract_micros_from_usda(usda_food)
        assert result["vitamin_a_mcg"] == 149.0
        assert result["calcium_mg"] == 50.0
        assert result["iron_mg"] == 1.19

    def test_missing_nutrients_are_none(self):
        usda_food = {"foodNutrients": []}
        result = extract_micros_from_usda(usda_food)
        assert result["vitamin_a_mcg"] is None

    @pytest.mark.parametrize(("number", "value", "unit", "key", "stored"), [
        ("629", 0.69, "G", "epa_mg", 690.0),
        ("621", 1.46, "G", "dha_mg", 1460.0),
        ("619", 0.15, "G", "omega3_ala_g", 0.15),
        ("320", 0.149, "MG", "vitamin_a_mcg", 149.0),
        ("303", 1190.0, "UG", "iron_mg", 1.19),
        ("303", 1.19, "mg", "iron_mg", 1.19),
        ("320", 149.0, "µg", "vitamin_a_mcg", 149.0),  # the micro sign
        ("320", 149.0, "μg", "vitamin_a_mcg", 149.0),  # the Greek letter
        ("320", 149.0, "mcg", "vitamin_a_mcg", 149.0),
    ])
    def test_a_value_is_in_the_unit_of_its_key(self, number, value, unit, key, stored):
        food = {"foodNutrients": [{"nutrientNumber": number, "value": value, "unitName": unit}]}
        assert extract_micros_from_usda(food)[key] == pytest.approx(stored)

    def test_a_value_in_the_unit_of_its_key_is_not_changed(self):
        # Not by a rounding either, which a conversion through another unit could cause
        food = {"foodNutrients": [{"nutrientNumber": "303", "value": 1.19, "unitName": "MG"}]}
        assert extract_micros_from_usda(food)["iron_mg"] == 1.19


class TestGetFoodMatch:
    def _legacy_entry(self) -> dict:
        """A cache entry written before macro matching existed."""
        return {
            "original_name": "Boiled Eggs",
            "usda_query": "egg, whole, cooked, hard-boiled",
            "usda_name": "Egg, whole, raw",
            "per_100g": {"vitamin_a_mcg": 1.0},
            "confidence": "mapped",
        }

    def test_current_cache_entry_is_used_without_searching(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        db.insert({
            **self._legacy_entry(), "usda_name": "Egg, whole, cooked, hard-boiled",
            "per_100g": {"vitamin_a_mcg": 149.0}, "confidence": "good",
            "match_version": MATCH_VERSION, "macro_distance": 0.01,
        })
        mock_candidates = mocker.patch("omni_pilot.enricher.get_food_candidates")

        match = get_food_match("Boiled Eggs", "egg, whole, cooked, hard-boiled", EGG_LOGGED, db, "fake-key")

        assert match["per_100g"] == {"vitamin_a_mcg": 149.0}
        assert match["confidence"] == "good"
        mock_candidates.assert_not_called()

    def test_entry_stamped_newer_than_current_is_used_without_searching(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        db.insert({
            **self._legacy_entry(), "usda_name": "Egg, whole, cooked, hard-boiled",
            "per_100g": {"vitamin_a_mcg": 149.0}, "confidence": "good",
            "match_version": MATCH_VERSION + 1, "macro_distance": 0.01,
        })
        mock_candidates = mocker.patch("omni_pilot.enricher.get_food_candidates")

        match = get_food_match("Boiled Eggs", "egg, whole, cooked, hard-boiled", EGG_LOGGED, db, "fake-key")

        assert match["per_100g"] == {"vitamin_a_mcg": 149.0}
        mock_candidates.assert_not_called()

    def test_picks_by_macros_and_caches_the_match(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        mocker.patch("omni_pilot.enricher.get_food_candidates", return_value=([
            _candidate(1, "Egg, whole, raw, frozen", 12.3, 9.5, 0.8, rank=0),
            _candidate(2, "Egg, whole, cooked, hard-boiled", 12.6, 10.6, 1.1, rank=1),
        ], True))

        match = get_food_match("Boiled Eggs", "egg, whole, cooked, hard-boiled", EGG_LOGGED, db, "fake-key")

        assert match["usda_name"] == "Egg, whole, cooked, hard-boiled"
        assert match["confidence"] == "good"
        assert match["per_100g"]["vitamin_a_mcg"] == 149.0
        [entry] = db.all()
        assert entry["usda_fdc_id"] == 2
        assert entry["match_version"] == MATCH_VERSION
        assert entry["macro_distance"] == pytest.approx(0.0)
        assert entry["usda_macros"] == {"protein_g": 12.6, "fat_g": 10.6, "carbs_g": 1.1, "fiber_g": None}

    def test_legacy_entry_is_repicked_and_replaced(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        db.insert(self._legacy_entry())
        mocker.patch("omni_pilot.enricher.get_food_candidates", return_value=([
            _candidate(2, "Egg, whole, cooked, hard-boiled", 12.6, 10.6, 1.1),
        ], True))

        match = get_food_match("Boiled Eggs", "egg, whole, cooked, hard-boiled", EGG_LOGGED, db, "fake-key")

        assert match["usda_name"] == "Egg, whole, cooked, hard-boiled"
        # Replaced in place: a second entry would shadow or be shadowed by cached[0].
        [entry] = db.all()
        assert entry["match_version"] == MATCH_VERSION
        assert entry["usda_name"] == "Egg, whole, cooked, hard-boiled"

    def test_repick_keeps_fields_the_app_does_not_write(self, mocker, tmp_path):
        # The custom-foods skill stores reviewed_fdc_id on these entries (BAR-82).
        # A re-pick must update the entry in place, or every review mark is lost.
        db = TinyDB(str(tmp_path / "test_db.json"))
        db.insert({**self._legacy_entry(), "usda_fdc_id": 2, "reviewed_fdc_id": 1})
        mocker.patch("omni_pilot.enricher.get_food_candidates", return_value=([
            _candidate(3, "Egg, whole, cooked, hard-boiled", 12.6, 10.6, 1.1),
        ], True))

        get_food_match("Boiled Eggs", "egg, whole, cooked, hard-boiled", EGG_LOGGED, db, "fake-key")

        [entry] = db.all()
        assert entry["usda_fdc_id"] == 3
        assert entry["reviewed_fdc_id"] == 1

    @pytest.mark.parametrize("complete", [True, False], ids=["not-in-usda", "lookup-failed"])
    def test_failed_repick_keeps_legacy_entry_as_unverified(self, mocker, tmp_path, complete):
        db = TinyDB(str(tmp_path / "test_db.json"))
        db.insert(self._legacy_entry())
        mocker.patch("omni_pilot.enricher.get_food_candidates", return_value=([], complete))

        match = get_food_match("Boiled Eggs", "egg, whole, cooked, hard-boiled", EGG_LOGGED, db, "fake-key")

        assert match["per_100g"] == {"vitamin_a_mcg": 1.0}
        assert match["confidence"] == "unverified"
        # Unchanged and not stamped: the next run tries again, and a known
        # profile is never replaced by a not-found record.
        assert db.all() == [self._legacy_entry()]

    def test_changed_query_refetches(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        db.insert(self._legacy_entry())
        mocker.patch("omni_pilot.enricher.get_food_candidates", return_value=([], True))

        match = get_food_match("Boiled Eggs", "egg, whole, raw", EGG_LOGGED, db, "fake-key")

        # The old entry belonged to a different query, so it is not kept.
        assert match == "not_in_usda"
        [entry] = db.all()
        assert entry["usda_query"] == "egg, whole, raw"
        assert entry["not_found"] is True

    def test_incomplete_candidate_set_caches_the_pick_without_match_version(self, mocker, tmp_path):
        # search 2 failed (e.g. a USDA 503): the pick was made from a partial
        # set, so it must not be stamped current, or it would never be retried.
        db = TinyDB(str(tmp_path / "test_db.json"))
        mocker.patch("omni_pilot.enricher.get_food_candidates", return_value=([
            _candidate(1, "Lentils, sprouted, raw", 9.0, 0.5, 19.5),
        ], False))

        match = get_food_match("Linsen", "lentils, sprouted, raw", None, db, "fake-key")

        assert match["usda_name"] == "Lentils, sprouted, raw"
        [entry] = db.all()
        assert "match_version" not in entry
        assert looked_up_again("Linsen", db) is True

    def test_a_later_complete_pick_stamps_a_previously_incomplete_entry(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        mocker.patch("omni_pilot.enricher.get_food_candidates", return_value=([
            _candidate(1, "Lentils, sprouted, raw", 9.0, 0.5, 19.5),
        ], False))
        get_food_match("Linsen", "lentils, sprouted, raw", None, db, "fake-key")

        mocker.patch("omni_pilot.enricher.get_food_candidates", return_value=([
            _candidate(2, "Lentils, cooked, boiled, without salt", 9.0, 0.4, 20.1),
        ], True))
        match = get_food_match("Linsen", "lentils, sprouted, raw", None, db, "fake-key")

        assert match["usda_name"] == "Lentils, cooked, boiled, without salt"
        [entry] = db.all()
        assert entry["match_version"] == MATCH_VERSION
        assert looked_up_again("Linsen", db) is False

    def test_an_entry_stamped_newer_than_current_is_not_outdated(self, tmp_path):
        # A device running newer matching code may stamp match_version ahead
        # of this build's MATCH_VERSION; a lagging device must not re-pick it.
        db = TinyDB(str(tmp_path / "test_db.json"))
        db.insert({
            "original_name": "Newer", "usda_query": "egg", "per_100g": {},
            "match_version": MATCH_VERSION + 1,
        })
        assert looked_up_again("Newer", db) is False


class TestNotFoundCache:
    FOOD = "Braun Linsen"
    QUERY = "lentils, mature seeds, raw"

    def _not_found(self, days_old: int = 0, match_version: int = MATCH_VERSION, **extra) -> dict:
        return {
            "original_name": self.FOOD,
            "usda_query": self.QUERY,
            "not_found": True,
            "match_version": match_version,
            "last_updated": str(date.today() - timedelta(days=days_old)),
            **extra,
        }

    def _db(self, tmp_path, *entries: dict) -> TinyDB:
        db = TinyDB(str(tmp_path / "test_db.json"))
        for entry in entries:
            db.insert(entry)
        return db

    def test_no_results_writes_a_not_found_record(self, mocker, tmp_path):
        db = self._db(tmp_path)
        mocker.patch("omni_pilot.enricher.get_food_candidates", return_value=([], True))

        assert get_food_match(self.FOOD, self.QUERY, None, db, "fake-key") == "not_in_usda"

        assert db.all() == [self._not_found()]

    def test_fresh_not_found_record_is_used_without_searching(self, mocker, tmp_path):
        mock_search = mocker.patch("omni_pilot.enricher.search_usda", return_value=[])
        db = self._db(tmp_path)

        get_food_match(self.FOOD, self.QUERY, None, db, "fake-key")
        mock_search.reset_mock()
        assert get_food_match(self.FOOD, self.QUERY, None, db, "fake-key") == "not_in_usda"

        mock_search.assert_not_called()

    def test_failed_lookup_caches_nothing_and_is_retried(self, mocker, tmp_path):
        mock_search = mocker.patch("omni_pilot.enricher.search_usda", return_value=None)
        db = self._db(tmp_path)

        assert get_food_match(self.FOOD, self.QUERY, None, db, "fake-key") == "lookup_failed"
        assert db.all() == []
        get_food_match(self.FOOD, self.QUERY, None, db, "fake-key")

        assert mock_search.call_count == 2

    def test_not_found_record_younger_than_ttl_is_used(self, mocker, tmp_path):
        db = self._db(tmp_path, self._not_found(days_old=NOT_FOUND_TTL_DAYS - 1))
        mock_candidates = mocker.patch("omni_pilot.enricher.get_food_candidates")

        assert get_food_match(self.FOOD, self.QUERY, None, db, "fake-key") == "not_in_usda"

        mock_candidates.assert_not_called()

    def test_expired_not_found_record_is_searched_again_and_refreshed(self, mocker, tmp_path):
        db = self._db(tmp_path, self._not_found(days_old=NOT_FOUND_TTL_DAYS))
        mock_candidates = mocker.patch("omni_pilot.enricher.get_food_candidates", return_value=([], True))

        assert get_food_match(self.FOOD, self.QUERY, None, db, "fake-key") == "not_in_usda"

        mock_candidates.assert_called_once()
        assert db.all() == [self._not_found()]

    def test_refreshed_not_found_record_keeps_the_marks(self, mocker, tmp_path):
        # The daily review's deferred_query must survive a re-search that still finds nothing.
        db = self._db(tmp_path, self._not_found(days_old=NOT_FOUND_TTL_DAYS, deferred_query=self.QUERY))
        mocker.patch("omni_pilot.enricher.get_food_candidates", return_value=([], True))

        assert get_food_match(self.FOOD, self.QUERY, None, db, "fake-key") == "not_in_usda"

        assert db.all() == [self._not_found(deferred_query=self.QUERY)]

    def test_outdated_not_found_record_is_searched_again(self, mocker, tmp_path):
        db = self._db(tmp_path, self._not_found(match_version=MATCH_VERSION - 1))
        mock_candidates = mocker.patch("omni_pilot.enricher.get_food_candidates", return_value=([], True))

        get_food_match(self.FOOD, self.QUERY, None, db, "fake-key")

        mock_candidates.assert_called_once()
        assert db.all() == [self._not_found()]

    def test_not_found_record_with_bad_date_is_searched_again(self, mocker, tmp_path):
        db = self._db(tmp_path, {**self._not_found(), "last_updated": "garbled"})
        mock_candidates = mocker.patch("omni_pilot.enricher.get_food_candidates", return_value=([], True))

        assert get_food_match(self.FOOD, self.QUERY, None, db, "fake-key") == "not_in_usda"

        mock_candidates.assert_called_once()
        assert db.all() == [self._not_found()]

    def test_changed_mapping_drops_the_record_and_searches_the_new_query(self, mocker, tmp_path):
        db = self._db(tmp_path, self._not_found())
        mocker.patch("omni_pilot.enricher.get_food_candidates", return_value=([
            _candidate(7, "Lentils, raw", 24.6, 1.1, 63.4),
        ], True))

        match = get_food_match(self.FOOD, "lentils, raw", None, db, "fake-key")

        assert match["usda_name"] == "Lentils, raw"
        [entry] = db.all()
        assert entry["usda_query"] == "lentils, raw"
        assert "not_found" not in entry

    def test_not_found_record_is_replaced_by_a_later_match(self, mocker, tmp_path):
        # TinyDB's upsert merges fields; a leftover not_found flag would make
        # the next run read the match as not found.
        db = self._db(tmp_path, self._not_found(days_old=NOT_FOUND_TTL_DAYS))
        mocker.patch("omni_pilot.enricher.get_food_candidates", return_value=([
            _candidate(7, "Lentils, raw", 24.6, 1.1, 63.4),
        ], True))

        match = get_food_match(self.FOOD, self.QUERY, None, db, "fake-key")

        assert match["usda_name"] == "Lentils, raw"
        [entry] = db.all()
        assert "not_found" not in entry
        assert entry["usda_fdc_id"] == 7
        assert entry["match_version"] == MATCH_VERSION

    def test_a_food_found_later_keeps_the_marks_of_its_not_found_record(self, usda, tmp_path):
        # Without them, their absence would read as a person's edit, and a push that changed this food too
        # would be refused
        db = self._db(tmp_path, {
            **self._not_found(days_old=NOT_FOUND_TTL_DAYS, deferred_query="beans", deferred_reason="impossible"),
            "usda_query": "beans", "left_over": 1,
        })

        assert get_food_match(self.FOOD, "beans", None, db, "fake-key")["usda_name"] == "Beans, raw"

        [entry] = db.all()
        assert (entry["deferred_query"], entry["deferred_reason"]) == ("beans", "impossible")
        assert "not_found" not in entry and entry["usda_fdc_id"] == 501
        assert "left_over" not in entry

    def test_expired_record_whose_refresh_fails_keeps_its_answer(self, mocker, tmp_path):
        expired = self._not_found(days_old=NOT_FOUND_TTL_DAYS + 5)
        db = self._db(tmp_path, expired)
        mocker.patch("omni_pilot.enricher.get_food_candidates", return_value=([], False))

        # USDA could not be asked; its last answer still stands.
        assert get_food_match(self.FOOD, self.QUERY, None, db, "fake-key") == "not_in_usda"

        assert db.all() == [expired]

    def test_query_empty_after_cleaning_is_not_in_usda(self, mocker, tmp_path):
        mock_get = mocker.patch("omni_pilot.enricher._SESSION.get")
        db = self._db(tmp_path)

        assert get_food_match("Slash", "/", None, db, "fake-key") == "not_in_usda"

        mock_get.assert_not_called()
        assert db.all()[0]["not_found"] is True

    def test_outdated_not_found_record_is_looked_up_again(self, tmp_path):
        db = self._db(tmp_path, self._not_found(match_version=MATCH_VERSION - 1))
        assert looked_up_again(self.FOOD, db) is True

    def test_expired_not_found_record_is_looked_up_again(self, tmp_path):
        db = self._db(tmp_path, self._not_found(days_old=NOT_FOUND_TTL_DAYS))
        assert looked_up_again(self.FOOD, db) is True

    def test_fresh_not_found_record_is_reused(self, tmp_path):
        db = self._db(tmp_path, self._not_found())
        assert looked_up_again(self.FOOD, db) is False


class TestEnrichAllFoods:
    def test_skips_foods_mapped_to_skip(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        mappings = {"Quick Add": "skip", "Boiled Eggs": "boiled egg"}
        mock_match = mocker.patch("omni_pilot.enricher.get_food_match")
        mock_match.return_value = {
            "per_100g": {"vitamin_a_mcg": 149.0}, "usda_name": "Egg", "confidence": "good", "macro_distance": 0.01,
            "usda_macros": None,
        }

        result = enrich_all_foods(["Quick Add", "Boiled Eggs"], mappings, {}, db, "fake-key")

        assert result["skipped"] == {"Quick Add"}
        assert result["not_in_usda"] == set()
        assert result["lookup_failed"] == set()
        assert "Quick Add" not in result["profiles"]
        assert result["profiles"]["Boiled Eggs"] == {"vitamin_a_mcg": 149.0}
        # get_food_match should only be called for Boiled Eggs
        mock_match.assert_called_once()

    def test_food_usda_does_not_have_is_not_in_usda(self, mocker, tmp_path):
        # Only the network seam is faked, so the real get_food_match and
        # enrich_all_foods produce the shape the pipeline actually sees.
        db = TinyDB(str(tmp_path / "test_db.json"))
        mocker.patch("omni_pilot.enricher.search_usda", return_value=[])

        result = enrich_all_foods(["Lachs"], {"Lachs": "salmon"}, {}, db, "fake-key")

        assert result["not_in_usda"] == {"Lachs"}
        assert result["lookup_failed"] == set()
        assert result["skipped"] == set()
        assert "Lachs" not in result["profiles"]

    def test_failed_usda_request_is_lookup_failed(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        mocker.patch("omni_pilot.enricher.search_usda", return_value=None)

        result = enrich_all_foods(["Lachs"], {"Lachs": "salmon"}, {}, db, "fake-key")

        assert result["lookup_failed"] == {"Lachs"}
        assert result["not_in_usda"] == set()
        assert result["skipped"] == set()

    @pytest.mark.parametrize("mappings", [{}, {"Test Beans": ""}, {"Test Tea": "tea"}])
    def test_a_food_without_a_lookup_text_is_never_searched(self, usda, db, mappings):
        # Its own name would find nothing and read as "give it a recipe", or find a wrong food
        result = enrich_all_foods(["Test Beans"], mappings, {}, db, "fake-key")

        assert (result["untranslated"], usda.sent) == ({"Test Beans"}, [])
        assert result["not_in_usda"] == result["lookup_failed"] == set()
        assert result["profiles"] == {}
        assert db.all() == []

    @pytest.mark.parametrize("entry", [
        {"not_found": True, "last_updated": str(date.today())},
        {"usda_fdc_id": 5, "per_100g": {}},
        {"usda_fdc_id": 5, "per_100g": {}, "reviewed_fdc_id": 6},
        {"usda_fdc_id": 5, "per_100g": {}, "reviewed_fdc_id": 5, "usda_query": "beans"},
        {"usda_fdc_id": 5, "per_100g": None, "reviewed_fdc_id": 5},
        {"usda_fdc_id": 5, "per_100g": {}, "reviewed_fdc_id": 5, "not_found": True, "last_updated": "2020-01-01"},
    ], ids=["not found", "not approved", "approved for another match", "of another text", "damaged", "found no more"])
    def test_a_food_without_a_lookup_text_needs_an_approved_match_of_its_own_name(self, usda, db, entry):
        db.insert({"original_name": "Test Beans", "usda_query": "Test Beans", "match_version": MATCH_VERSION, **entry})
        before = db.all()

        result = enrich_all_foods(["Test Beans"], {}, {}, db, "fake-key")

        assert (result["untranslated"], result["profiles"], usda.sent) == ({"Test Beans"}, {}, [])
        assert db.all() == before

    def test_an_approved_match_of_its_own_name_needs_no_lookup_text(self, usda, db):
        db.insert({
            "original_name": "Test Beans", "usda_query": "Test Beans", "usda_fdc_id": 5, "reviewed_fdc_id": 5,
            "per_100g": {"iron_mg": 2.0, "retinol_mcg": None}, "match_version": 0,
        })

        result = enrich_all_foods(["Test Beans"], {}, {}, db, "fake-key")

        assert result["profiles"] == {"Test Beans": {"iron_mg": 2.0, "retinol_mcg": None}}
        assert (result["untranslated"], usda.sent) == (set(), [])

    def test_skip_wins_over_a_not_found_record(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        db.insert({
            "original_name": "Lachs", "usda_query": "salmon", "not_found": True,
            "match_version": MATCH_VERSION, "last_updated": "2026-10-01",
        })
        mock_search = mocker.patch("omni_pilot.enricher.search_usda")

        result = enrich_all_foods(["Lachs"], {"Lachs": "skip"}, {}, db, "fake-key")

        assert result["skipped"] == {"Lachs"}
        assert result["not_in_usda"] == set()
        mock_search.assert_not_called()

    def test_profiles_never_contain_none(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        mocker.patch("omni_pilot.enricher.search_usda", return_value=[])
        mappings = {"Quick Add": "skip", "Lachs": "salmon"}

        result = enrich_all_foods(["Quick Add", "Lachs"], mappings, {}, db, "fake-key")

        # Neither outcome may leak into profiles as a None value — that
        # overloading is what made the two indistinguishable.
        assert None not in result["profiles"].values()
        assert result["profiles"] == {}

    def test_uses_the_lookup_text_and_logged_macros(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        mock_match = mocker.patch("omni_pilot.enricher.get_food_match")
        mock_match.return_value = {
            "per_100g": {"vitamin_a_mcg": 149.0}, "usda_name": "Egg", "confidence": "good", "macro_distance": 0.01,
            "usda_macros": None,
        }

        enrich_all_foods(["Boiled Eggs"], {"Boiled Eggs": "egg"}, {"Boiled Eggs": EGG_LOGGED}, db, "fake-key")

        mock_match.assert_called_once_with("Boiled Eggs", "egg", EGG_LOGGED, db, "fake-key", None, mocker.ANY)

    def test_weak_match_is_counted_and_listed_as_low_confidence(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        mocker.patch("omni_pilot.enricher.get_food_candidates", return_value=([
            _candidate(1, "Cheese, feta", 14.2, 21.5, 3.9),
        ], True))
        # A feta salad: far fewer calories than feta itself.
        logged = {"Salzlakenkaese salat": {"kcal": 54.0, "protein_g": 4.0, "fat_g": 3.0, "carbs_g": 2.0}}

        result = enrich_all_foods(
            ["Salzlakenkaese salat"], {"Salzlakenkaese salat": "cheese, feta"}, logged, db, "fake-key"
        )

        assert "Salzlakenkaese salat" in result["profiles"]
        weak = result["low_confidence"]["Salzlakenkaese salat"]
        assert weak["usda_name"] == "Cheese, feta"
        assert weak["macro_distance"] > 1.0

    def test_good_match_is_not_low_confidence(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        mocker.patch("omni_pilot.enricher.get_food_candidates", return_value=([
            _candidate(2, "Egg, whole, cooked, hard-boiled", 12.6, 10.6, 1.1),
        ], True))

        result = enrich_all_foods(
            ["Boiled Eggs"], {"Boiled Eggs": "egg, whole, cooked, hard-boiled"}, {"Boiled Eggs": EGG_LOGGED},
            db, "fake-key",
        )

        assert result["low_confidence"] == {}


TOMATO_HIT = _usda_hit(1, "Tomatoes, red, ripe, raw", 0.88, 0.2, 3.89, vitamin_a=42.0)
MOZZARELLA_HIT = _usda_hit(2, "Cheese, mozzarella, whole milk", 22.2, 22.1, 2.4, vitamin_a=179.0)
CAPRESE_FOODS = {
    "recipes": {
        "caprese": {
            "name": "caprese",
            "foods": ["Salat Caprese", "Caprese to go"],
            "ingredients": [{"fdc_id": 1, "share": 0.75}, {"fdc_id": 2, "share": 0.25}],
        },
    },
    "by_food": {"Salat Caprese": "caprese", "Caprese to go": "caprese"},
}
CAPRESE_LOGGED = {"kcal": 74.0, "protein_g": 4.9, "fat_g": 4.2, "carbs_g": 3.0}


class TestEnrichCustomFoods:
    @pytest.fixture(autouse=True)
    def ingredients(self, usda):
        usda.foods = {1: _abridged(TOMATO_HIT), 2: _abridged(MOZZARELLA_HIT)}

    def test_custom_food_is_built_from_its_recipe_without_searching(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        mock_search = mocker.patch("omni_pilot.enricher.search_usda")

        result = enrich_all_foods(["Salat Caprese"], {}, {}, db, "fake-key", custom_foods=CAPRESE_FOODS)

        assert result["profiles"] == {}
        match = result["custom"]["Salat Caprese"]
        assert match["recipe"] == "caprese"
        assert [(p["share"], p["usda_name"]) for p in match["parts"]] == [
            (0.75, "Tomatoes, red, ripe, raw"),
            (0.25, "Cheese, mozzarella, whole milk"),
        ]
        assert match["parts"][1]["per_100g"]["vitamin_a_mcg"] == 179.0
        mock_search.assert_not_called()

    def test_recipe_overrides_skip_and_usda_mappings(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        mock_match = mocker.patch("omni_pilot.enricher.get_food_match")
        mappings = {"Salat Caprese": "skip", "Caprese to go": "caprese salad"}

        result = enrich_all_foods(
            ["Caprese to go", "Salat Caprese"], mappings, {}, db, "fake-key", custom_foods=CAPRESE_FOODS,
        )

        assert set(result["custom"]) == {"Salat Caprese", "Caprese to go"}
        assert result["skipped"] == set()
        mock_match.assert_not_called()

    def test_unavailable_ingredient_makes_every_food_of_the_recipe_lookup_failed(self, usda, db):
        usda.answers = {2: 500}

        result = enrich_all_foods(
            ["Caprese to go", "Salat Caprese"], {}, {}, db, "fake-key", custom_foods=CAPRESE_FOODS,
        )

        assert result["lookup_failed"] == {"Salat Caprese", "Caprese to go"}
        assert result["not_in_usda"] == set()
        assert result["custom"] == {}
        # The failing ID is asked for once per run, not once per food
        assert usda.sent == [(1, 2), 2]

    def test_shared_ingredients_are_fetched_once(self, usda, db):
        custom = {
            "recipes": {
                **CAPRESE_FOODS["recipes"],
                "tomato_salad": {
                    "name": "tomato_salad", "foods": ["Tomatensalat"], "ingredients": [{"fdc_id": 1, "share": 1.0}],
                },
            },
            "by_food": {**CAPRESE_FOODS["by_food"], "Tomatensalat": "tomato_salad"},
        }

        enrich_all_foods(
            ["Caprese to go", "Salat Caprese", "Tomatensalat"], {}, {}, db, "fake-key", custom_foods=custom,
        )

        assert usda.sent == [(1, 2)]

    def test_macro_check_is_per_food(self, db):
        result = enrich_all_foods(
            ["Caprese to go", "Salat Caprese"], {}, {"Salat Caprese": CAPRESE_LOGGED}, db, "fake-key",
            custom_foods=CAPRESE_FOODS,
        )

        # Recipe per 100 g: P 6.21, F 5.675, C 3.5175 (the fixtures have no fiber)
        expected = (4 * 1.31 + 9 * 1.475 + 4 * 0.5175) / 74.0
        assert result["custom"]["Salat Caprese"]["macro_distance"] == pytest.approx(expected)
        # No logged macros: not checked
        assert result["custom"]["Caprese to go"]["macro_distance"] is None

    def test_badly_matching_recipe_is_counted_but_not_low_confidence(self, db):
        logged = {"Salat Caprese": {"kcal": 300.0, "protein_g": 30.0, "fat_g": 20.0, "carbs_g": 1.0}}

        result = enrich_all_foods(["Salat Caprese"], {}, logged, db, "fake-key", custom_foods=CAPRESE_FOODS)

        assert result["custom"]["Salat Caprese"]["macro_distance"] > GOOD_DISTANCE
        assert result["low_confidence"] == {}

    def test_recipe_wins_over_a_not_found_record(self, db):
        db.insert({
            "original_name": "Salat Caprese", "usda_query": "Salat Caprese", "not_found": True,
            "match_version": MATCH_VERSION, "last_updated": "2026-10-01",
        })

        result = enrich_all_foods(["Salat Caprese"], {}, {}, db, "fake-key", custom_foods=CAPRESE_FOODS)

        assert result["custom"]["Salat Caprese"]["recipe"] == "caprese"
        assert result["not_in_usda"] == set()

    def test_without_custom_foods_nothing_is_custom(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        mocker.patch("omni_pilot.enricher.search_usda", return_value=[])

        result = enrich_all_foods(["Salat Caprese"], {"Salat Caprese": "caprese"}, {}, db, "fake-key")

        assert result["custom"] == {}
        assert result["not_in_usda"] == {"Salat Caprese"}


KINGS = LoggedTotals(kcal=930.0, protein_g=53.0, fat_g=56.0, carbs_g=54.0)
KINGS_QUERY = "fast foods, cheeseburger"
DOUBLE_CB = _candidate(7, "Fast foods, cheeseburger; double, regular patty; with condiments", 16.2, 16.2, 18.0)
DOUBLE_CB_MACROS = {"protein_g": 16.2, "fat_g": 16.2, "carbs_g": 18.0, "fiber_g": None}


class TestPlaceholderMatching:
    def _entry(self, **fields) -> dict:
        return {
            "original_name": "King's", "usda_query": KINGS_QUERY, "usda_name": DOUBLE_CB["description"],
            "usda_fdc_id": 7, "per_100g": {"vitamin_a_mcg": 1.0}, "confidence": "good", "macro_distance": 0.04,
            "usda_macros": DOUBLE_CB_MACROS, "match_version": MATCH_VERSION, **fields,
        }

    def _candidates(self, mocker, candidates=(DOUBLE_CB,), complete=True):
        return mocker.patch(
            "omni_pilot.enricher.get_food_candidates", return_value=(list(candidates), complete),
        )

    def test_pick_with_totals_caches_matched_by_proportions(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        self._candidates(mocker)

        match = get_food_match("King's", KINGS_QUERY, None, db, "fake-key", totals=KINGS)

        assert match["confidence"] == "good"
        assert match["usda_macros"] == DOUBLE_CB_MACROS
        [entry] = db.all()
        assert entry["matched_by"] == "proportions"

    def test_pick_without_totals_caches_matched_by_per_100g(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        self._candidates(mocker)

        get_food_match("King's", KINGS_QUERY, {"kcal": 250.0, "protein_g": 16.0, "fat_g": 16.0, "carbs_g": 18.0},
                       db, "fake-key")

        [entry] = db.all()
        assert entry["matched_by"] == "per_100g"

    def test_entry_without_matched_by_is_reused_for_known_weight(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        db.insert(self._entry())
        mock_candidates = self._candidates(mocker)

        match = get_food_match("King's", KINGS_QUERY, None, db, "fake-key")

        assert match["usda_macros"] == DOUBLE_CB_MACROS
        mock_candidates.assert_not_called()

    def test_per_100g_entry_is_repicked_when_weight_unknown(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        db.insert(self._entry())
        mock_candidates = self._candidates(mocker)

        get_food_match("King's", KINGS_QUERY, None, db, "fake-key", totals=KINGS)

        mock_candidates.assert_called_once()
        [entry] = db.all()
        assert entry["matched_by"] == "proportions"

    def test_proportions_entry_is_repicked_when_weight_becomes_known(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        db.insert(self._entry(matched_by="proportions"))
        mock_candidates = self._candidates(mocker)

        get_food_match("King's", KINGS_QUERY, None, db, "fake-key")

        mock_candidates.assert_called_once()
        [entry] = db.all()
        assert entry["matched_by"] == "per_100g"

    def test_matching_matched_by_is_reused(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        db.insert(self._entry(matched_by="proportions"))
        mock_candidates = self._candidates(mocker)

        get_food_match("King's", KINGS_QUERY, None, db, "fake-key", totals=KINGS)

        mock_candidates.assert_not_called()

    def test_failed_mode_repick_keeps_entry_with_macros(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        db.insert(self._entry())
        self._candidates(mocker, candidates=(), complete=False)

        match = get_food_match("King's", KINGS_QUERY, None, db, "fake-key", totals=KINGS)

        assert match["confidence"] == "unverified"
        assert match["usda_macros"] == DOUBLE_CB_MACROS
        assert db.all() == [self._entry()]

    def test_mode_repick_keeps_reviewed_fdc_id(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        db.insert(self._entry(reviewed_fdc_id=6))
        self._candidates(mocker)

        get_food_match("King's", KINGS_QUERY, None, db, "fake-key", totals=KINGS)

        [entry] = db.all()
        assert (entry["matched_by"], entry["reviewed_fdc_id"]) == ("proportions", 6)

    def test_a_match_made_the_other_way_is_looked_up_again(self, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        db.insert(self._entry())
        assert looked_up_again("King's", db) is False
        assert looked_up_again("King's", db, weight_unknown=True) is True

    def test_enrich_passes_totals_and_exposes_matched_macros(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        self._candidates(mocker)

        result = enrich_all_foods(
            ["King's"], {"King's": KINGS_QUERY}, {}, db, "fake-key", weight_unknown={"King's": KINGS},
        )

        assert "King's" in result["profiles"]
        assert result["low_confidence"] == {}
        assert result["matched_macros"] == {"King's": DOUBLE_CB_MACROS}

    def test_matched_macros_for_custom_foods(self, usda, db):
        usda.foods = {1: _abridged(TOMATO_HIT), 2: _abridged(MOZZARELLA_HIT)}

        result = enrich_all_foods(["Salat Caprese"], {}, {}, db, "fake-key", custom_foods=CAPRESE_FOODS)

        assert result["matched_macros"]["Salat Caprese"] == pytest.approx(recipe_macros([
            (0.75, {"protein_g": 0.88, "fat_g": 0.2, "carbs_g": 3.89, "fiber_g": None}),
            (0.25, {"protein_g": 22.2, "fat_g": 22.1, "carbs_g": 2.4, "fiber_g": None}),
        ]))
        assert result["custom"]["Salat Caprese"]["weight_unknown"] is False

    def test_custom_food_with_unknown_weight_gets_fitted_distance(self, usda, db):
        usda.foods = {1: _abridged(TOMATO_HIT), 2: _abridged(MOZZARELLA_HIT)}
        totals = LoggedTotals(kcal=500.0, protein_g=25.0, fat_g=30.0, carbs_g=30.0)

        result = enrich_all_foods(
            ["Salat Caprese"], {}, {}, db, "fake-key", custom_foods=CAPRESE_FOODS,
            weight_unknown={"Salat Caprese": totals},
        )

        match = result["custom"]["Salat Caprese"]
        assert match["weight_unknown"] is True
        assert match["macro_distance"] == pytest.approx(
            fitted_distance(totals, result["matched_macros"]["Salat Caprese"])
        )


class TestMissingRetinol:
    """Cache entries written before retinol was stored get it by their USDA ID."""

    LIVER_QUERY = "beef, liver, raw"

    def _entry(self, **extra) -> dict:
        return {
            "original_name": "Rinderleber",
            "usda_query": self.LIVER_QUERY,
            "usda_name": "Beef, variety meats and by-products, liver, raw",
            "usda_fdc_id": 171140,
            "usda_dataset": "SR Legacy",
            "per_100g": {"vitamin_a_mcg": 4968.0, "iron_mg": 4.9},
            "confidence": "good",
            "macro_distance": 0.02,
            "usda_macros": {"protein_g": 20.4, "fat_g": 3.6, "carbs_g": 3.9, "fiber_g": None},
            "matched_by": "per_100g",
            "match_version": MATCH_VERSION,
            "last_updated": "2026-10-01",
            "reviewed_fdc_id": 171140,
            "deferred_reason": "impossible",
            **extra,
        }

    LIVER_LOGGED = {"kcal": 135.0, "protein_g": 20.4, "fat_g": 3.6, "carbs_g": 3.9}

    def test_reused_match_without_retinol_is_filled_by_usda_id(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        db.insert(self._entry())
        before = db.all()[0]
        fetch = mocker.patch(
            "omni_pilot.enricher.fetch_usda_food_or_miss",
            return_value=_usda_hit(171140, "Beef liver", nutrients={"319": 4968.0}),
        )
        mock_candidates = mocker.patch("omni_pilot.enricher.get_food_candidates")

        match = get_food_match("Rinderleber", self.LIVER_QUERY, self.LIVER_LOGGED, db, "k")

        fetch.assert_called_once_with(171140, "k", None)
        mock_candidates.assert_not_called()
        assert match["per_100g"]["retinol_mcg"] == 4968.0
        assert match["per_100g"]["iron_mg"] == 4.9
        [entry] = db.all()
        assert entry["per_100g"]["retinol_mcg"] == 4968.0
        # Only per_100g changed: the match, its stamp and the marks the app does not write stay
        assert {k: v for k, v in entry.items() if k != "per_100g"} == {
            k: v for k, v in before.items() if k != "per_100g"
        }
        assert {k: v for k, v in entry["per_100g"].items() if k != "retinol_mcg"} == before["per_100g"]

    def test_failed_fill_writes_nothing_and_the_food_is_still_used(self, mocker, tmp_path, caplog):
        db = TinyDB(str(tmp_path / "test_db.json"))
        db.insert(self._entry())
        mocker.patch("omni_pilot.enricher.fetch_usda_food_or_miss", return_value="failed")

        match = get_food_match("Rinderleber", self.LIVER_QUERY, self.LIVER_LOGGED, db, "k")

        assert match != "lookup_failed"
        assert "retinol_mcg" not in match["per_100g"]
        assert db.all() == [self._entry()]
        assert "Rinderleber" in caplog.text

    def test_rate_limited_fill_writes_nothing(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        db.insert(self._entry())
        mocker.patch("omni_pilot.enricher.fetch_usda_food_or_miss", return_value="rate_limited")

        match = get_food_match("Rinderleber", self.LIVER_QUERY, self.LIVER_LOGGED, db, "k")

        assert "retinol_mcg" not in match["per_100g"]
        assert db.all() == [self._entry()]

    def test_gone_id_stores_none_and_is_not_fetched_again(self, mocker, tmp_path, caplog):
        db = TinyDB(str(tmp_path / "test_db.json"))
        db.insert(self._entry())
        fetch = mocker.patch("omni_pilot.enricher.fetch_usda_food_or_miss", return_value="gone")

        match = get_food_match("Rinderleber", self.LIVER_QUERY, self.LIVER_LOGGED, db, "k")

        assert match["per_100g"]["retinol_mcg"] is None
        assert db.all()[0]["per_100g"]["retinol_mcg"] is None
        assert "no longer exists" in caplog.text
        assert "Rinderleber" in caplog.text
        get_food_match("Rinderleber", self.LIVER_QUERY, self.LIVER_LOGGED, db, "k")
        fetch.assert_called_once()

    def test_food_without_a_retinol_figure_stores_none_and_is_not_fetched_again(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        db.insert(self._entry())
        fetch = mocker.patch(
            "omni_pilot.enricher.fetch_usda_food_or_miss", return_value=_usda_hit(171140, "Beef liver")
        )

        for _ in range(2):
            match = get_food_match("Rinderleber", self.LIVER_QUERY, self.LIVER_LOGGED, db, "k")
            assert match["per_100g"]["retinol_mcg"] is None

        assert db.all()[0]["per_100g"]["retinol_mcg"] is None
        fetch.assert_called_once()

    def test_entry_with_retinol_key_even_none_is_not_fetched(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        db.insert(self._entry(per_100g={"vitamin_a_mcg": 1.0, "retinol_mcg": None}))
        fetch = mocker.patch("omni_pilot.enricher.fetch_usda_food_or_miss")

        match = get_food_match("Rinderleber", self.LIVER_QUERY, self.LIVER_LOGGED, db, "k")

        fetch.assert_not_called()
        assert match["per_100g"]["retinol_mcg"] is None

    def test_entry_without_usda_id_is_not_filled(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        entry = self._entry()
        del entry["usda_fdc_id"]
        db.insert(entry)
        fetch = mocker.patch("omni_pilot.enricher.fetch_usda_food_or_miss")

        match = get_food_match("Rinderleber", self.LIVER_QUERY, self.LIVER_LOGGED, db, "k")

        fetch.assert_not_called()
        assert "retinol_mcg" not in match["per_100g"]

    def test_unverified_fallback_is_filled_too(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        db.insert(self._entry(match_version=0, reviewed_fdc_id=5))  # approved for another match
        mocker.patch("omni_pilot.enricher.get_food_candidates", return_value=([], False))
        mocker.patch(
            "omni_pilot.enricher.fetch_usda_food_or_miss",
            return_value=_usda_hit(171140, "Beef liver", nutrients={"319": 4968.0}),
        )

        match = get_food_match("Rinderleber", self.LIVER_QUERY, self.LIVER_LOGGED, db, "k")

        assert match["confidence"] == "unverified"
        assert match["per_100g"]["retinol_mcg"] == 4968.0
        assert db.all()[0]["per_100g"]["retinol_mcg"] == 4968.0
        assert db.all()[0]["match_version"] == 0

    def test_cached_ingredient_without_retinol_is_filled(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        table = db.table("usda_foods")
        table.insert({
            "fdc_id": 171140, "usda_name": "Beef liver", "usda_dataset": "SR Legacy",
            "per_100g": {"vitamin_a_mcg": 4968.0},
            "usda_macros": {"protein_g": 20.4, "fat_g": 3.6, "carbs_g": 3.9, "fiber_g": None},
            "last_updated": "2026-10-01",
        })
        fetch = mocker.patch(
            "omni_pilot.enricher.fetch_usda_food_or_miss",
            return_value=_usda_hit(171140, "Beef liver", nutrients={"319": 4968.0}),
        )

        for _ in range(2):
            result = enrich_all_foods(["A"], {}, {}, db, "k", custom_foods=_recipe_for_a(171140))
            assert result["custom"]["A"]["parts"][0]["per_100g"]["retinol_mcg"] == 4968.0

        fetch.assert_called_once()
        [entry] = table.all()
        assert entry["per_100g"]["retinol_mcg"] == 4968.0
        assert entry["last_updated"] == "2026-10-01"
        assert db.all() == []

    def test_new_match_stores_retinol(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        candidate = _candidate(171140, "Beef, liver, raw", 20.4, 3.6, 3.9)
        candidate["raw"] = _usda_hit(171140, "Beef, liver, raw", 20.4, 3.6, 3.9, nutrients={"319": 4968.0})
        mocker.patch("omni_pilot.enricher.get_food_candidates", return_value=([candidate], True))
        fetch = mocker.patch("omni_pilot.enricher.fetch_usda_food_or_miss")

        match = get_food_match("Rinderleber", self.LIVER_QUERY, self.LIVER_LOGGED, db, "k")

        fetch.assert_not_called()
        assert match["per_100g"]["retinol_mcg"] == 4968.0
        assert db.all()[0]["per_100g"]["retinol_mcg"] == 4968.0


class TestFillRetinol:
    def test_does_not_fetch_when_the_key_is_present_or_the_id_missing(self, mocker, tmp_path):
        db = TinyDB(str(tmp_path / "test_db.json"))
        fetch = mocker.patch("omni_pilot.enricher.fetch_usda_food_or_miss")
        has_key = {"retinol_mcg": None}
        assert fill_retinol(db, Query().x == 1, has_key, 1, "k", "Food") == has_key
        no_key = {"iron_mg": 1.0}
        assert fill_retinol(db, Query().x == 1, no_key, None, "k", "Food") == no_key
        fetch.assert_not_called()

    def test_a_miss_changes_nothing_and_is_logged_with_the_label(self, mocker, tmp_path, caplog):
        db = TinyDB(str(tmp_path / "test_db.json"))
        mocker.patch("omni_pilot.enricher.fetch_usda_food_or_miss", return_value="rate_limited")
        per_100g = {"iron_mg": 1.0}

        assert fill_retinol(db, Query().x == 1, per_100g, 1, "k", "Rinderleber") == per_100g

        assert "Rinderleber" in caplog.text


# json.dumps writes the last two as NaN and Infinity, which Python also reads
UNUSABLE_AMOUNTS = ["x", "", "nan", [1.0], {}, True, float("nan"), float("inf")]
UNKNOWN_UNITS = [*({"unitName": unit} for unit in ("IU", "", None, 5, ["G"])), {}]
TEXTS = {"A": "apple", "B": "bread", "C": "cheese", "D": "dates", "E": "egg"}


class FakeUsda:
    """Answers USDA's requests by search text, USDA ID or a tuple of IDs (a group), and records them.

    An answer is a status, an error to raise, the text of a body, or anything else as JSON. A search
    without one finds one food of that name, and a USDA ID without one is a food with retinol. A group
    without one has all of its foods, except those in `left_out` and those with an answer of their own.
    """

    def __init__(self):
        self.answers: dict[str | int | tuple[int, ...], object] = {}
        self.default: object = None
        self.foods: dict[int, dict] = {}
        self.left_out: set[int] = set()
        self.sent: list[str | int | tuple[int, ...]] = []

    @property
    def groups(self) -> list[tuple[int, ...]]:
        return [asked for asked in self.sent if isinstance(asked, tuple)]

    @property
    def single(self) -> list[int]:
        return [asked for asked in self.sent if isinstance(asked, int)]

    def get(self, url: str, params: dict, headers: dict, timeout: tuple) -> requests.Response:
        if url == USDA_SEARCH_URL:
            text = params["query"]
            return self._answer(url, text, {"foods": [_usda_hit(501, f"{text.capitalize()}, raw")]})
        fdc_id = int(url.rsplit("/", 1)[1])
        return self._answer(url, fdc_id, self._food(fdc_id))

    def post(self, url: str, json: dict, headers: dict, timeout: tuple) -> requests.Response:
        assert (url, json["format"]) == (USDA_FOODS_URL, "abridged")
        known = [fdc_id for fdc_id in json["fdcIds"] if fdc_id not in self.left_out | self.answers.keys()]
        return self._answer(url, tuple(json["fdcIds"]), [self._food(fdc_id) for fdc_id in known])

    def _food(self, fdc_id: int) -> dict:
        return self.foods.get(fdc_id, _usda_food(fdc_id))

    def _answer(self, url: str, asked: str | int | tuple[int, ...], usual: object) -> requests.Response:
        self.sent.append(asked)
        answer = self.answers.get(asked, self.default)
        if answer is None:
            answer = usual
        if isinstance(answer, Exception):
            raise answer
        response = requests.Response()
        response.url = url
        response.status_code = answer if isinstance(answer, int) else 200
        response._content = (answer if isinstance(answer, str) else json.dumps(answer)).encode()
        return response


@pytest.fixture
def usda(mocker):
    fake = FakeUsda()
    mocker.patch("omni_pilot.enricher._SESSION.get", side_effect=fake.get)
    mocker.patch("omni_pilot.enricher._SESSION.post", side_effect=fake.post)
    return fake


@pytest.fixture
def db(tmp_path):
    with TinyDB(str(tmp_path / "test_db.json")) as db:
        yield db


def _old_match(name: str, **extra) -> dict:
    """The cache entry of a food in TEXTS."""
    return {
        "original_name": name, "usda_query": TEXTS[name], "usda_name": "Old match", "usda_fdc_id": 601,
        "per_100g": {"iron_mg": 1.0, "retinol_mcg": 0.0}, "confidence": "good", "macro_distance": 0.01,
        "usda_macros": None, "match_version": MATCH_VERSION, **extra,
    }


def _recipes(**ids_by_food: Collection[int]) -> dict:
    """One recipe per food, with these ingredients."""
    recipes = {
        f"recipe {food}": {
            "name": f"recipe {food}", "foods": [food],
            "ingredients": [{"fdc_id": fdc_id, "share": 1 / len(fdc_ids)} for fdc_id in fdc_ids],
        } for food, fdc_ids in ids_by_food.items()
    }
    return {"recipes": recipes, "by_food": {food: f"recipe {food}" for food in ids_by_food}}


def _recipe_for_a(*fdc_ids: int) -> dict:
    return _recipes(A=fdc_ids)


def _usda_food(fdc_id: int) -> dict:
    """A food with retinol, as USDA gives it by its ID."""
    return {"fdcId": fdc_id, "foodNutrients": [{"number": "319", "amount": 7.0, "unitName": "UG"}]}


def _ingredient(fdc_id: int, **extra) -> dict:
    return {
        "fdc_id": fdc_id, "usda_name": "Old food", "usda_dataset": "SR Legacy", "per_100g": {"retinol_mcg": 1.0},
        "usda_macros": dict.fromkeys(MACROS), **extra,
    }


class TestUsdaRun:
    @pytest.fixture
    def run(self):
        return UsdaRun()

    @pytest.mark.parametrize("failure", [500, 503, requests.Timeout("slow"), requests.ConnectionError("offline")])
    def test_three_failures_in_a_row_stop_the_run(self, usda, db, run, failure):
        usda.default = failure

        result = enrich_all_foods(list("ABCDE"), TEXTS, {}, db, "key", run=run)

        assert (run.stopped, run.failed, len(usda.sent)) == ("failures", set("ABCDE"), 3)
        assert result["lookup_failed"] == set("ABCDE")

    def test_a_run_of_its_own_stops_too(self, usda, db):
        usda.default = 500
        enrich_all_foods(list("ABCDE"), TEXTS, {}, db, "key")
        assert len(usda.sent) == 3

    def test_a_lookup_that_worked_starts_the_count_again(self, usda, db, run):
        usda.answers = {"apple": 500, "bread": 500, "dates": 500, "egg": 500}
        enrich_all_foods(list("ABCDE"), TEXTS, {}, db, "key", run=run)
        assert (run.stopped, run.failed) == (None, {"A", "B", "D", "E"})

    def test_an_answer_from_the_database_does_not_reset_the_count(self, usda, db, run):
        db.insert(_old_match("C"))
        usda.default = 500
        enrich_all_foods(list("ABCD"), TEXTS, {}, db, "key", run=run)
        assert run.stopped == "failures"
        assert run.failed == {"A", "B", "D"}

    @pytest.mark.parametrize(("status", "stopped"), [(429, "rate_limited"), (401, "key_refused"), (403, "key_refused")])
    def test_a_limit_or_a_refused_key_stops_at_once(self, usda, db, run, status, stopped):
        usda.default = status
        enrich_all_foods(list("ABCDE"), TEXTS, {}, db, "key", run=run)
        assert (run.stopped, len(usda.sent), run.failed) == (stopped, 1, set("ABCDE"))

    @pytest.mark.parametrize(("status", "accepted"), [
        (200, True), (400, True), (404, True), (401, False), (403, False), (429, False), (500, False),
        (requests.Timeout("slow"), False),
    ])
    def test_what_an_answer_says_about_the_key(self, usda, run, status, accepted):
        usda.default = None if status == 200 else status
        search_usda("apple", "key", run=run)
        assert run.key_accepted is accepted

    def test_a_key_that_was_accepted_stays_accepted(self, usda, run):
        usda.answers = {"bread": 500}
        search_usda("apple", "key", run=run)
        search_usda("bread", "key", run=run)
        assert run.key_accepted is True

    def test_a_stopped_run_stays_stopped(self, usda, db, run):
        usda.answers = {"apple": 429}
        enrich_all_foods(["A"], TEXTS, {}, db, "key", run=run)
        usda.answers = {}

        enrich_all_foods(["A", "B"], TEXTS, {}, db, "key", run=run)

        assert (run.stopped, usda.sent, run.failed) == ("rate_limited", ["apple"], {"A", "B"})

    def test_refused_lookup_texts_do_not_block_the_foods_after_them(self, usda, db, run):
        usda.answers = {"apple": 400, "bread": 400, "cheese": 400}
        result = enrich_all_foods(list("ABCDE"), TEXTS, {}, db, "key", run=run)
        assert (run.stopped, run.failed) == (None, {"A", "B", "C"})
        assert set(result["profiles"]) == {"D", "E"}

    def test_a_request_that_cannot_be_encoded_fails_only_its_own_food(self, usda, db, run):
        usda.answers = dict.fromkeys(["apple", "bread", "cheese"], UnicodeEncodeError("latin-1", "SECRET", 0, 1, "no"))
        result = enrich_all_foods(list("ABCDE"), TEXTS, {}, db, "key", run=run)
        assert (run.stopped, run.failed) == (None, {"A", "B", "C"})
        assert set(result["profiles"]) == {"D", "E"}

    def test_the_error_of_a_request_that_cannot_be_encoded_holds_nothing_of_it(self, usda, run):
        usda.default = UnicodeEncodeError("latin-1", "SECRET", 0, 1, "no")
        with pytest.raises(requests.RequestException) as error:
            _ask_usda(usda.get, USDA_SEARCH_URL, "key", run, params={"query": "SECRET"})
        assert "SECRET" not in str(error.value)
        assert (error.value.__cause__, error.value.__context__) == (None, None)

    @pytest.mark.parametrize("key", ["made-up\nkey", "made-up-key\n", "made-up\u2013key"])
    def test_a_key_that_cannot_be_sent_is_not_logged(self, mocker, db, run, caplog, key):
        """The errors for all of them quote the key. They come from the real request, before anything is sent."""
        mocker.patch("urllib3.connection.HTTPSConnection.connect", autospec=True,
                     side_effect=lambda connection: setattr(connection, "is_verified", True))  # or urllib3 warns

        result = enrich_all_foods(["A"], TEXTS, {}, db, key, custom_foods=_recipes(B=[11]), run=run)

        assert (result["lookup_failed"], run.failed, run.stopped) == ({"A"}, {"A", 11}, None)
        assert "can't be sent" in caplog.text and "made-up" not in caplog.text

    def test_a_refused_lookup_text_does_not_change_the_count(self, usda, db, run):
        usda.answers = {"apple": 500, "bread": 500, "cheese": 400, "dates": 500}
        enrich_all_foods(list("ABCDE"), TEXTS, {}, db, "key", run=run)
        assert (run.stopped, len(usda.sent)) == ("failures", 4)

    def test_a_lookup_that_was_only_partly_answered_does_not_change_the_count(self, usda, db, run):
        usda.answers = {"apple": 500, "bread": 500, "bean": 400, "dates": 500}
        enrich_all_foods(list("ABCDE"), {**TEXTS, "C": "beans, raw"}, {}, db, "key", run=run)
        assert usda.sent == ["apple", "bread", "beans, raw", "bean", "dates"]
        assert (run.stopped, run.failed) == ("failures", set("ABCDE"))

    def test_a_match_from_one_of_two_searches_counts_as_failed(self, usda, db, run):
        usda.answers = {"bean": 500}
        result = enrich_all_foods(["A"], {"A": "beans, raw"}, {}, db, "key", run=run)
        assert usda.sent == ["beans, raw", "bean"]
        assert result["profiles"].keys() == {"A"} and run.failed == {"A"}

    def test_a_repick_from_one_of_two_searches_is_asked_again(self, usda, db, run):
        # The old match is current, so its match_version must not stay on the new one
        texts, weight_unknown = {"A": "beans, raw"}, {"A": KINGS}
        db.insert(_old_match("A", usda_query="beans, raw", matched_by="per_100g", left_over=1))
        usda.answers = {"bean": 500}
        enrich_all_foods(["A"], texts, {}, db, "key", weight_unknown=weight_unknown, run=run)
        [entry] = db.all()
        assert (entry["usda_fdc_id"], entry["matched_by"], entry["left_over"]) == (501, "proportions", 1)
        assert "match_version" not in entry and run.failed == {"A"}
        assert looked_up_again("A", db, weight_unknown=True) is True

        usda.answers, usda.sent = {}, []
        enrich_all_foods(["A"], texts, {}, db, "key", weight_unknown=weight_unknown, run=run)

        assert (usda.sent, run.failed) == (["beans, raw", "bean"], set())
        assert db.all()[0]["match_version"] == MATCH_VERSION
        assert looked_up_again("A", db, weight_unknown=True) is False

    def test_retinol_that_could_not_be_filled_counts_as_failed(self, usda, db, run):
        db.insert(_old_match("A", per_100g={"iron_mg": 1.0}))
        usda.answers = {601: 500}
        result = enrich_all_foods(["A"], TEXTS, {}, db, "key", run=run)
        assert usda.sent == [601]
        assert result["profiles"].keys() == {"A"} and run.failed == {"A"}

    def test_a_lookup_with_two_failed_requests_counts_once(self, usda, db, run):
        # A new match and the old one's retinol are both asked for, and both fail
        for name in "AB":
            db.insert(_old_match(name, match_version=0, per_100g={"iron_mg": 1.0}))
        usda.default = 500
        enrich_all_foods(["A", "B"], TEXTS, {}, db, "key", run=run)
        assert usda.sent == ["apple", 601, "bread", 601]
        assert (run.stopped, run.failed) == (None, {"A", "B"})

    @pytest.mark.parametrize("answer", [
        "<html>down</html>", "", [], "null", '"foods"', {}, {"foods": None}, {"foods": "none"}, {"foods": {"fdcId": 1}},
        {"foods": ["apple"]}, {"foods": [{"fdcId": 1, "foodNutrients": None}]},
        {"foods": [{"fdcId": 1, "foodNutrients": ["iron"]}]},
        # One unusable hit is enough
        *({"foods": [_usda_hit(501, "Apple, raw"), {**_usda_hit(502, "Apple, dried"), **wrong}]} for wrong in (
            {"fdcId": None}, {"fdcId": [502]}, {"fdcId": True}, {"description": None}, {"dataType": 5},
            {"description": "Apple \ud83e"},
            *({"foodNutrients": [{"nutrientNumber": "303", "value": value, "unitName": "MG"}]}
              for value in UNUSABLE_AMOUNTS),
        )),
        pytest.param('{"foods": [{"fdcId": ' + "9" * 5000 + "}]}", id="a number too long to read"),
    ])
    def test_a_search_answer_that_cannot_be_read_is_a_failed_lookup(self, usda, db, run, answer):
        usda.default = answer

        result = enrich_all_foods(["A"], TEXTS, {}, db, "key", run=run)
        assert (result["lookup_failed"], run.failed, db.all()) == ({"A"}, {"A"}, [])

        enrich_all_foods(list("BCDE"), TEXTS, {}, db, "key", run=run)
        assert (run.stopped, len(usda.sent)) == ("failures", 3)

    @pytest.mark.parametrize("answer", [
        "<html>down</html>", [], "null", {}, {"error": "down"}, {"fdcId": 11}, {"foodNutrients": []},
        {"fdcId": 12, "foodNutrients": []}, {"fdcId": [11], "foodNutrients": []},
        {"fdcId": 11, "foodNutrients": None}, {"fdcId": 11, "foodNutrients": ["iron"]},
        {"fdcId": 11, "foodNutrients": [], "description": None}, {"fdcId": 11, "foodNutrients": [], "dataType": 5},
        *({"fdcId": 11, "foodNutrients": [{"number": "303", "amount": amount, "unitName": "MG"}]}
          for amount in UNUSABLE_AMOUNTS),
    ])
    def test_a_food_answer_that_cannot_be_read_is_a_failed_lookup(self, usda, db, run, answer):
        usda.answers = {11: answer}
        result = enrich_all_foods(["A"], TEXTS, {}, db, "key", custom_foods=_recipe_for_a(11), run=run)
        assert (result["lookup_failed"], run.failed) == ({"A"}, {11})
        assert db.table("usda_foods").all() == []

    @pytest.mark.parametrize("unit", UNKNOWN_UNITS, ids=str)
    def test_an_unknown_unit_in_a_search_is_a_failed_lookup(self, usda, db, run, unit):
        odd = {**_usda_hit(502, "Apple, dried"), "foodNutrients": [{"nutrientNumber": "303", "value": 1.5, **unit}]}
        usda.answers = {"apple": {"foods": [_usda_hit(501, "Apple, raw"), odd]}}
        result = enrich_all_foods(["A"], TEXTS, {}, db, "key", run=run)
        assert (result["lookup_failed"], run.failed, db.all()) == ({"A"}, {"A"}, [])

    @pytest.mark.parametrize("unit", UNKNOWN_UNITS, ids=str)
    def test_an_unknown_unit_of_an_ingredient_is_a_failed_lookup(self, usda, db, run, unit):
        usda.answers = {11: {"fdcId": 11, "foodNutrients": [{"number": "303", "amount": 1.5, **unit}]}}
        result = enrich_all_foods(["A"], TEXTS, {}, db, "key", custom_foods=_recipe_for_a(11), run=run)
        assert (result["lookup_failed"], run.failed) == ({"A"}, {11})
        assert db.table("usda_foods").all() == []

    def test_an_unknown_unit_of_a_macro_is_a_failed_lookup(self, usda, db, run):
        odd = {**_usda_hit(501, "Apple, raw"), "foodNutrients": [
            {"nutrientNumber": "203", "value": 12.0, "unitName": "KJ"},
        ]}
        usda.answers = {"apple": {"foods": [odd]}}
        enrich_all_foods(["A"], TEXTS, {}, db, "key", run=run)
        assert (run.failed, db.all()) == ({"A"}, [])

    def test_nutrients_we_do_not_read_may_have_any_unit(self, usda, db, run):
        others = [("208", 52.0, {"unitName": "KCAL"}), ("324", 40.0, {"unitName": "IU"}), ("255", 85.0, {})]
        hit = _usda_hit(501, "Apple, raw")
        hit["foodNutrients"] += [{"nutrientNumber": number, "value": value, **unit} for number, value, unit in others]
        usda.answers = {"apple": {"foods": [hit]}}
        nutrients = [{"number": number, "amount": value, **unit} for number, value, unit in others]
        usda.foods = {11: {"fdcId": 11, "foodNutrients": nutrients}}
        enrich_all_foods(["B", "A"], {"B": "apple"}, {}, db, "key", custom_foods=_recipe_for_a(11), run=run)
        assert run.failed == set()
        assert [entry["usda_fdc_id"] for entry in db.all()] == [501]
        assert [entry["fdc_id"] for entry in db.table("usda_foods").all()] == [11]

    def test_a_nutrient_without_an_amount_needs_no_unit(self, usda, db, run):
        hit = {**_usda_hit(501, "Apple, raw"), "foodNutrients": [{"nutrientNumber": "303", "value": None}]}
        usda.answers = {"apple": {"foods": [hit]}}
        usda.foods = {11: {"fdcId": 11, "foodNutrients": [{"number": "303"}]}}
        enrich_all_foods(["B", "A"], {"B": "apple"}, {}, db, "key", custom_foods=_recipe_for_a(11), run=run)
        assert run.failed == set()
        for [entry] in (db.all(), db.table("usda_foods").all()):
            assert entry["per_100g"]["iron_mg"] is None

    def test_epa_of_an_ingredient_is_stored_in_mg(self, usda, db, run):
        usda.foods = {11: {"fdcId": 11, "foodNutrients": [{"number": "629", "amount": 0.69, "unitName": "G"}]}}
        enrich_all_foods(["A"], TEXTS, {}, db, "key", custom_foods=_recipe_for_a(11), run=run)
        [entry] = db.table("usda_foods").all()
        assert entry["per_100g"]["epa_mg"] == pytest.approx(690.0)

    def test_an_amount_may_be_text_or_missing(self, usda, db, run):
        usda.answers = {"apple": {"foods": [{**_usda_hit(501, "Apple, raw"), "foodNutrients": [
            {"nutrientNumber": "303", "value": "1.5", "unitName": "MG"},
            {"nutrientNumber": "301", "value": None, "unitName": "MG"},
        ]}]}}
        nutrients = [{"number": "303", "amount": "1.5", "unitName": "MG"},
                     {"number": "301", "amount": None, "unitName": "MG"}]
        usda.foods = {11: {"fdcId": 11, "foodNutrients": nutrients}}
        enrich_all_foods(["B", "A"], {"B": "apple"}, {}, db, "key", custom_foods=_recipe_for_a(11), run=run)
        assert run.failed == set()
        for [entry] in (db.all(), db.table("usda_foods").all()):
            assert (entry["per_100g"]["iron_mg"], entry["per_100g"]["calcium_mg"]) == (1.5, None)

    def test_an_answer_that_is_no_food_fills_no_retinol(self, usda, db, run):
        entry = _old_match("A", per_100g={"iron_mg": 1.0})
        db.insert(entry)
        usda.answers = {601: {"error": "down"}}
        enrich_all_foods(["A"], TEXTS, {}, db, "key", run=run)
        assert (run.failed, db.all()) == ({"A"}, [entry])

    def test_a_failed_ingredient_counts_under_its_id(self, usda, db, run):
        usda.answers = {11: 500}
        result = enrich_all_foods(["A"], TEXTS, {}, db, "key", custom_foods=_recipe_for_a(11, 12), run=run)
        assert (result["lookup_failed"], run.failed) == ({"A"}, {11})

    def test_an_id_usda_does_not_have_is_an_answer(self, usda, db, run):
        # So it resets the count: four IDs fail, but never three in a row
        usda.answers = {11: 500, 12: 500, 13: 404, 14: 500, 15: 500}
        enrich_all_foods(["A"], TEXTS, {}, db, "key", custom_foods=_recipe_for_a(*range(11, 16)), run=run)
        assert (run.stopped, run.failed, run.gone) == (None, {11, 12, 14, 15}, {13})

    def test_a_lookup_that_works_later_no_longer_counts_as_failed(self, usda, db, run):
        usda.answers = {"apple": 500, "bread": 500}
        enrich_all_foods(["A", "B"], TEXTS, {}, db, "key", run=run)
        assert run.failed == {"A", "B"}
        usda.answers = {}
        db.insert(_old_match("B"))

        enrich_all_foods(["A", "B"], TEXTS, {}, db, "key", run=run)

        assert (usda.sent, run.failed) == (["apple", "bread", "apple"], set())

    def test_a_stopped_run_sends_nothing(self, usda, db):
        run = UsdaRun(stopped="no_key")
        db.insert(_old_match("B"))
        result = enrich_all_foods(["A", "B"], TEXTS, {}, db, "", run=run)
        assert (usda.sent, run.failed, run.stopped) == ([], {"A"}, "no_key")
        assert result["profiles"].keys() == {"B"}

    def test_a_run_whose_time_is_up_sends_nothing_more(self, usda, db):
        run = UsdaRun(time_is_up=lambda: len(usda.sent) >= 2)
        db.insert(_old_match("D"))
        result = enrich_all_foods(list("ABCD"), TEXTS, {}, db, "key", run=run)
        assert (usda.sent, run.failed, run.stopped) == (["apple", "bread"], {"C"}, "time")
        assert result["profiles"].keys() == {"A", "B", "D"}


class TestApprovedMatches:
    @staticmethod
    def _approved(**extra) -> dict:
        return _old_match("A", reviewed_fdc_id=601, **extra)

    @pytest.mark.parametrize("old", [
        {"match_version": 0}, {"match_version": None}, {"matched_by": "proportions"}, {"confidence": "weak"},
    ])
    def test_an_approved_match_is_never_picked_again(self, usda, db, old):
        db.insert(self._approved(**old))
        before = db.all()

        match = get_food_match("A", "apple", None, db, "key")

        assert match["usda_name"] == "Old match"
        assert match["confidence"] == old.get("confidence", "good")  # not "unverified"
        assert (usda.sent, db.all()) == ([], before)
        assert looked_up_again("A", db) is False

    def test_an_approved_match_stays_when_every_weight_becomes_a_placeholder(self, usda, db):
        db.insert(self._approved())
        assert looked_up_again("A", db, weight_unknown=True) is False
        assert get_food_match("A", "apple", None, db, "key", totals=KINGS)["usda_name"] == "Old match"
        assert usda.sent == []

    def test_a_mark_for_another_match_does_not_protect(self, usda, db):
        db.insert(_old_match("A", usda_fdc_id=2, reviewed_fdc_id=1, match_version=0))
        assert looked_up_again("A", db) is True

        assert get_food_match("A", "apple", None, db, "key")["usda_name"] == "Apple, raw"
        assert usda.sent == ["apple"]

    def test_a_new_lookup_text_replaces_an_approved_match(self, usda, db):
        db.insert(self._approved(deferred_reason="no_macros"))

        assert get_food_match("A", "bread", None, db, "key")["usda_name"] == "Bread, raw"

        [entry] = db.all()
        assert (entry["usda_query"], entry["usda_fdc_id"]) == ("bread", 501)
        assert not entry.keys() & set(PERSON_MARKS)

    def test_retinol_is_filled_into_an_approved_match(self, usda, db):
        db.insert(self._approved(per_100g={"iron_mg": 1.0}, match_version=0))

        match = get_food_match("A", "apple", None, db, "key")

        assert match["per_100g"] == {"iron_mg": 1.0, "retinol_mcg": 7.0}
        assert usda.sent == [601]  # only the food itself, no search
        assert db.all() == [self._approved(per_100g=match["per_100g"], match_version=0)]


class TestDamagedEntries:
    DAMAGE = [
        {"per_100g": None}, {"per_100g": {"iron_mg": "x"}}, {"usda_macros": 5}, {"usda_fdc_id": "x"},
        {"confidence": ["good"]}, {"macro_distance": "x"},
    ]

    @pytest.mark.parametrize("damage", DAMAGE, ids=str)
    def test_a_damaged_match_is_looked_up_again(self, usda, db, damage):
        db.insert(_old_match("A", **damage, left_over=1, deferred_fdc_id=601))
        assert looked_up_again("A", db) is True

        result = enrich_all_foods(["A"], TEXTS, {}, db, "key")

        assert (usda.sent, result["profiles"].keys()) == (["apple"], {"A"})
        [entry] = db.all()
        assert (entry["usda_name"], entry["usda_fdc_id"], entry["deferred_fdc_id"]) == ("Apple, raw", 501, 601)
        assert "left_over" not in entry
        assert is_usable_match(entry) and looked_up_again("A", db) is False

    @pytest.mark.parametrize("damage", DAMAGE, ids=str)
    def test_a_damaged_match_is_no_answer_when_the_lookup_fails(self, usda, db, damage):
        entry = _old_match("A", **damage)
        db.insert(entry)
        usda.default = 500

        result = enrich_all_foods(["A"], TEXTS, {}, db, "key")

        assert (result["lookup_failed"], result["profiles"], db.all()) == ({"A"}, {}, [entry])

    def test_a_damaged_match_usda_no_longer_finds_becomes_a_not_found_record(self, usda, db):
        db.insert(_old_match("A", per_100g=None, reviewed_fdc_id=601))
        usda.default = {"foods": []}

        assert get_food_match("A", "apple", None, db, "key") == "not_in_usda"

        assert db.all() == [{
            "original_name": "A", "usda_query": "apple", "not_found": True, "match_version": MATCH_VERSION,
            "last_updated": str(date.today()), "reviewed_fdc_id": 601,
        }]

    def test_an_approved_match_that_is_damaged_is_looked_up_again(self, usda, db):
        db.insert(_old_match("A", per_100g=None, reviewed_fdc_id=601))
        assert looked_up_again("A", db) is True
        assert get_food_match("A", "apple", None, db, "key")["usda_name"] == "Apple, raw"
        assert db.all()[0]["reviewed_fdc_id"] == 601  # a mark for another match by now

    def test_a_damaged_match_replaced_from_one_of_two_searches_is_retried(self, usda, db):
        db.insert(_old_match("A", usda_query="beans, raw", per_100g=None))
        usda.answers = {"bean": 500}
        get_food_match("A", "beans, raw", None, db, "key")
        assert looked_up_again("A", db) is True

    @pytest.mark.parametrize("version", ["x", None, [1]])
    def test_a_match_version_that_is_no_number_is_an_old_one(self, usda, db, version):
        entry = _old_match("A", match_version=version)
        db.insert(entry)
        assert looked_up_again("A", db) is True

        usda.default = 500
        match = get_food_match("A", "apple", None, db, "key")
        assert (match["usda_name"], match["confidence"], db.all()) == ("Old match", "unverified", [entry])

        usda.default = None
        assert get_food_match("A", "apple", None, db, "key")["usda_name"] == "Apple, raw"
        assert db.all()[0]["match_version"] == MATCH_VERSION

    def test_a_match_with_some_macros_or_without_a_name_is_used(self, usda, db):
        db.insert(_old_match("A", usda_macros={"protein_g": 3.0}, usda_name=None, confidence="weak"))

        result = enrich_all_foods(["A"], TEXTS, {}, db, "key")

        assert usda.sent == []
        assert result["matched_macros"]["A"] == {"protein_g": 3.0, "fat_g": None, "carbs_g": None, "fiber_g": None}
        assert result["low_confidence"]["A"]["usda_name"] == ""

    @pytest.mark.parametrize("damage", [
        {"per_100g": None}, {"per_100g": {"iron_mg": "x"}}, {"usda_macros": None}, {"usda_macros": {"protein_g": 1}},
        {"usda_name": 5},
    ], ids=str)
    def test_a_damaged_ingredient_is_fetched_again(self, usda, db, damage):
        table = db.table("usda_foods")
        damaged = _ingredient(11, **damage)
        table.insert(damaged)

        usda.default = 500
        result = enrich_all_foods(["A"], TEXTS, {}, db, "key", custom_foods=_recipe_for_a(11))
        assert (result["lookup_failed"], table.all()) == ({"A"}, [damaged])

        usda.default = None
        result = enrich_all_foods(["A"], TEXTS, {}, db, "key", custom_foods=_recipe_for_a(11))
        assert (result["custom"].keys(), usda.sent) == ({"A"}, [(11,), (11,)])
        [entry] = table.all()
        assert entry["per_100g"]["retinol_mcg"] == 7.0 and is_usable_ingredient(entry)

    def test_an_ingredient_without_a_name_or_dataset_is_used(self, usda, db):
        entry = _ingredient(11)
        del entry["usda_name"], entry["usda_dataset"]
        db.table("usda_foods").insert(entry)

        result = enrich_all_foods(["A"], TEXTS, {}, db, "key", custom_foods=_recipe_for_a(11))

        [part] = result["custom"]["A"]["parts"]
        assert (part["usda_name"], usda.sent) == ("", [])


class TestOldUnits:
    """Entries from before the keys said the unit have EPA and DHA in grams, under keys that end in _mg."""

    OLD = {"iron_mg": 1.0, "retinol_mcg": 0.0, "omega3_epa_mg": 0.69, "omega3_dha_mg": None}
    NEW = {"iron_mg": 1.0, "retinol_mcg": 0.0, "epa_mg": pytest.approx(690.0), "dha_mg": None}

    @pytest.fixture
    def run(self):
        return UsdaRun()

    def test_every_stored_entry_is_converted_without_a_request(self, usda, db, run):
        approved = _old_match("A", reviewed_fdc_id=601, match_version=1, last_updated="2026-01-05", per_100g=self.OLD)
        not_asked_for = _old_match("B", per_100g=self.OLD)
        not_found = {"original_name": "C", "usda_query": "cheese", "not_found": True, "last_updated": "2026-01-05"}
        db.insert_multiple([approved, not_asked_for, not_found])
        ingredient = _ingredient(11, per_100g=self.OLD, last_updated="2026-01-05")
        db.table("usda_foods").insert(ingredient)

        result = enrich_all_foods(["A"], TEXTS, {}, db, "key", run=run)

        assert (usda.sent, run.failed) == ([], set())
        assert db.all() == [{**approved, "per_100g": self.NEW}, {**not_asked_for, "per_100g": self.NEW}, not_found]
        assert db.table("usda_foods").all() == [{**ingredient, "per_100g": self.NEW}]
        assert result["profiles"]["A"]["epa_mg"] == pytest.approx(690.0)

    def test_converted_entries_are_not_written_again(self, usda, db, run, mocker):
        db.insert(_old_match("A", per_100g=self.OLD))
        db.table("usda_foods").insert(_ingredient(11, per_100g=self.OLD))
        write = mocker.spy(db.storage, "write")
        enrich_all_foods(["A"], TEXTS, {}, db, "key", run=run)
        assert write.call_count == 2  # once per table

        enrich_all_foods(["A"], TEXTS, {}, db, "key", run=run)

        assert write.call_count == 2

    def test_a_damaged_old_entry_is_looked_up_again(self, usda, db, run):
        db.insert(_old_match("A", per_100g={"omega3_epa_mg": "x"}))
        result = enrich_all_foods(["A"], TEXTS, {}, db, "key", run=run)
        assert (usda.sent, result["profiles"].keys()) == (["apple"], {"A"})
        assert "omega3_epa_mg" not in db.all()[0]["per_100g"]


class TestFetchMissingIngredients:
    @pytest.fixture
    def run(self):
        return UsdaRun()

    @staticmethod
    def _stored(db) -> list[int]:
        return [entry["fdc_id"] for entry in db.table("usda_foods").all()]

    def test_ingredients_are_fetched_20_at_a_time(self, usda, db, run):
        db.table("usda_foods").insert_multiple(_ingredient(fdc_id) for fdc_id in range(1, 6))
        # 50 IDs over three recipes that share some, not in order
        recipes = _recipes(A=range(50, 20, -1), B=range(1, 25), C=[7, 30])

        fetch_missing_ingredients(recipes, db, "key", run)

        assert [len(ids) for ids in usda.groups] == [20, 20, 5] and usda.single == []
        assert [fdc_id for ids in usda.groups for fdc_id in ids] == list(range(6, 51))
        assert self._stored(db) == list(range(1, 51)) and run.failed == set()

    def test_the_request_of_a_group(self, usda, db, run):
        fetch_missing_ingredients(_recipe_for_a(170457, 11), db, "fake-key", run)
        enricher._SESSION.post.assert_called_once_with(
            "https://api.nal.usda.gov/fdc/v1/foods", json={"fdcIds": [11, 170457], "format": "abridged"},
            headers={"X-Api-Key": "fake-key"}, timeout=USDA_TIMEOUT,
        )

    def test_what_is_stored_of_an_ingredient(self, usda, db, run):
        usda.foods = {170457: ABRIDGED_TOMATO}

        fetch_missing_ingredients(_recipe_for_a(170457), db, "key", run)

        [entry] = db.table("usda_foods").all()
        per_100g = entry.pop("per_100g")
        assert entry == {
            "fdc_id": 170457, "usda_name": ABRIDGED_TOMATO["description"], "usda_dataset": "SR Legacy",
            "usda_macros": {"protein_g": 0.88, "fat_g": 0.2, "carbs_g": 3.89, "fiber_g": 1.2},
            "last_updated": str(date.today()),
        }
        assert per_100g.keys() == USDA_NUTRIENT_MAP.keys()
        assert (per_100g["vitamin_k_mcg"], per_100g["b12_cobalamin_mcg"]) == (7.9, None)
        assert db.all() == []

    def test_an_id_the_group_leaves_out_is_asked_for_alone(self, usda, db, run):
        usda.left_out = {12}
        fetch_missing_ingredients(_recipe_for_a(11, 12), db, "key", run)
        assert usda.single == [12] and set(self._stored(db)) == {11, 12} and run.failed == set()

    def test_an_id_usda_does_not_have(self, usda, db, run, caplog):
        usda.answers = {12: 404}

        result = enrich_all_foods(["Test Salad"], {}, {}, db, "key", _recipes(**{"Test Salad": [11, 12]}), run=run)

        assert (run.gone, run.failed, run.stopped) == ({12}, set(), None)
        assert result["lookup_failed"] == {"Test Salad"} and self._stored(db) == [11]
        assert "USDA has no food with FDC ID 12 — check custom_foods.yaml" in caplog.text

    def test_an_id_usda_does_not_have_is_asked_for_once_per_run(self, usda, db, run):
        usda.answers = {12: 404}
        for _ in range(2):
            result = enrich_all_foods(["A"], {}, {}, db, "key", _recipe_for_a(11, 12), run=run)
            assert (result["lookup_failed"], run.gone, run.failed) == ({"A"}, {12}, set())
        assert usda.sent == [(11, 12), 12]

    def test_a_group_usda_answers_with_404_has_no_foods(self, usda, db, run):
        usda.answers = {(11, 12): 404}
        fetch_missing_ingredients(_recipe_for_a(11, 12), db, "key", run)
        # Asked for alone, 11 is there after all
        assert (usda.single, self._stored(db), run.gone, run.failed) == ([11, 12], [11, 12], set(), set())

    def test_a_group_without_any_known_id(self, usda, db, run):
        """USDA answers {} then, not an empty list."""
        usda.answers = {(12, 13): {}, 12: 404, 13: 404}
        fetch_missing_ingredients(_recipe_for_a(12, 13), db, "key", run)
        assert usda.sent == [(12, 13), 12, 13]
        assert (run.gone, run.failed, run.stopped) == ({12, 13}, set(), None)

    def test_a_group_that_worked_starts_the_count_again(self, usda, db, run):
        groups = [tuple(range(start, start + 20)) for start in range(1, 101, 20)]
        usda.answers = {groups[0]: 500, groups[1]: 500, groups[3]: 500, groups[4]: 500}
        fetch_missing_ingredients(_recipe_for_a(*range(1, 101)), db, "key", run)
        assert (run.stopped, usda.sent, self._stored(db)) == (None, groups, list(groups[2]))

    def test_a_failed_group_counts_as_one_failure(self, usda, db, run):
        usda.default = 500
        fetch_missing_ingredients(_recipe_for_a(*range(1, 46)), db, "key", run)
        assert (run.stopped, len(usda.groups), len(run.failed)) == ("failures", 3, 45)
        assert usda.single == []

    def test_a_limit_stops_the_groups_after_it(self, usda, db, run):
        usda.answers = {tuple(range(21, 41)): 429}
        fetch_missing_ingredients(_recipe_for_a(*range(1, 46)), db, "key", run)
        assert (run.stopped, len(usda.sent)) == ("rate_limited", 2)
        assert (self._stored(db), run.failed) == (list(range(1, 21)), set(range(21, 46)))

    @pytest.mark.parametrize("answer", [
        "<html>down</html>", "null", {"error": "down"}, {"fdcId": 11, "foodNutrients": []}, 500,
        requests.Timeout("slow"),
    ])
    def test_a_group_without_a_list_of_foods_failed_as_a_whole(self, usda, db, run, answer):
        usda.answers = {(11, 12): answer}
        fetch_missing_ingredients(_recipe_for_a(11, 12), db, "key", run)
        assert (usda.sent, self._stored(db), run.failed) == ([(11, 12)], [], {11, 12})

    @pytest.mark.parametrize("unusable", [
        None, [], {"error": "down"}, {"fdcId": 12},
        {"fdcId": 12, "foodNutrients": [{"number": "303", "amount": "x", "unitName": "MG"}]},
        {"fdcId": 12, "foodNutrients": [{"number": "303", "amount": 1.5, "unitName": "IU"}]},
    ])
    def test_an_unusable_food_in_a_group_is_asked_for_alone(self, usda, db, run, unusable):
        usda.answers = {(11, 12, 13): [_usda_food(11), unusable, _usda_food(13)]}
        fetch_missing_ingredients(_recipe_for_a(11, 12, 13), db, "key", run)
        assert (usda.sent, self._stored(db), run.failed) == ([(11, 12, 13), 12], [11, 12, 13], set())

    def test_one_bad_id_does_not_block_its_group(self, usda, db, run):
        usda.answers = {(11, 12, 13): 400, 12: 400}
        for _ in range(2):
            fetch_missing_ingredients(_recipe_for_a(11, 12, 13), db, "key", run)
            assert (self._stored(db), run.failed, run.stopped) == ([11, 13], {12}, None)
        # The second time only the bad ID is left
        assert usda.sent == [(11, 12, 13), 11, 12, 13, (12,), 12]

    def test_a_refused_group_does_not_change_the_count(self, usda, db, run):
        groups = [tuple(range(start, start + 20)) for start in range(1, 81, 20)]
        usda.answers = {groups[0]: 500, groups[1]: 500, groups[2]: 400, 41: 500}
        fetch_missing_ingredients(_recipe_for_a(*range(1, 81)), db, "key", run)
        assert (run.stopped, usda.sent) == ("failures", [*groups[:3], 41])

    @pytest.mark.parametrize("status", [429, 401, 403])
    def test_a_stopped_run_asks_for_no_id_alone(self, usda, db, run, status):
        usda.left_out = {12, 13}
        usda.answers = {12: status}
        fetch_missing_ingredients(_recipe_for_a(11, 12, 13), db, "key", run)
        assert (usda.sent, self._stored(db), run.failed) == ([(11, 12, 13), 12], [11], {12, 13})

    def test_a_food_nobody_asked_for_is_ignored(self, usda, db, run):
        usda.answers = {(11,): [_usda_food(11), _usda_food(99)]}
        fetch_missing_ingredients(_recipe_for_a(11), db, "key", run)
        assert (usda.sent, self._stored(db)) == ([(11,)], [11])

    def test_a_group_and_a_single_request_store_the_same(self, usda, db, run):
        usda.foods = {11: {**ABRIDGED_TOMATO, "fdcId": 11}, 12: {**ABRIDGED_TOMATO, "fdcId": 12}}
        usda.left_out = {12}
        fetch_missing_ingredients(_recipe_for_a(11, 12), db, "key", run)
        by_group, alone = db.table("usda_foods").all()
        assert usda.single == [12] and alone == {**by_group, "fdc_id": 12}

    def test_nothing_missing_sends_no_request(self, usda, db, run):
        db.table("usda_foods").insert(_ingredient(11))
        enrich_all_foods(["A"], {}, {}, db, "key", _recipe_for_a(11), run=run)
        assert (usda.sent, self._stored(db)) == ([], [11])

    def test_recipes_nobody_logged_are_fetched_too(self, usda, db, run):
        enrich_all_foods([], {}, {}, db, "key", _recipe_for_a(11), run=run)
        assert self._stored(db) == [11]

    def test_a_stopped_run_fetches_nothing_but_uses_what_is_stored(self, usda, db):
        run = UsdaRun(stopped="no_key")
        db.table("usda_foods").insert(_ingredient(11))
        result = enrich_all_foods(["A", "B"], {}, {}, db, "", _recipes(A=[11], B=[11, 12]), run=run)
        assert (usda.sent, run.failed) == ([], {12})
        assert (result["custom"].keys(), result["lookup_failed"]) == ({"A"}, {"B"})

    def test_an_ingredients_missing_retinol_is_a_lookup_of_its_own(self, usda, db, run):
        db.table("usda_foods").insert_multiple(_ingredient(fdc_id, per_100g={"iron_mg": 1.0}) for fdc_id in (11, 12))
        usda.answers = {12: 500}

        result = enrich_all_foods(["A"], {}, {}, db, "key", _recipe_for_a(11, 12), run=run)

        assert (usda.sent, run.failed) == ([11, 12], {12})
        assert [part["per_100g"].get("retinol_mcg") for part in result["custom"]["A"]["parts"]] == [7.0, None]
