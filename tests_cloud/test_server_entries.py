"""Workout Entries: which workouts and sessions are one training, and why a strength workout has no sets."""
from __future__ import annotations

import pytest

from omni_pilot_cloud.server.entries import entries, last_times, same_workouts_before
from omni_pilot_cloud.server.workouts import by_id, in_period
from tests_cloud.helpers import connect, export_file, lift, quick_day, sample_run, strength_set

DAY = "2026-01-05"


def all_entries(connection, first: str = "2025-01-01", last: str = "2026-12-31"):
    """Newest first."""
    return entries(connection, in_period(connection, first, last, None))


def shown(connection) -> list[tuple[list[str], list[str | None], str | None]]:
    return [([one.workout_id for one in entry.workouts], [one.name for one in entry.sessions], entry.missing)
            for entry in all_entries(connection)]


def start(day: int, time: str = "09:00") -> str:
    return f"2026-01-{day:02d}T{time}:00+01:00"


@pytest.mark.parametrize(("export", "missing"), [
    (None, "no_export"),
    (export_file([quick_day("2026-01-04")], sessions=[strength_set("2026-01-03")]), "no_export"),
    (export_file([quick_day("2026-01-06")], sessions=[strength_set("2026-01-06")]), "no_export"),
    (export_file([quick_day(DAY)], sessions=[strength_set("2026-01-03")]), "not_reached"),
    (export_file([quick_day(DAY)]), "not_reached"),
    (export_file([quick_day("2026-01-04")], sessions=[strength_set("2026-01-06")]), "not_logged"),
    (export_file(sessions=[strength_set(DAY, duration=1810)]), "too_far"),
    (export_file(sessions=[strength_set(DAY), strength_set(DAY, duration=2990)]), "ambiguous"),
    (export_file(sessions=[strength_set(DAY, duration=None)]), "no_duration"),
], ids=["none", "ends before", "begins after", "no later session", "no session at all", "a later session", "too far",
        "two that fit", "no duration"])
def test_why_there_are_no_sets(tmp_path, export, missing):
    documents = [lift("A")] if export is None else [lift("A"), export]
    assert shown(connect(tmp_path, *documents)) == [(["A"], [], missing)]


def test_a_later_session_has_to_be_in_an_export_that_covers_the_day(tmp_path):
    covers = export_file([quick_day(DAY)], sessions=[strength_set("2026-01-03")])
    begins_later = export_file(sessions=[strength_set("2026-01-08")])
    assert shown(connect(tmp_path, lift("A"), covers, begins_later)) == [(["A"], [], "not_reached")]


def test_only_strength_workouts_lack_sets(tmp_path):
    assert shown(connect(tmp_path, sample_run())) == [(["TEST-1"], [], None)]


def test_two_workouts_of_one_session_are_one_entry(tmp_path):
    connection = connect(
        tmp_path, lift("A", start(5, "09:00"), 1200, effort={"rated": 6}), sample_run(),
        lift("B", start(5, "09:30"), 2400, statistics={"heartRate": {"average": 137}}), lift("OLDER", start(3)),
        export_file(sessions=[strength_set(DAY, reps=8, duration=3600),
                              strength_set(DAY, "Test Row", reps=10, duration=3600)]))
    found = all_entries(connection)
    assert [[one.workout_id for one in entry.workouts] for entry in found] == [["A", "B"], ["TEST-1"], ["OLDER"]]
    pair = found[0]
    assert (pair.first.workout_id, pair.exercises, pair.sets, pair.reps) == (
        "A", frozenset({"Test Squat", "Test Row"}), 2, 18)
    assert (pair.duration_s, pair.avg_heart_rate, pair.zone3_s, pair.effort_text) == (3600, 134, 1800, "6 / 7")
    for name in "AB":
        [alone] = entries(connection, [by_id(connection, name)])
        assert alone == pair


def test_figures_of_two_workouts_are_a_gap_when_one_is_missing(tmp_path):
    bare = lift("B", start(5, "09:30"), 1200, statistics={}, effort={})
    connection = connect(tmp_path, lift("A", seconds=1200), {**bare, "zones": []},
                         export_file(sessions=[strength_set(DAY, duration=2400, reps=None)]))
    [pair] = all_entries(connection)
    assert (pair.duration_s, pair.avg_heart_rate, pair.zone3_s, pair.effort_text, pair.reps) == (
        2400, None, None, "7 / –", None)


def history(tmp_path):
    """Four trainings; the one on the 3rd was not recorded by the watch."""
    rows = [
        *(strength_set("2026-01-01", name, 20) for name in ("Test Squat", "Test Row")),
        *(strength_set("2026-01-02", name, 25, workout="Other Program (Mix)") for name in ("Test Row", "Test Curl")),
        *(strength_set("2026-01-03", name, 99) for name in ("Test Squat", "Test Row", "Test Dip")),
        *(strength_set(DAY, name, 30) for name in ("Test Squat", "Test Row", "Test Dip")),
    ]
    return connect(tmp_path, *(lift(f"DAY-{day}", start(day)) for day in (1, 2, 5)), export_file(sessions=rows))


def test_last_times_come_from_any_earlier_linked_session(tmp_path):
    connection = history(tmp_path)
    [entry] = entries(connection, [by_id(connection, "DAY-5")])
    found = last_times(connection, entry)
    assert {name: (day, done.sets[0].load) for name, (day, done) in found.items()} == {
        "Test Squat": ("2026-01-01", 20), "Test Row": ("2026-01-02", 25)}


def test_the_same_workout_shares_half_of_all_exercises(tmp_path):
    connection = history(tmp_path)
    [entry] = entries(connection, [by_id(connection, "DAY-5")])  # shares 2 of 3 with day 1 and 1 of 4 with day 2
    assert [other.first.workout_id for other in same_workouts_before(connection, entry)] == ["DAY-1"]
    assert same_workouts_before(connection, entry, limit=0) == []


def test_without_sets_all_strength_workouts_are_the_same(tmp_path):
    connection = connect(tmp_path, *(lift(f"DAY-{day}", start(day)) for day in range(1, 9)), sample_run(),
                         export_file(sessions=[strength_set("2026-01-07")]))
    [entry] = entries(connection, [by_id(connection, "DAY-8")])
    assert [other.first.workout_id for other in same_workouts_before(connection, entry)] == [
        "DAY-7", "DAY-6", "DAY-5", "DAY-4", "DAY-3"]
    [run] = entries(connection, [by_id(connection, "TEST-1")])
    assert same_workouts_before(connection, run) == []
