"""MacroFactor exports merged into the Health Index: the rows afterwards, whatever the order."""
from __future__ import annotations

import itertools
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta, timezone

import pytest

from omni_pilot_cloud import health_index
from omni_pilot_cloud.export_file import read_export_file
from omni_pilot_cloud.nutrition_index import add_export, knows
from tests_cloud.helpers import export_file, food, quick_day, strength_set

UPLOADED = datetime(2026, 1, 10, tzinfo=UTC)
JAN_3, JAN_4, JAN_5 = "2026-01-03", "2026-01-04", "2026-01-05"
MACROS = {"protein": 100, "fat": 50, "carbs": 200}


@pytest.fixture
def tables(tmp_path):
    """tables(export, …) → every table after merging the exports in this order. One is its bytes, or
    (bytes, time of the upload)."""

    def build(*exports) -> dict[str, list[dict]]:
        with closing(health_index.create(tmp_path / "health.sqlite")) as connection:
            connection.row_factory = sqlite3.Row
            for given in exports:
                body, uploaded_at = given if isinstance(given, tuple) else (given, UPLOADED)
                export = read_export_file(body)
                add_export(connection, export, export.key, '"e"', uploaded_at)
            names = [row["name"] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
            return {name: sorted((dict(row) for row in connection.execute(f"SELECT * FROM {name}")), key=str)
                    for name in names}

    return build


@pytest.fixture
def merge(tables):
    """merge(export, …) → the rows of daily_nutrition_logs by date."""
    return lambda *exports: {row["date"]: row for row in tables(*exports)["daily_nutrition_logs"]}


def made(day: str, time: str = "23:00:00") -> str:
    return f"{day}T{time}"


def test_a_newer_value_wins_and_an_empty_cell_never_replaces_one(merge):
    older = export_file([quick_day(JAN_3, 2000, steps=8000, weight=80.5)], made=made(JAN_3))
    newer = export_file([quick_day(JAN_3, steps=8100), quick_day(JAN_4, 2100)], made=made(JAN_4))
    for order in ((older, newer), (newer, older)):
        days = merge(*order)
        assert (days[JAN_3]["calories_kcal"], days[JAN_3]["steps"], days[JAN_3]["weight_kg"]) == (2000, 8100, 80.5)
        assert days[JAN_4]["calories_kcal"] == 2100


def test_every_field_is_kept(merge):
    cells = {"expenditure": 2400, "trend": 80.6, "weight": 80.4, **MACROS, "target_kcal": 2200, "target_protein": 140,
             "target_fat": 75, "target_carbs": 241, "steps": 8000}
    assert merge(export_file([quick_day(JAN_3, 2000, **cells)])) == {JAN_3: {
        "date": JAN_3, "expenditure_kcal": 2400, "trend_weight_kg": 80.6, "weight_kg": 80.4, "calories_kcal": 2000,
        "protein_g": 100, "fat_g": 50, "carbs_g": 200, "target_calories_kcal": 2200, "target_protein_g": 140,
        "target_fat_g": 75, "target_carbs_g": 241, "steps": 8000, "macros_source": "quick_export",
        "partly_logged": 0, "steps_unfinished": 0,
    }}


def test_the_rank(tables, merge):
    """The latest date counts before the time the file was made, then the upload time, then the key."""
    later_date = export_file([quick_day(JAN_3, 1), quick_day(JAN_5)], made=made(JAN_3))
    later_made = export_file([quick_day(JAN_3, 2), quick_day(JAN_4)], made=made(JAN_5))
    earlier_made = export_file([quick_day(JAN_3, 3), quick_day(JAN_4)], made=made(JAN_4))
    no_time = export_file([quick_day(JAN_3, 4), quick_day(JAN_4)], made=None)
    also_no_time = export_file([quick_day(JAN_3, 5), quick_day(JAN_4)], made=None)
    late = UPLOADED + timedelta(days=1)

    def winner(*exports) -> float:
        [kcal] = {merge(*order)[JAN_3]["calories_kcal"] for order in itertools.permutations(exports)}
        return kcal

    assert winner(later_date, (later_made, late)) == 1
    assert winner(later_made, (earlier_made, late)) == 2
    assert winner(earlier_made, (no_time, late)) == 3
    assert winner((no_time, late), also_no_time) == 4
    assert winner(no_time, (also_no_time, late)) == 5
    by_key = {read_export_file(body).key: kcal for body, kcal in ((no_time, 4), (also_no_time, 5))}
    assert winner(no_time, also_no_time) == by_key[max(by_key)]
    # The upload time counts in UTC, whatever its zone: 23:00 in New York is after 01:00 in Berlin on the next day.
    new_york, berlin = timezone(timedelta(hours=-5)), timezone(timedelta(hours=1))
    assert winner((no_time, datetime(2026, 1, 10, 23, tzinfo=new_york)),
                  (also_no_time, datetime(2026, 1, 11, 1, tzinfo=berlin))) == 4
    [export] = tables((no_time, UPLOADED))["macrofactor_exports"]
    assert export["rank"] == f"{JAN_4} {' ' * 26} 2026-01-10T00:00:00Z {export['source_key']}"


@pytest.mark.parametrize(("quick", "foods", "kcal", "source"), [
    (1000, 1050, 1000, "quick_export"), (1000, 1051, 1051, "food_log_lag"), (None, 900, 900, "food_log_gap"),
    (0, None, 0, "quick_export"), (None, None, None, None),
])
def test_where_calories_and_macros_come_from(merge, quick, foods, kcal, source):
    entries = [] if foods is None else [
        food(JAN_3, kcal=foods - 100, protein=1, fat=2, carbs=3), food(JAN_3, kcal=100, protein=10)]
    macros = {"protein": 90, "fat": 91, "carbs": 92} if quick is not None else {}
    day = merge(export_file([quick_day(JAN_3, quick, **macros)], entries))[JAN_3]
    assert (day["calories_kcal"], day["macros_source"]) == (kcal, source)
    figures = (day["protein_g"], day["fat_g"], day["carbs_g"])
    if source is None:
        assert figures == (None, None, None)
    else:
        assert figures == ((90, 91, 92) if source == "quick_export" else (11, 2, 3))


def test_a_day_only_the_food_log_has(merge):
    day = merge(export_file(foods=[food(JAN_3, kcal=900), food(JAN_3, kcal=None)]))[JAN_3]
    assert (day["calories_kcal"], day["macros_source"], day["expenditure_kcal"]) == (900, "food_log_gap", None)


def test_entries_without_any_calories_are_food_all_the_same(merge):
    day = merge(export_file([quick_day(JAN_3)], [food(JAN_3, kcal=None)]))[JAN_3]
    assert (day["calories_kcal"], day["macros_source"]) == (None, "food_log_gap")


def test_targets_have_no_fallback(merge):
    day = merge(export_file([quick_day(JAN_3)], [food(JAN_3, kcal=900, protein=10)]))[JAN_3]
    assert (day["target_calories_kcal"], day["target_protein_g"]) == (None, None)


def test_an_old_food_log_does_not_override_newer_calories(merge):
    older = export_file([quick_day(JAN_3, 1500)], [food(JAN_3, kcal=1500)], made=made(JAN_3))
    newer = export_file([quick_day(JAN_3, 1000)], made=made(JAN_4))
    for order in ((older, newer), (newer, older)):
        day = merge(*order)[JAN_3]
        assert (day["calories_kcal"], day["macros_source"]) == (1000, "quick_export")


def test_a_newer_food_log_overrides_older_calories(merge):
    older = export_file([quick_day(JAN_3, 1000)], made=made(JAN_3))
    newer = export_file(foods=[food(JAN_3, kcal=1500)], made=made(JAN_4))
    for order in ((older, newer), (newer, older)):
        day = merge(*order)[JAN_3]
        assert (day["calories_kcal"], day["macros_source"]) == (1500, "food_log_lag")


def test_a_deleted_food_stays_deleted(tables):
    older = export_file([quick_day(JAN_3, 1000)], [food(JAN_3, kcal=300), food(JAN_3, "Test Soup", 700)],
                        made=made(JAN_3))
    newer = export_file([quick_day(JAN_3, 300)], [food(JAN_3, kcal=300)], made=made(JAN_4))
    for order in ((older, newer), (newer, older)):
        merged = tables(*order)
        assert [row["calories_kcal"] for row in merged["daily_nutrition_logs"]] == [300]
        assert [row["food_name"] for row in merged["food_log_entries"]] == ["Test Porridge"]


def names_by_day(merged: dict[str, list[dict]]) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for row in sorted(merged["food_log_entries"], key=lambda row: (row["date"], row["position"])):
        found.setdefault(row["date"], []).append(row["food_name"])
    return found


def test_a_food_log_is_replaced_per_whole_day(tables):
    older = export_file(foods=[food(JAN_3, "Old 1"), food(JAN_4, "Old 2"), food(JAN_4, "Old 3")], made=made(JAN_4))
    newer = export_file(foods=[food(JAN_4, "New")], made=made(JAN_5))
    for order in ((older, newer), (newer, older)):
        assert names_by_day(tables(*order)) == {JAN_3: ["Old 1"], JAN_4: ["New"]}


def test_an_entry_has_all_its_fields(tables):
    body = export_file(foods=[food(JAN_3), food(JAN_3, "Test Lasagne", 590, time="12:45", grams=100, protein=43,
                                                fat=24, carbs=52, fiber=6)])
    assert tables(body)["food_log_entries"][1] == {
        "date": JAN_3, "position": 2, "time": "12:45", "food_name": "Test Lasagne", "serving_size": "serving",
        "serving_qty": 1, "serving_weight_g": 100, "total_weight_g": 100, "weight_is_placeholder": 1,
        "calories_kcal": 590, "protein_g": 43, "fat_g": 24, "carbs_g": 52, "fiber_g": 6,
    }


def test_an_incomplete_food_log_only_fills_days_nobody_else_has(tables):
    complete = export_file(foods=[food(JAN_3, "Complete")], made=made(JAN_3))
    incomplete = export_file(foods=[food(JAN_3, "Incomplete"), food(JAN_4, "Incomplete")], made=made(JAN_5),
                             rename={"Protein (g)": "Renamed"})
    for order in ((complete, incomplete), (incomplete, complete)):
        assert names_by_day(tables(*order)) == {JAN_3: ["Complete"], JAN_4: ["Incomplete"]}


def test_a_partly_logged_day(merge):
    started = export_file([quick_day(JAN_3, 900, expenditure=2000)], [food(JAN_3, kcal=900)], made=made(JAN_3))
    assert merge(started)[JAN_3]["partly_logged"] == 1

    elsewhere = export_file([quick_day(JAN_4, 800, expenditure=2000), quick_day(JAN_5, 1900, expenditure=2000)],
                            made=made(JAN_5))
    complete = export_file([quick_day(JAN_3, 1900, expenditure=2000)],
                           [food(JAN_3, kcal=900), food(JAN_3, kcal=1000)], made=made(JAN_4))
    without_food_log = export_file([quick_day(JAN_3, 1900, expenditure=2000)], made=made(JAN_4))
    without_calories = export_file([quick_day(JAN_3, expenditure=2000), quick_day(JAN_4)], made=made(JAN_4))
    for later, marked in ((elsewhere, 1), (complete, 0), (without_food_log, 0), (without_calories, 1)):
        for order in ((started, later), (later, started)):
            assert merge(*order)[JAN_3]["partly_logged"] == marked
    assert merge(elsewhere)[JAN_4]["partly_logged"] == 0  # few calories, but in the middle


def test_a_day_after_the_file_was_made_is_partly_logged(merge):
    """Its food is planned, whatever its calories, until an export made on that day or later has it."""
    planned = export_file([quick_day(JAN_3, 900, expenditure=2000), quick_day(JAN_4, expenditure=400)],
                          [food(JAN_3, kcal=900), food(JAN_4, kcal=400)], made=made(JAN_3, "13:00:00"))
    assert [day["partly_logged"] for day in merge(planned).values()] == [1, 1]
    eaten = export_file([quick_day(JAN_3, 2000, expenditure=2000), quick_day(JAN_4, 1900, expenditure=2000)],
                        [food(JAN_3, kcal=2000), food(JAN_4, kcal=1900)], made=made(JAN_4))
    for order in ((planned, eaten), (eaten, planned)):
        assert [day["partly_logged"] for day in merge(*order).values()] == [0, 0]


def test_a_partly_logged_day_from_the_food_log_alone(merge):
    """Both fallbacks take the mark of the Food Log's export, not that of the calories'."""
    older = export_file([quick_day(JAN_3, 1500, expenditure=2000)], made=made(JAN_3))
    gap = export_file([quick_day(JAN_3, expenditure=2000)], [food(JAN_3, kcal=900)], made=made(JAN_4))
    lag = export_file([quick_day(JAN_3, 500, expenditure=2000)], [food(JAN_3, kcal=900)], made=made(JAN_4))
    assert merge(gap)[JAN_3]["partly_logged"] == merge(lag)[JAN_3]["partly_logged"] == 1
    assert merge(older)[JAN_3]["partly_logged"] == 0


@pytest.mark.parametrize(("made_at", "day", "unfinished"), [
    ("2026-01-05T12:00:00", JAN_5, 1), ("2026-01-05T12:00:00", JAN_4, 0), ("2026-01-06T00:30:00", JAN_5, 0),
    (None, JAN_5, 1), (None, JAN_4, 0),
])
def test_unfinished_steps(merge, made_at, day, unfinished):
    body = export_file([quick_day(JAN_4, steps=8000), quick_day(JAN_5, steps=2000)], made=made_at)
    assert merge(body)[day]["steps_unfinished"] == unfinished


def test_steps_are_marked_by_the_export_they_come_from(merge):
    during = export_file([quick_day(JAN_4, steps=2000)], made=made(JAN_4, "12:00:00"))
    without_steps = export_file([quick_day(JAN_4), quick_day(JAN_5)], made=made(JAN_5))
    with_steps = export_file([quick_day(JAN_4, steps=9000), quick_day(JAN_5)], made=made(JAN_5))
    assert merge(during, without_steps)[JAN_4]["steps_unfinished"] == 1
    assert merge(during, with_steps)[JAN_4]["steps_unfinished"] == 0
    assert merge(without_steps)[JAN_5]["steps_unfinished"] == 0  # there are none


def test_a_strength_only_export_changes_only_the_list_of_files(tables):
    body = export_file([quick_day(JAN_3, 2000)], [food(JAN_3)], made=made(JAN_3))
    strength = export_file(sessions=[strength_set(JAN_5)])
    before, after = tables(body), tables(body, strength)
    changed = {name for name in before if before[name] != after[name]}
    assert changed == {"indexed_sources", "macrofactor_exports"}


def test_the_list_of_files(tables):
    body = export_file([quick_day(JAN_3, 900, expenditure=2000), quick_day(JAN_4)], [food(JAN_3, kcal=900)])
    merged, key = tables(body), read_export_file(body).key
    assert merged["indexed_sources"] == [{
        "source_key": key, "etag": '"e"', "exported_at": "2026-01-05T12:00:00.000000"}]
    assert merged["macrofactor_exports"] == [{
        "source_key": key, "rank": f"{JAN_4} 2026-01-05T12:00:00.000000 2026-01-10T00:00:00Z {key}", "made_on": JAN_5,
        "last_day": JAN_4, "partial_day": JAN_3, "food_log_complete": 1}]


def test_knows_an_export(tmp_path):
    export = read_export_file(export_file([quick_day(JAN_3, 2000)]))
    with closing(health_index.create(tmp_path / "health.sqlite")) as connection:
        assert not knows(connection, export.key)
        add_export(connection, export, export.key, '"e"', UPLOADED)
        assert knows(connection, export.key)


def test_findings_are_stored(tables):
    body = export_file([quick_day(JAN_3, 2000)], rename={"Steps": "Schritte"}, sheets={"New Sheet": [["x"]]})
    key = read_export_file(body).key
    assert tables(body)["export_findings"] == sorted([
        {"source_key": key, "kind": "missing_column", "sheet": "Quick Export", "name": "Steps"},
        {"source_key": key, "kind": "unknown_column", "sheet": "Quick Export", "name": "Schritte"},
        {"source_key": key, "kind": "unknown_sheet", "sheet": "New Sheet", "name": ""},
    ], key=str)


def test_every_order_gives_the_same_rows(tables):
    exports = [
        export_file([quick_day(JAN_3, 1500, steps=3000, expenditure=2000), quick_day(JAN_4, 900, expenditure=2000)],
                    [food(JAN_3, "A", 1500), food(JAN_4, "A", 900)], made=made(JAN_4)),
        export_file([quick_day(JAN_3, steps=3500), quick_day(JAN_4, 1000, expenditure=2000, steps=100)],
                    [food(JAN_4, "B", 1300)], made=made(JAN_5)),  # the same latest date, and the Food Log is ahead
        export_file([quick_day(JAN_3, 1600), quick_day(JAN_4, weight=80)], [food(JAN_3, "C", 1700)], made=None),
        export_file([quick_day(JAN_4, 1900), quick_day(JAN_5, 800, expenditure=2000)],
                    [food(JAN_4, "D", 1900), food(JAN_5, "D", 800)], made=made(JAN_5),
                    rename={"Protein (g)": "Renamed"}),
        export_file(sessions=[strength_set(JAN_5)], made=made(JAN_5)),
    ]
    found = [tables(*order) for order in itertools.permutations(exports)]
    assert len(found) == 120
    assert all(rows == found[0] for rows in found)
    assert [row["calories_kcal"] for row in found[0]["daily_nutrition_logs"]] == [1500, 1900, 800]
