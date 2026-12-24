"""Strength data of MacroFactor exports merged into the Health Index: the rows afterwards, whatever the order."""
from __future__ import annotations

import itertools
import json

import pytest

from omni_pilot_cloud.export_file import read_export_file
from tests_cloud.helpers import export_file, food, muscle_sheets, quick_day, strength_set

JAN_3, JAN_4, JAN_5 = "2026-01-03", "2026-01-04", "2026-01-05"
OLDER, NEWER = "2026-01-04T12:00:00", "2026-01-05T12:00:00"


def sets(day: str, *exercises: str, **cells: object) -> list[dict]:
    return [strength_set(day, exercise, **cells) for exercise in exercises]


def strength(*sessions: dict, made: str | None = OLDER, until: str = JAN_5, **options: object) -> bytes:
    """An export that covers the days up to `until`, so `made` decides the rank."""
    return export_file([quick_day(until)], sessions=sessions, made=made, **options)


def program(name: str) -> list[list]:
    return [[f"Program: {name}", "Cycles: 4"], ["Block 1"], ["Cycle 1", "Exercise"], ["Lower A", "Test Squat"]]


@pytest.fixture
def merged(tables):
    """merged(export, …) → by session key: its name and exercises. The same for every order of the exports."""

    def build(*exports: bytes) -> dict[str, tuple[str | None, list[str]]]:
        found = [tables(*order) for order in itertools.permutations(exports)]
        assert all(rows == found[0] for rows in found)
        by_session = {row["session_key"]: (row["name"], []) for row in found[0]["strength_sessions"]}
        for row in sorted(found[0]["strength_sets"], key=lambda row: row["position"]):
            by_session[row["session_key"]][1].append(row["exercise"])
        return by_session

    return build


def test_a_session_has_all_its_fields(tables):
    body = strength({**strength_set(JAN_3, "Test Row ∈ SS1", 22.5, 9, 2), "Exercise Base Weight (kg)": 20,
                     "Duration": "0:30", "Distance short (m)": 40, "Distance long (km)": 1.5},
                    strength_set(JAN_3, None),
                    strength_set(JAN_3, weight=None, reps=None, rir=None, kind="Warm-Up Set"))
    rows, key = tables(body), read_export_file(body).key
    assert rows["strength_sessions"] == [{
        "session_key": "2026-01-03 3000 1", "date": JAN_3, "duration_s": 3000, "position": 1,
        "program": "Test Program", "name": "Lower A", "source_key": key, "position_source_key": key}]
    assert rows["strength_sets"] == [
        {"session_key": "2026-01-03 3000 1", "position": 1, "exercise": "Test Row", "superset": "SS1",
         "set_type": "Standard Set", "weight_kg": 22.5, "reps": 9, "rir": 2, "base_weight_kg": 20, "duration": "0:30",
         "distance_short_m": 40, "distance_long_km": 1.5},
        {"session_key": "2026-01-03 3000 1", "position": 2, "exercise": "Test Squat", "superset": None,
         "set_type": "Warm-Up Set", "weight_kg": None, "reps": None, "rir": None, "base_weight_kg": None,
         "duration": None, "distance_short_m": None, "distance_long_km": None}]
    [export] = rows["macrofactor_exports"]
    assert (export["first_date"], export["latest_date"], export["last_session_day"], export["workout_log_complete"]) \
        == (JAN_3, JAN_5, JAN_3, 1)


def test_the_version_with_the_most_sets_wins(merged):
    older = strength(*sets(JAN_3, "Test Squat", "Test Squat", "Test Curl"))
    newer = strength(*sets(JAN_3, "Test Squat", "Test Squat"), made=NEWER)
    assert merged(older, newer) == {"2026-01-03 3000 1": ("Lower A", ["Test Squat", "Test Squat", "Test Curl"])}


def test_with_equal_sets_the_newer_version_wins(merged):
    older = strength(*sets(JAN_3, "Old Test Row"))
    newer = strength(*sets(JAN_3, "Test Row", workout="New Program (Pull)"), made=NEWER)
    assert merged(older, newer) == {"2026-01-03 3000 1": ("Pull", ["Test Row"])}


def test_an_incomplete_workout_log_never_replaces_a_complete_one(merged):
    complete = strength(*sets(JAN_3, "Test Squat"))
    incomplete = strength(*sets(JAN_3, "Test Squat", "Test Curl"), *sets(JAN_4, "Test Row"), made=NEWER,
                          rename={"RIR": "Renamed"})
    assert merged(complete, incomplete) == {
        "2026-01-03 3000 1": ("Lower A", ["Test Squat"]), "2026-01-04 3000 1": ("Lower A", ["Test Row"])}


