import json

import pytest
from tinydb import Query, TinyDB

from omni_pilot.food_db_merge import (
    MergeConflict,
    UnmergeableDatabase,
    lookup_texts,
    merge_food_db,
)


def rows(entries):
    return {str(i): entry for i, entry in enumerate(entries, start=1)}


def db(foods={}, texts={}, ingredients={}) -> bytes:
    """A database file: matches by food, lookup texts by food, ingredients by FDC ID; None leaves an entry out."""
    return json.dumps({
        "translations": rows({"german": food, "english": text} for food, text in texts.items()),
        "_default": rows({"original_name": food, **match} for food, match in foods.items() if match is not None),
        "usda_foods": rows({"fdc_id": fdc_id, **entry} for fdc_id, entry in ingredients.items()),
    }).encode()


def by_key(body, table, key):
    entries = json.loads(body).get(table, {}).values()
    return {entry[key]: {k: v for k, v in entry.items() if k != key} for entry in entries}


def foods_of(body):
    return by_key(body, "_default", "original_name")


def texts_of(body):
    return {food: entry["english"] for food, entry in by_key(body, "translations", "german").items()}


def ingredients_of(body):
    return by_key(body, "usda_foods", "fdc_id")


# Per table: the argument of `db`, how to read it back, four keys, and an entry's old and new content.
TABLES = pytest.mark.parametrize(
    "table, read, keys, old, new",
    [
        ("foods", foods_of, ["A", "B", "C", "D"], {"per_100g": {"iron_mg": 1.0}}, {"per_100g": {"iron_mg": 2.0}}),
        ("texts", texts_of, ["A", "B", "C", "D"], "old text", "new text"),
        ("ingredients", ingredients_of, [1, 2, 3, 4], {"usda_name": "old"}, {"usda_name": "new"}),
    ],
    ids=["matches", "lookup-texts", "ingredients"],
)
WINNERS = pytest.mark.parametrize("winner", ["mine", "theirs"])


@TABLES
@WINNERS
def test_changes_to_different_foods_are_kept(table, read, keys, old, new, winner):
    a, b, c, d = keys
    base = db(**{table: {a: old, b: old}})
    mine = db(**{table: {a: new, b: old, c: new}})
    theirs = db(**{table: {a: old, b: new, d: new}})

    merged = merge_food_db(base, mine, theirs, winner=winner)

    assert read(merged.body) == {a: new, b: new, c: new, d: new}
    assert merged.lost == []


@TABLES
@WINNERS
def test_a_deleted_entry_is_a_change(table, read, keys, old, new, winner):
    a, b, *_ = keys
    base = db(**{table: {a: old, b: old}})
    a_deleted = db(**{table: {b: old}})
    b_changed = db(**{table: {a: old, b: new}})

    assert read(merge_food_db(base, a_deleted, b_changed, winner=winner).body) == {b: new}
    assert read(merge_food_db(base, b_changed, a_deleted, winner=winner).body) == {b: new}


MATCH = {"usda_fdc_id": 11, "per_100g": {"iron_mg": 1.0}}
MARKED = {**MATCH, "reviewed_fdc_id": 11}


@pytest.mark.parametrize(
    "in_base, in_s3, text_in_s3",
    [
        (MATCH, MARKED, "a"),
        (MARKED, {**MARKED, "reviewed_fdc_id": 12}, "a"),
        (MARKED, MATCH, "a"),
        (MATCH, {**MATCH, "deferred_fdc_id": 11}, "a"),
        (MATCH, {**MATCH, "deferred_query": "a"}, "a"),
        (MATCH, {**MATCH, "deferred_reason": "impossible"}, "a"),
        (MATCH, MATCH, "a, raw"),
        (MATCH, None, "a, raw"),
    ],
    ids=[
        "reviewed", "reviewed-changed", "reviewed-removed", "deferred-id", "deferred-query", "deferred-reason",
        "lookup-text", "lookup-text-and-match-deleted",
    ],
)
def test_a_persons_edit_of_the_same_food_is_refused(in_base, in_s3, text_in_s3):
    base = db({"A": in_base}, {"A": "a"})
    mine = db({"A": {**in_base, "per_100g": {"iron_mg": 5.0}}}, {"A": "a"})
    theirs = db({"A": in_s3}, {"A": text_in_s3})

    with pytest.raises(MergeConflict) as e:
        merge_food_db(base, mine, theirs, winner="mine")

    assert e.value.foods == ["A"]


