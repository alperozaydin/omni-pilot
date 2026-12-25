"""Linked Strength Sessions as the server reads them, and the calculations on their sets."""
from __future__ import annotations

import pytest

from omni_pilot_cloud.server.strength import (
    Done,
    Set,
    best_set,
    change_between,
    change_since,
    e1rm,
    left_out_note,
    linked_sessions,
    set_text,
    sets_text,
    similarity,
    unlinked_sessions,
)
from tests_cloud.helpers import connect, export_file, lift, strength_set

DAY = "2026-01-05"


@pytest.mark.parametrize(("exercise", "one", "expected"), [
    ("Test Row", Set(20, 10, 2), 28.0), ("Test Row", Set(20, 10, 3), None), ("Test Row", Set(20, 12, 0), 28.0),
    ("Test Row", Set(20, 10, None), None), ("Test Row", Set(None, 10, 2), None), ("Test Row", Set(20, None, 2), None),
    ("Weighted Test Dip", Set(10, 8, 2), None), ("weighted test dip", Set(10, 8, 2), None)])
def test_e1rm(exercise, one, expected):
    assert e1rm(exercise, one) == (expected if expected is None else pytest.approx(expected))


@pytest.mark.parametrize(("exercise", "sets", "best"), [
    ("Test Row", [Set(25, 4, 0), Set(22.5, 9, 2)], 1),
    ("Test Row", [Set(30, 15, 2), Set(20, 8, 2)], 1),
    ("Test Row", [Set(20, 14, 2), Set(22.5, 13, 2), Set(22.5, 15, 1)], 2),
    ("Test Push-Up", [Set(None, 12, 1), Set(None, 15, 2), Set(None, 14, 0)], 1),
    ("Test Row", [Set(20, 12, 0), Set(20, 10, 2)], 1),
    ("Test Row", [Set(20, 10, 2), Set(20, 10, 2)], 0),
    ("Test Push-Up", [Set(None, 12, None), Set(None, 12, 0), Set(None, 12, 1)], 2),
    ("Weighted Test Dip", [Set(10, 8, 2), Set(12.5, 5, 0)], 1),
], ids=["highest e1RM though lighter", "an e1RM beats a heavier set", "heaviest, then most reps", "most reps",
        "same e1RM, higher RIR", "the earlier one", "same reps, higher RIR", "weighted: the heaviest"])
def test_best_set(exercise, sets, best):
    assert best_set(exercise, sets) is sets[best]


@pytest.mark.parametrize(("one", "text"), [
    (Set(20, 10, 2), "20 × 10 @2"), (Set(None, 15, 2), "15 @2"), (Set(20, 10, None), "20 × 10"),
    (Set(20, None, None), "20 × –"), (Set(None, None, None), "–"), (Set(22.5, 8, 0.5), "22.5 × 8 @0.5"),
    (Set(20, 10, 0), "20 × 10 @0")])
def test_set_text(one, text):
    assert set_text(one) == text


def test_sets_text():
    assert sets_text([Set(20, 10, 2), Set(None, 9, 1)]) == "20 × 10 @2, 9 @1"


def done(*sets: tuple) -> Done:
    return Done("Test Row", None, tuple(Set(*one) for one in sets))


@pytest.mark.parametrize(("now", "before", "text"), [
    (done((22.5, 9, 2), (22.5, 8, 1)), done((20, 10, 2), (20, 9, 1)), "+2.5 kg, −2 reps"),
    (done((20, 10, 2), (20, 12, 1)), done((20, 10, 2), (20, 9, 1)), "same load, +3 reps"),
    (done((None, 15, 2), (None, 14, 1), (None, 12, 0)), done((None, 15, 2), (None, 12, 1)), "+14 reps, +1 set"),
    (done((20, 10, 2)), done((20, 10, 0)), "same load, same reps"),
    (done((None, 10, 2)), done((None, 10, 0)), "same reps"),
    (done((20, 10, 2)), done((20, 10, 2), (20, 1, 0), (10, 1, 0)), "same load, −2 reps, −2 sets"),
    (done((20, 11, 2)), done((20, 10, 2)), "same load, +1 rep"),
    (done((10, 8, 2)), done((None, 8, 2)), "with 10 kg instead of no load, same reps"),
    (done((None, 8, 2)), done((10, 8, 2)), "without load instead of 10 kg, same reps"),
    (done((17.5, 8, 2)), done((20, 8, 2)), "−2.5 kg, same reps"),
    (done((20, None, 2)), done((22.5, 8, 2)), "−2.5 kg"),
    (done((20, None, 2), (20, 8, 2)), done((20, 8, 2)), "same load, same reps, +1 set"),
    (done((None, None, None)), done((None, None, None)), ""),
])
def test_change_since(now, before, text):
    assert change_since(now, before) == text


