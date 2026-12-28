"""USDA and Gemini as the lookups see them, at the level of HTTP. The only fake for the two."""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from urllib.parse import parse_qs, urlsplit

import requests

from omni_pilot.enricher import USDA_FOOD_URL, USDA_FOODS_URL, USDA_NUTRIENT_MAP, USDA_SEARCH_URL
from tests.helpers import EPA_AND_DHA, usda_unit

_FOOD_URL = re.compile(re.escape(USDA_FOOD_URL.format(fdc_id="")) + r"(\d+)")
_GEMINI_URL = re.compile(r"https://generativelanguage\.googleapis\.com/v1beta/models/[\w.-]+:generateContent")
# How each service refuses a wrong key
_WRONG_KEY = {
    "usda": (403, {"error": {"code": "API_KEY_INVALID", "message": "An invalid api_key was supplied. "
                             "Get one at https://api.nal.usda.gov:443"}}),
    "gemini": (400, {"error": {
        "code": 400, "message": "API key not valid. Please pass a valid API key.", "status": "INVALID_ARGUMENT",
        "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "API_KEY_INVALID",
                     "domain": "googleapis.com", "metadata": {"service": "generativelanguage.googleapis.com"}}]}}),
}
_FAILURES = {"timeout": requests.Timeout, "unreachable": requests.ConnectionError}


def usda_food(description: str, protein: float = 0, fat: float = 0, carbs: float = 0, **nutrients: float) -> dict:
    """A food for `FoodServices.foods`, per 100 g. Its nutrients have our keys, and one that isn't given is missing."""
    amounts = {"203": protein, "204": fat, "205": carbs}
    amounts |= {USDA_NUTRIENT_MAP[key]: value for key, value in nutrients.items()}
    return {"description": description, "dataType": "SR Legacy", "amounts": amounts}


def _nutrients(food: dict, number_field: str, amount_field: str) -> list[dict]:
    """A food's nutrients as USDA sends them: EPA and DHA in grams, the others in the unit of our key."""
    return [
        {number_field: number, amount_field: value / 1000 if number in EPA_AND_DHA else value,
         "unitName": usda_unit(number)}
        for number, value in food["amounts"].items()
    ]


class FoodServices:
    """Answers every request to USDA and Gemini, and remembers it. The fixture `services` puts it in place."""

    def __init__(self, send_to_aws: Callable[..., requests.Response]):
        self._send_to_aws = send_to_aws
        self.texts: dict[str, str] = {}  # food -> Gemini's answer; "ERROR" for any other food
        self.no_candidates = False  # whether Gemini's answers have no content
        self.answered_twice: set[str] = set()  # foods that Gemini gives two answers for
        self.foods: dict[int, dict] = {}  # USDA ID -> what `usda_food` returns
        # For every request: another status, "timeout", "unreachable", "wrong key", or "no json" for a page that repeats
        # the question
        self.usda: int | str = 200
        self.gemini: int | str = 200
        self.statuses: dict[str, int] = {}  # search text -> its status
        self.left_out: set[int] = set()  # IDs that are missing in the answer for a group
        self.requests: list[tuple[str, object]] = []
        self.keys: set[str] = set()  # the keys it was sent
        self.on_request: Callable[[], None] | None = None  # called after a request arrived and before its answer

    def send(self, request: requests.PreparedRequest, **options: object) -> requests.Response:
        """In place of `HTTPAdapter.send`. What the app sends to S3 goes on to moto."""
        url = request.url.split("?")[0]
        if urlsplit(url).hostname.endswith(".amazonaws.com"):
            return self._send_to_aws(request, **options)
        if _GEMINI_URL.fullmatch(url):
            self.keys.add(request.headers["x-goog-api-key"])
            prompt = json.loads(request.body)["contents"][0]["parts"][0]["text"]
            asked = json.loads(prompt.rpartition("Input foods:")[2])
            return self._answer(request, "gemini", asked, self.gemini, self._translations)
        self.keys.add(request.headers["X-Api-Key"])
        if url == USDA_SEARCH_URL:
            [text] = parse_qs(urlsplit(request.url).query)["query"]
            return self._answer(request, "search", text, self.statuses.get(text, self.usda), self._hits)
        if url == USDA_FOODS_URL:
            return self._answer(request, "foods", json.loads(request.body)["fdcIds"], self.usda, self._group)
        if single := _FOOD_URL.fullmatch(url):
            fdc_id = int(single[1])
            status = 404 if self.usda == 200 and fdc_id not in self.foods else self.usda
            return self._answer(request, "food", fdc_id, status, self._abridged)
        raise AssertionError(f"a request to an unknown address: {request.url}")

    def _answer(self, request: requests.PreparedRequest, kind: str, asked: object, status: int | str,
                content: Callable[[object], object]) -> requests.Response:
        self.requests.append((kind, asked))
        if self.on_request is not None:
            self.on_request()
        if status in _FAILURES:
            raise _FAILURES[status](f"{status}: {request.url}", request=request)  # as requests names the URL
        response = requests.Response()
        response.request, response.url = request, request.url
        if status == "no json":
            response.status_code, response._content = 200, f"<p>{asked}</p>".encode()
            return response
        if status == "wrong key":
            response.status_code, refusal = _WRONG_KEY["gemini" if kind == "gemini" else "usda"]
            response._content = json.dumps(refusal).encode()
            return response
        response.status_code = status
        response._content = json.dumps(content(asked) if status == 200 else {"error": "made up"}).encode()
        return response

    def _translations(self, foods: list[str]) -> dict:
        if self.no_candidates:
            return {}
        answers = [self.texts.get(food, "ERROR") for food in foods for _ in range(1 + (food in self.answered_twice))]
        return {"candidates": [{"content": {"parts": [{"text": json.dumps(answers)}]}}]}

    def _hits(self, text: str) -> dict:
        first_word = re.match(r"\w*", text)[0].lower()
        return {"foods": [{
            "fdcId": fdc_id, "description": food["description"], "dataType": food["dataType"],
            "foodNutrients": _nutrients(food, "nutrientNumber", "value"),
        } for fdc_id, food in self.foods.items() if food["description"].lower().startswith(first_word)]}

    def _group(self, fdc_ids: list[int]) -> list[dict] | dict:
        found = [self._abridged(fdc_id) for fdc_id in fdc_ids if fdc_id in self.foods.keys() - self.left_out]
        return found or {}  # as USDA answers when it knows none of them

    def _abridged(self, fdc_id: int) -> dict:
        food = self.foods[fdc_id]
        return {
            "fdcId": fdc_id, "description": food["description"], "dataType": food["dataType"],
            "foodNutrients": _nutrients(food, "number", "amount"),
        }
