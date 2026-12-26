"""The command `analyze` of the ingest function: the lookups, then the figures, or why there are none."""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from omni_pilot_cloud import (
    FOOD_DB_KEY,
    GEMINI_KEY_PARAMETER,
    INDEX_KEY,
    RANGES_KEY,
    RECIPES_KEY,
    STATUS_KEY,
    USDA_KEY_PARAMETER,
)
from omni_pilot_cloud.analyze_job import analyze
from omni_pilot_cloud.food_lookup import Lookups
from tests_cloud.food_services import usda_food
from tests_cloud.helpers import (
    deliver,
    export_file,
    food,
    food_files,
    refuse_puts,
    s3_error,
    store_config,
    upload,
    versions,
)

TODAY = date(2026, 1, 5)
BREAD, BEANS = "Test Bread", "Test Beans"
FILES = food_files({BREAD: {"text": "bread", "nutrients": {"vitamin_c_mg": 2}, "macros": {}}})
FINE = {"failed": 0, "stopped": None, "broken": [], "usda_key": None, "gemini_key": None, "gone": [], "error": None}
SWITCHED_OFF = "The analysis in the cloud is switched off: MICRONUTRIENTS_SWITCHED_ON in infra/app.py is False."


@pytest.fixture(autouse=True)
def beans(services):
    """USDA and Gemini know this one food."""
    services.texts = {BEANS: "beans, raw"}
    services.foods = {501: usda_food("Beans, raw", protein=8, carbs=20, vitamin_c_mg=4)}


def share(store, *names: str, files: dict[str, bytes] = FILES) -> None:
    """100 g of these foods today, with valid config files, all of it in the index. Nothing is looked up yet."""
    store_config(store)
    for key, body in reversed(files.items()):
        store.put(key, body)
    foods = [food("2026-01-05", name, 112, grams=100, protein=8, carbs=20) for name in names]
    upload(store, "macrofactor/macrofactor.xlsx", export_file(foods=foods))
    deliver(store)


def vitamin_c(answer: dict) -> float:
    [found] = [row["amount"] for row in answer["analysis"]["nutrients"] if row["name"] == "Vitamin C"]
    return found


def versions_of_all(store) -> set[str]:
    return {version["VersionId"] for version in
            store._client.list_object_versions(Bucket="omni-pilot-data").get("Versions", [])}


def test_a_new_food_is_looked_up_and_counted(store, lookups):
    share(store, BREAD, BEANS)
    found = analyze(store, lookups, None, TODAY)
    assert (found.reason, found.answer["refused"], found.answer["lookups"]) == (None, None, FINE)
    assert [period["not_counted"] for period in found.answer["analysis"]["periods"]] == [[], []]
    assert vitamin_c(found.answer) == 6


def test_named_days_are_passed_on(store, lookups):
    share(store, BREAD)
    found = analyze(store, lookups, date(2026, 1, 4), TODAY).answer["analysis"]
    assert (found["first"], found["last"], len(found["periods"])) == ("2026-01-04", "2026-01-05", 1)


NO_ACCESS = SimpleNamespace(get_parameters=lambda **_: (_ for _ in ()).throw(s3_error("AccessDenied")))


@pytest.mark.parametrize(("trouble", "expected"), [
    ({"usda": "timeout"}, {"failed": 1, "usda_key": "unknown"}),
    ({"usda": "wrong key"}, {"failed": 1, "stopped": "key_refused", "usda_key": "rejected"}),
    ({"usda": 429}, {"failed": 1, "stopped": "rate_limited", "usda_key": "unknown"}),
    ({"gemini": "wrong key"}, {"failed": 1, "gemini_key": "rejected"}),
    ({"no key": USDA_KEY_PARAMETER}, {"failed": 1, "stopped": "no_key", "usda_key": "missing"}),
    ({"no key": GEMINI_KEY_PARAMETER}, {"failed": 1, "gemini_key": "missing"}),
    ({"recipes": b"salad: 5"}, {"broken": ["custom_foods.yaml: recipe 1 isn't valid"]}),
    ({"ssm": NO_ACCESS}, {"error": "ClientError AccessDenied"}),
], ids=str)
def test_the_figures_come_although_lookups_failed(store, ssm, lookups, services, trouble, expected):
    share(store, BREAD, BEANS)
    for name, value in trouble.items():
        if name == "no key":
            ssm.delete_parameter(Name=value)
        elif name == "recipes":
            store.put(RECIPES_KEY, value)
        elif name == "ssm":
            lookups = Lookups(value, "test-model")
        else:
            setattr(services, name, value)
    found = analyze(store, lookups, None, TODAY)
    assert found.answer["lookups"] == {**FINE, **expected}
    assert (found.reason, found.answer["refused"], vitamin_c(found.answer)) == (None, None, 2)
    assert [food for food, _ in found.answer["analysis"]["periods"][-1]["not_counted"]] == [BEANS]


def test_a_file_that_only_the_index_refuses(store, lookups):
    """Reading the files finds nothing wrong. The reason is the same for all of them and named once."""
    share(store, BREAD)
    store.put(FOOD_DB_KEY, FILES[FOOD_DB_KEY].replace(b"USDA Test", b"\\ud800 Test"))
    found = analyze(store, lookups, None, TODAY).answer
    assert found["lookups"] == {**FINE, "broken": ["the food files have a text or number that doesn't fit the index"]}
    assert vitamin_c(found) == 2


