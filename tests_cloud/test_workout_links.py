"""Which Watch Workouts and Strength Sessions of a day belong together. Times are in seconds."""
from __future__ import annotations

import pytest

from omni_pilot_cloud.workout_links import SessionTime, WorkoutTimes, match, why_missing
from tests_cloud.helpers import connect, export_file, lift, quick_day, strength_set

BREAK = 900


def workouts(*active: float | None) -> list[WorkoutTimes]:
    """a, b … one after the other, with a break of 15 minutes between them."""
    found, start = [], 0.0
    for name, seconds in zip("abc", active):
        found.append(WorkoutTimes(name, seconds, start, start + (seconds or 0)))
        start += (seconds or 0) + BREAK
    return found


def sessions(*durations: float | None) -> list[SessionTime]:
    return [SessionTime(name, seconds) for name, seconds in zip("xyz", durations)]


def links(active: tuple, durations: tuple) -> tuple[str, dict[str, str]]:
    """The links as "ax by" and the reasons."""
    found = match(workouts(*active), sessions(*durations))
    return " ".join(sorted(workout + session for workout, session in found.links)), found.reasons


@pytest.mark.parametrize(("gap", "linked"), [(300, True), (301, False), (-300, True), (-301, False)])
def test_one_to_one(gap, linked):
    assert links((2700,), (2700 + gap,)) == (("ax", {}) if linked else ("", {"a": "too_far"}))


def test_two_and_two_of_similar_length_are_paired_in_order():
    assert links((2700, 2750), (2779, 2808)) == ("ax by", {})
    assert links((2750, 2700), (2700, 2750)) == ("ax by", {})  # by their order, not by the smaller gap


@pytest.mark.parametrize(("active", "durations"), [((2700, 3100), (3150, 2650)), ((2700, 2900), (3050, 2800))])
def test_the_only_pairing_that_fits_is_used(active, durations):
    assert links(active, durations) == ("ay bx", {})


def test_one_workout_with_two_similar_sessions_stays_unlinked():
    assert links((2700,), (2779, 2808)) == ("", {"a": "ambiguous"})


def test_two_similar_workouts_with_one_session_stay_unlinked():
    assert links((2700, 2750), (2720,)) == ("", {"a": "ambiguous", "b": "ambiguous"})


def test_a_record_with_several_matches_takes_no_part_in_totals():
    """a matches x and y, so neither is added to z for b."""
    assert links((2700, 4200), (2650, 2720, 1500)) == ("", {"a": "ambiguous", "b": "too_far"})


@pytest.mark.parametrize(("gap", "linked"), [(300, True), (301, False)])
def test_one_workout_for_two_sessions(gap, linked):
    assert links((4000,), (2500, 1500 + gap)) == (("ax ay", {}) if linked else ("", {"a": "too_far"}))


@pytest.mark.parametrize(("session", "linked"), [(2400, True), (3300, True), (2850, False)])
def test_two_workouts_for_one_session_by_sum_and_by_span(session, linked):
    """20 minutes, a break of 15 and 20 minutes again."""
    expected = ("ax bx", {}) if linked else ("", {"a": "too_far", "b": "too_far"})
    assert links((1200, 1200), (session,)) == expected


def test_without_an_end_only_the_sum_counts():
    pair = [WorkoutTimes("a", 1200, 0, None), WorkoutTimes("b", 1200, 2100, None)]
    assert match(pair, sessions(2400)).links == {("a", "x"), ("b", "x")}
    assert match(pair, sessions(3300)) == (set(), {"a": "too_far", "b": "too_far"})


def test_a_total_that_fits_twice_stays_unlinked():
    assert links((4000,), (2500, 1500, 1450)) == ("", {"a": "ambiguous"})


def test_one_to_one_comes_before_totals():
    assert links((4000, 3000), (2500, 1500, 3010)) == ("ax ay bz", {})


@pytest.mark.parametrize(("active", "durations"), [((None,), (2700,)), ((2700,), (None,)), ((None,), (None,))])
def test_without_a_duration_nothing_matches(active, durations):
    assert links(active, durations) == ("", {"a": "no_duration"})


def test_a_session_with_a_duration_that_is_too_far_counts_before_one_without():
    assert links((2700,), (None, 5000)) == ("", {"a": "too_far"})