def test_all_refused_foods_are_named():
    base = db({"B": MATCH, "A": MATCH, "C": MATCH})
    mine = db({"B": {**MATCH, "confidence": "good"}, "A": {**MATCH, "confidence": "good"}, "C": MATCH})
    theirs = db({"B": MARKED, "A": MARKED, "C": MARKED})

    with pytest.raises(MergeConflict) as e:
        merge_food_db(base, mine, theirs, winner="mine")

    assert e.value.foods == ["A", "B"]


def test_the_local_version_beats_the_cloud():
    base = db({"A": MATCH}, {"A": "a"})
    mine = db({"A": MARKED}, {"A": "a"})
    theirs = db({"A": {"usda_fdc_id": 12, "per_100g": {"iron_mg": 9.0}}}, {"A": "a"})

    merged = merge_food_db(base, mine, theirs, winner="mine")

    assert foods_of(merged.body) == {"A": MARKED}
    assert merged.lost == []


def test_a_new_lookup_text_beats_the_clouds_match():
    base = db({"A": MATCH}, {"A": "a"})
    mine = db({}, {"A": "a, raw"})
    theirs = db({"A": {"usda_fdc_id": 12, "per_100g": {}}}, {"A": "a"})

    merged = merge_food_db(base, mine, theirs, winner="mine")

    assert texts_of(merged.body) == {"A": "a, raw"}
    assert foods_of(merged.body) == {}


def test_a_new_lookup_text_in_s3_and_an_approval_of_the_old_match_are_refused():
    base = db({"A": MATCH}, {"A": "a"})
    mine = db({"A": MARKED}, {"A": "a"})
    theirs = db({"A": {"usda_fdc_id": 12, "per_100g": {}}}, {"A": "a, raw"})

    with pytest.raises(MergeConflict) as e:
        merge_food_db(base, mine, theirs, winner="mine")

    assert e.value.foods == ["A"]


def test_a_new_match_for_a_changed_lookup_text_is_not_a_persons_edit():
    base = db({}, {"A": "a, raw"})
    mine = db({}, {"A": "a, cooked"})
    theirs = db({"A": {"usda_query": "a, raw", "usda_fdc_id": 12, "per_100g": {}}}, {"A": "a, raw"})

    merged = merge_food_db(base, mine, theirs, winner="mine")

    assert texts_of(merged.body) == {"A": "a, cooked"}
    assert foods_of(merged.body) == {}


def test_two_first_lookup_texts_are_refused():
    with pytest.raises(MergeConflict) as e:
        merge_food_db(db(), db(texts={"A": "a, raw"}), db(texts={"A": "a, cooked"}), winner="mine")

    assert e.value.foods == ["A"]


def test_the_same_edit_on_both_sides_is_no_conflict():
    base = db({"A": MATCH})
    mine = db({"A": MARKED})
    theirs = db({"A": {**MARKED, "per_100g": {"iron_mg": 9.0}}})

    assert foods_of(merge_food_db(base, mine, theirs, winner="mine").body) == {"A": MARKED}


@WINNERS
def test_the_same_content_on_both_sides_is_no_conflict(winner):
    changed = db({"A": MARKED}, {"A": "a, raw"}, {1: {"usda_name": "a"}})

    merged = merge_food_db(db({"A": MATCH}, {"A": "a"}), changed, changed, winner=winner)

    assert merged.body == changed
    assert merged.lost == []