def test_every_broken_file_is_named(store, lookups):
    share(store, BREAD)
    store.put(FOOD_DB_KEY, b"[")
    store.put(RECIPES_KEY, b"salad: 5")
    assert analyze(store, lookups, None, TODAY).answer["lookups"]["broken"] == [
        "custom_foods.yaml: recipe 1 isn't valid", "food_db.json: the food database is no JSON object"]


def test_a_recipe_with_a_missing_id(store, lookups):
    share(store, BREAD, "Test Salad", files=food_files(
        {BREAD: {"text": "bread", "nutrients": {"vitamin_c_mg": 2}}},
        {"salad": {"foods": ["Test Salad"], "ingredients": {999: 1}}}))
    found = analyze(store, lookups, None, TODAY).answer
    assert found["lookups"] == {**FINE, "gone": ["salad"]}
    assert found["analysis"]["periods"][-1]["not_counted"] == [("Test Salad", "lookup failed")]


RUN = "Run make edit-config NAME=reference_ranges in the omni-pilot repo."


@pytest.mark.parametrize(("change", "text", "reason"), [
    ("no targets", f"reference_ranges.yaml is missing in S3, so there are no targets. {RUN}", "no_targets"),
    ("bad targets", f"reference_ranges.yaml can't be used (line 1: not valid YAML), so there are no targets. {RUN}",
     "no_targets"),
    ("no nutrition", "There is no nutrition data in the Health Index yet.", "no_data"),
    ("usda down", "No day from Mon 5 Jan 2026 to Mon 5 Jan 2026 has foods that can be counted, so there are no "
     "figures. Left out: Mon 5 Jan 2026 (none of its foods could be counted).", "no_days"),
])
def test_refused(store, lookups, services, change, text, reason):
    if change == "no nutrition":
        store_config(store)
        deliver(store)
    else:
        share(store, BREAD if "targets" in change else BEANS)
    if change == "no targets":
        store._client.delete_object(Bucket="omni-pilot-data", Key=RANGES_KEY)
        store._client.delete_object(Bucket="omni-pilot-data", Key=INDEX_KEY)  # built again without it
    if change == "bad targets":
        store.put(RANGES_KEY, b"[")
        store._client.delete_object(Bucket="omni-pilot-data", Key=INDEX_KEY)
    if change == "usda down":
        services.usda = 500
    found = analyze(store, lookups, None, TODAY)
    assert (found.answer["analysis"], found.answer["refused"], found.reason) == (None, text, reason)
    assert found.answer["lookups"]["failed"] == (1 if change == "usda down" else 0)


NO_INDEX = "no foods can be looked up without a usable Health Index"


def test_a_missing_index_is_built_first(store, lookups):
    """The lookup step does that when it brings the Food Catalog up to date, after it couldn't look up anything."""
    share(store, BREAD)
    store._client.delete_object(Bucket="omni-pilot-data", Key=INDEX_KEY)
    found = analyze(store, lookups, None, TODAY).answer
    assert (vitamin_c(found), found["lookups"]) == (2, {**FINE, "error": NO_INDEX})


def test_no_index(store, lookups, monkeypatch):
    share(store, BREAD)
    store._client.delete_object(Bucket="omni-pilot-data", Key=INDEX_KEY)
    refuse_puts(store, monkeypatch, INDEX_KEY)
    found = analyze(store, lookups, None, TODAY)
    assert found.reason == "no_index"
    assert found.answer == {
        "analysis": None, "refused": "The Health Index has to be rebuilt: run make rebuild-index.",
        "lookups": {**FINE, "error": NO_INDEX}}


def test_a_broken_file_is_named_when_the_index_cannot_be_updated(store, lookups, monkeypatch):
    """The index still calls the file valid, but the lookups couldn't use it."""
    share(store, BREAD)
    store.put(RECIPES_KEY, b"salad: 5")
    refuse_puts(store, monkeypatch, INDEX_KEY)
    assert analyze(store, lookups, None, TODAY).answer["lookups"] == {
        **FINE, "broken": ["custom_foods.yaml: recipe 1 isn't valid"], "error": "ClientError SlowDown"}


def test_switched_off(store, ssm, services, monkeypatch):
    share(store, BREAD, BEANS)
    before = versions_of_all(store)
    monkeypatch.setattr(store, "get", None)  # nothing is read either
    found = analyze(store, None, None, TODAY)
    assert found == ({"analysis": None, "refused": SWITCHED_OFF, "lookups": None}, "switched_off")
    assert (services.requests, services.keys, versions_of_all(store)) == ([], set(), before)


def test_no_status_and_no_email(store, lookups, services):
    """Not even with something to tell. There is no topic that an email could go to."""
    share(store, BREAD, BEANS)
    store.put(STATUS_KEY, b"{}")
    services.usda = 500
    assert analyze(store, lookups, None, TODAY).answer["lookups"]["failed"] == 1
    assert versions(store, STATUS_KEY) == 1