def test_two_sessions_of_a_day_stay_two(merged):
    other = {"workout": "Test Program (Upper A)"}
    same = strength(*sets(JAN_3, "Test Squat"), *sets(JAN_3, "Test Row", **other))
    assert merged(same, strength(*sets(JAN_3, "Test Squat"), *sets(JAN_3, "Test Row", **other), made=NEWER)) == {
        "2026-01-03 3000 1": ("Lower A", ["Test Squat"]), "2026-01-03 3000 2": ("Upper A", ["Test Row"])}
    assert len(merged(strength(*sets(JAN_3, "Test Squat"), *sets(JAN_3, "Test Row", duration=1800, **other)))) == 2


def test_the_order_of_a_day_comes_from_the_newest_export(tables):
    a = {"workout": "Test Program (A)", "duration": 3000}
    b = {"workout": "Test Program (B)", "duration": 1800}
    older = strength(*sets(JAN_3, "Test Squat", "Test Curl", **a), *sets(JAN_3, "Test Row", "Test Dip", **b))
    newer = strength(*sets(JAN_3, "Test Row", **b), *sets(JAN_3, "Test Squat", **a), made=NEWER)
    for order in ((older, newer), (newer, older)):
        rows = tables(*order)
        assert {row["name"]: row["position"] for row in rows["strength_sessions"]} == {"A": 2, "B": 1}
        assert len(rows["strength_sets"]) == 4


def test_muscle_groups_with_the_highest_total_win(tables):
    def export(made: str, sets: dict[str, float]) -> bytes:
        return export_file([quick_day(JAN_5)], sheets=muscle_sheets((JAN_3, sets)), made=made)

    def groups(*exports: bytes) -> dict[str, tuple[float, float]]:
        found = [tables(*order) for order in itertools.permutations(exports)]
        assert all(rows == found[0] for rows in found)
        return {row["muscle_group"]: (row["sets"], row["volume_kg"]) for row in found[0]["muscle_group_daily"]}

    more, less = {"Quads": 3, "Abs": 1.5}, {"Quads": 3, "Biceps": 1}
    assert groups(export(OLDER, more), export(NEWER, less)) == {"Quads": (3, 300), "Abs": (1.5, 150)}
    assert groups(export(OLDER, less), export(NEWER, {"Triceps": 4})) == {"Triceps": (4, 400)}
    tenths = {"Quads": 0.1, "Abs": 0.2, "Biceps": 0.3}  # their plain sum depends on the order
    assert set(groups(export(OLDER, {"Chest": 0.6}), export(NEWER, tenths))) == set(tenths)


def test_the_newest_program_with_content_wins(tables):
    def export(made: str, name: str | None) -> bytes:
        return export_file([quick_day(JAN_5)], sheets={"Active Program": program(name)} if name else None, made=made)

    exports = [export("2026-01-03T12:00:00", "First"), export(OLDER, "Second"), export(NEWER, None)]
    for order in itertools.permutations(exports):
        [row] = tables(*order)["active_program"]
        stored = json.loads(row["program_json"])
        assert (stored["name"], stored["blocks"][0]["cycles"][0]["days"][0]["name"]) == ("Second", "Lower A")
        assert row["source_key"] == read_export_file(exports[1]).key


def test_a_workout_log_without_a_key_column_changes_no_session(merged):
    renamed = strength(*sets(JAN_3, "Test Squat", "Test Curl"), made=NEWER, rename={"Set Type": "Renamed"})
    assert merged(strength(*sets(JAN_3, "Test Squat")), renamed) == {"2026-01-03 3000 1": ("Lower A", ["Test Squat"])}


def test_every_order_gives_the_same_strength_rows(tables):
    upper = {"workout": "Test Program (Upper A)", "duration": 1800}
    exports = [
        strength(*sets(JAN_3, "Test Squat", "Test Curl"), *sets(JAN_3, "Test Row", **upper), until=JAN_4,
                 sheets={**muscle_sheets((JAN_3, {"Quads": 2})), "Active Program": program("First")}),
        strength(*sets(JAN_3, "Test Row", **upper), *sets(JAN_3, "Test Squat"), *sets(JAN_4, "Test Dip"), until=JAN_4,
                 made=NEWER, sheets=muscle_sheets((JAN_3, {"Quads": 1.5, "Lats": 0.5}))),
        strength(*sets(JAN_3, "Test Squat", "Test Curl", "Test Dip"), *sets(JAN_5, "Test Dip"), made=NEWER,
                 rename={"Reps": "Renamed"}),
        strength(*sets(JAN_4, "New Test Dip", workout="New Program (Push)"), until=JAN_4, made=None,
                 sheets={"Active Program": program("Second")}),
        export_file(sessions=sets(JAN_4, "Newer Test Dip"), foods=[food(JAN_3)], made=NEWER),
    ]
    found = [tables(*order) for order in itertools.permutations(exports)]
    assert len(found) == 120
    assert all(rows == found[0] for rows in found)
    assert [(row["session_key"], row["name"], row["position"]) for row in found[0]["strength_sessions"]] == [
        ("2026-01-03 1800 1", "Upper A", 1), ("2026-01-03 3000 1", "Lower A", 1),
        ("2026-01-04 3000 1", "Lower A", 1), ("2026-01-05 3000 1", "Lower A", 1)]