def test_the_same_ingredient_never_refuses():
    base = db()
    mine = db(ingredients={1: {"last_updated": "2026-01-01"}})
    theirs = db(ingredients={1: {"last_updated": "2026-01-02"}})

    kept = merge_food_db(base, mine, theirs, winner="mine")
    dropped = merge_food_db(base, mine, theirs, winner="theirs")

    assert ingredients_of(kept.body) == {1: {"last_updated": "2026-01-01"}}
    assert kept.lost == []
    assert ingredients_of(dropped.body) == {1: {"last_updated": "2026-01-02"}}
    assert dropped.lost == [1]


@pytest.mark.parametrize("in_s3", [{**MATCH, "confidence": "good"}, MARKED], ids=["no-mark", "mark"])
def test_the_cloud_drops_its_result(in_s3):
    base = db({"A": MATCH})
    mine = db({"A": {"usda_fdc_id": 12, "per_100g": {}}})

    merged = merge_food_db(base, mine, db({"A": in_s3}), winner="theirs")

    assert foods_of(merged.body) == {"A": in_s3}
    assert merged.lost == ["A"]


def test_nothing_of_mine_gives_s3s_bytes():
    base = db({"A": MATCH})
    theirs = json.dumps(json.loads(db({"A": MARKED, "B": MATCH})), indent=1).encode()

    assert merge_food_db(base, base, theirs, winner="mine").body == theirs


def test_s3s_entries_keep_their_ids():
    seven_first = {"7": {"original_name": "G"}, "3": {"original_name": "C"}}
    base = json.dumps({"_default": seven_first}).encode()
    mine = db({"G": {}, "C": {}, "N": {}})

    merged = merge_food_db(base, mine, base, winner="mine")

    assert list(json.loads(merged.body)["_default"].items()) == [
        *seven_first.items(), ("8", {"original_name": "N"})
    ]


def test_tinydb_can_go_on_with_the_result(tmp_path):
    base = db({"A": MATCH})
    merged = merge_food_db(base, db({"A": MATCH, "C": MATCH}), db({"A": MATCH, "B": MATCH}), winner="mine")
    path = tmp_path / "food_db.json"
    path.write_bytes(merged.body)

    with TinyDB(path) as opened:
        opened.upsert({"original_name": "D"}, Query().original_name == "D")

    assert set(foods_of(path.read_bytes())) == {"A", "B", "C", "D"}


@pytest.mark.parametrize("position", [0, 1, 2], ids=["base", "mine", "theirs"])
@pytest.mark.parametrize(
    "broken",
    [
        b"",
        b"db1",
        b'{"_default": {"1": {"original_name": "Secret food"}}',
        b"\xff\xfe\xfa",
        b"[]",
        b'{"_default": []}',
        b'{"_default": {"1": "Secret food"}}',
        b'{"Secret food": {}}',
        b'{"_default": {"1": {"english": "Secret food"}}}',
        b'{"translations": {"1": {"german": ["Secret food"]}}}',
        b'{"usda_foods": {"1": {"fdc_id": "Secret food"}}}',
        b'{"_default": {"1": {"original_name": "Secret food"}, "2": {"original_name": "Secret food"}}}',
        b'{"_default": {"Secret food": {"original_name": "Secret food"}}}',
    ],
    ids=[
        "empty", "no-json", "cut-off", "no-text", "a-list", "table-is-a-list", "row-is-a-text", "unknown-table",
        "no-key", "key-is-a-list", "fdc-id-is-a-text", "key-twice", "row-id-is-no-number",
    ],
)
def test_a_database_that_cannot_be_merged(broken, position):
    versions = [db(), db(), db()]
    versions[position] = broken

    with pytest.raises(UnmergeableDatabase) as e:
        merge_food_db(*versions, winner="mine")

    assert "Secret" not in str(e.value)
    # The cloud logs the original error along with one raised in an `except` block.
    assert e.value.__context__ is None


def test_a_missing_table_is_empty():
    merged = merge_food_db(b"{}", db(texts={"A": "a"}), b"{}", winner="mine")

    assert json.loads(merged.body) == {"translations": {"1": {"german": "A", "english": "a"}}}


def test_lookup_texts():
    assert lookup_texts(db(texts={"A": "x", "B": ""})) == {"A": "x"}