def test_a_workout_without_a_leftover_session_has_no_reason():
    assert links((2700, 5000), (2700,)) == ("ax", {})
    assert links((2700,), ()) == ("", {})


def rows(connection, table: str) -> list[tuple]:
    return sorted(tuple(row) for row in connection.execute(f"SELECT * FROM {table}"))


DAY = "2026-01-05"


def test_both_strength_types_are_linked_and_others_are_not(tmp_path):
    connection = connect(
        tmp_path, lift("TRADITIONAL"), lift("FUNCTIONAL", "2026-01-06T09:00:00+01:00",
                                            activityType="functionalStrengthTraining"),
        lift("CLIMB", "2026-01-05T07:00:00+01:00", activityType="climbing"),
        lift("UNKNOWN", "2026-01-05T06:00:00+01:00", activityType=None),
        export_file(sessions=[strength_set(DAY), strength_set("2026-01-06")]))
    assert rows(connection, "workout_links") == [("FUNCTIONAL", "2026-01-06 3000 1"),
                                                 ("TRADITIONAL", "2026-01-05 3000 1")]
    assert rows(connection, "unlinked_workouts") == []


def test_only_the_same_date_is_linked(tmp_path):
    """The workout's date is its local one: this one began on 4 January in UTC."""
    connection = connect(tmp_path, lift("NIGHT", "2026-01-05T00:10:00+01:00"),
                         export_file(sessions=[strength_set("2026-01-04"), strength_set("2026-01-06")]))
    assert rows(connection, "workout_links") == rows(connection, "unlinked_workouts") == []


def test_a_reason_is_stored_for_a_day_with_an_unlinked_session(tmp_path):
    connection = connect(tmp_path, lift("SHORT", seconds=600), lift("OTHER-DAY", "2026-01-06T09:00:00+01:00"),
                         export_file(sessions=[strength_set(DAY)]))
    assert rows(connection, "workout_links") == []
    assert rows(connection, "unlinked_workouts") == [("SHORT", "too_far")]


def test_pairs_follow_the_start_and_the_order_in_the_export(tmp_path):
    connection = connect(
        tmp_path, lift("LATER", "2026-01-05T18:00:00+01:00"), lift("EARLIER", "2026-01-05T09:00:00+01:00"),
        export_file(sessions=[strength_set(DAY, workout="Test Program (Z)", duration=3010),
                              strength_set(DAY, workout="Test Program (A)", duration=2990)]))
    assert rows(connection, "workout_links") == [("EARLIER", "2026-01-05 3010 1"), ("LATER", "2026-01-05 2990 1")]


def test_the_real_break_between_two_workouts_counts(tmp_path):
    """Active times of 20 minutes each, 55 minutes from the first start to the last end."""
    connection = connect(tmp_path, lift("A", "2026-01-05T09:00:00+01:00", seconds=1200),
                         lift("B", "2026-01-05T09:30:00+01:00", seconds=1200),
                         export_file(sessions=[strength_set(DAY, duration=3300)]))
    assert rows(connection, "workout_links") == [("A", "2026-01-05 3300 1"), ("B", "2026-01-05 3300 1")]


@pytest.mark.parametrize(("export", "reason"), [
    (export_file(sessions=[strength_set("2026-01-04"), strength_set("2026-01-06")]), "not_logged"),
    (export_file([quick_day("2026-01-06", 2000)], sessions=[strength_set("2026-01-04")]), "not_reached"),
    (None, "no_export"),
])
def test_why_missing_works_without_named_rows(tmp_path, export, reason):
    """The ingest function reads the index with plain rows, the server with named ones."""
    connection = connect(tmp_path, lift("LIFT"), *([export] if export else []))
    named = why_missing(connection, "LIFT", DAY)
    connection.row_factory = None
    assert why_missing(connection, "LIFT", DAY) == named == reason


def test_why_missing_gives_the_stored_reason_without_named_rows(tmp_path):
    connection = connect(tmp_path, lift("SHORT", seconds=600), export_file(sessions=[strength_set(DAY)]))
    connection.row_factory = None
    assert why_missing(connection, "SHORT", DAY) == "too_far"