@pytest.mark.parametrize(("exercise", "first", "last", "text"), [
    ("Test Row", Set(20, 10, 2), Set(22.5, 9, 2), "+2.5 kg, −1 rep, e1RM +2.8 kg (+10%)"),
    ("Test Row", Set(22.5, 9, 2), Set(20, 10, 2), "−2.5 kg, +1 rep, e1RM −2.8 kg (−9%)"),
    ("Test Row", Set(20, 10, 2), Set(20, 10, 2), "same load, same reps, same e1RM"),
    ("Test Row", Set(20, 14, 2), Set(22.5, 9, 2), "+2.5 kg, −5 reps"),
    ("Test Push-Up", Set(None, 12, 1), Set(None, 15, 2), "+3 reps"),
    ("Weighted Test Dip", Set(None, 12, 1), Set(5, 8, 1), "with 5 kg instead of no load, −4 reps"),
    ("Test Row", Set(20, None, 2), Set(20, 8, 2), "same load"),
])
def test_change_between(exercise, first, last, text):
    assert change_between(exercise, first, last) == text


def test_similarity():
    assert similarity({"a", "b", "c"}, {"a", "b", "d"}) == 0.5
    assert similarity(["a"], ["b"]) == similarity([], []) == 0
    assert similarity(["a", "b"], ("b", "a")) == 1


def one_session(tmp_path, *rows: dict):
    [session] = linked_sessions(connect(tmp_path, lift("A"), export_file(sessions=rows)))["A"]
    return session


def test_only_linked_sessions_count(tmp_path):
    connection = connect(tmp_path, lift("A"), export_file(sessions=[
        strength_set("2026-01-03", workout="Test Program (Upper A)"), strength_set(DAY),
        strength_set("2026-01-01"), strength_set("2026-01-01", duration=1000)]))
    assert {name: [one.name for one in found] for name, found in linked_sessions(connection).items()} == {
        "A": ["Lower A"]}
    assert [(one.date, one.duration_s) for one in unlinked_sessions(connection, "2026-01-01", DAY)] == [
        ("2026-01-01", 3000), ("2026-01-01", 1000), ("2026-01-03", 3000)]
    assert left_out_note(connection, "2026-01-01", DAY) == (
        "3 sessions in MacroFactor have no linked Watch Workout and don't count here: "
        "Thu 1 Jan 2026, Sat 3 Jan 2026.")
    assert left_out_note(connection, "2026-01-02", DAY) == (
        "1 session in MacroFactor has no linked Watch Workout and doesn't count here: Sat 3 Jan 2026.")
    assert left_out_note(connection, "2026-01-04", DAY) is None


def test_two_sessions_of_a_workout_are_in_the_days_order(tmp_path):
    connection = connect(tmp_path, lift("A", seconds=4000), export_file(sessions=[
        strength_set(DAY, workout="Z", duration=2500), strength_set(DAY, workout="A", duration=1500)]))
    assert [one.name for one in linked_sessions(connection)["A"]] == ["Z", "A"]


def test_warm_ups_are_only_counted(tmp_path):
    session = one_session(
        tmp_path, strength_set(DAY, weight=100, kind="Warm-Up Set"), strength_set(DAY), strength_set(DAY, kind=None),
        strength_set(DAY, kind="Failure Set"), strength_set(DAY, "Test Curl", kind="Warm-Up Set"))
    assert session.warm_ups == 2
    assert [(one.exercise, len(one.sets), max(row.load for row in one.sets)) for one in session.exercises] == [
        ("Test Squat", 3, 50)]


def test_an_exercise_twice_in_a_session_is_one(tmp_path):
    session = one_session(
        tmp_path, strength_set(DAY, "Test Squat ∈ SS1", 50), strength_set(DAY, "Test Curl ∈ SS1", 10),
        strength_set(DAY, "Test Squat", 40))
    assert [(one.exercise, one.superset, [row.load for row in one.sets]) for one in session.exercises] == [
        ("Test Squat", "SS1", [50, 40]), ("Test Curl", "SS1", [10])]


def test_a_load_of_zero_is_no_load(tmp_path):
    session = one_session(tmp_path, strength_set(DAY, weight=0), strength_set(DAY, weight=None))
    assert [row.load for row in session.exercises[0].sets] == [None, None]


def test_a_set_without_reps_does_not_stop_anything(tmp_path):
    [plank] = one_session(tmp_path, strength_set(DAY, "Test Plank", None, None, None)).exercises
    assert sets_text(plank.sets) == "–"
    assert best_set("Test Plank", plank.sets) == Set(None, None, None)
    assert change_since(plank, plank) == change_between("Test Plank", plank.sets[0], plank.sets[0]) == ""


def test_aliases_are_applied(tmp_path):
    connection = connect(tmp_path, lift("A"), export_file(sessions=[
        strength_set(DAY, "Test  DIP"), strength_set(DAY, "weighted test dip"), strength_set(DAY, "Test Row")]))
    connection.execute("INSERT INTO exercise_aliases VALUES ('test dip', 'Weighted Test Dip')")
    [session] = linked_sessions(connection)["A"]
    assert [(one.exercise, len(one.sets)) for one in session.exercises] == [("Weighted Test Dip", 2), ("Test Row", 1)]
    dip = session.exercises[0]
    assert e1rm(dip.exercise, dip.sets[0]) is None


def test_upper_and_lower_case_make_no_other_exercise(tmp_path):
    """The latest spelling counts."""
    connection = connect(tmp_path, lift("A"), lift("B", "2026-01-06T09:00:00+01:00"), export_file(sessions=[
        strength_set(DAY, "Test row"), strength_set("2026-01-06", "Test Row")]))
    assert {one.exercises[0].exercise for found in linked_sessions(connection).values() for one in found} == {
        "Test Row"}
