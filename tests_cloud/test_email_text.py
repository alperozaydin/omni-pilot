"""When the Ingest Check sends an email, and what it says. Today is Mon 12 Jan 2026."""
from dataclasses import replace
from datetime import date

import pytest

from omni_pilot_cloud.email_text import email_for
from omni_pilot_cloud.open_problems import Problem

TODAY = date(2026, 1, 12)
UNREADABLE = Problem(
    "unreadable:a", "unreadable", False, "A Watch Workout uploaded on Mon 5 Jan 2026 can't be read.",
    "Export that workout again from My Workouts.", None, since="2026-01-12")
MISSING = Problem(
    "missing_data", "missing_data", True, "Nutrition is missing for Tue 2 Dec 2025 to Thu 4 Dec 2025.",
    "Share a MacroFactor export that starts on Tue 2 Dec 2025 or earlier.\n"
    "After Sat 31 Jan 2026, Tue 2 Dec 2025 can no longer be exported.", None, since="2026-01-09", emailed="2026-01-09")
COLUMNS = Problem("unknown_columns:x", "unknown_columns", False, "Two columns.", "Ask.", None, since="2026-01-12")


def emailed(problem: Problem, days_ago: int | None) -> Problem:
    return replace(problem, emailed=None if days_ago is None else f"2026-01-{TODAY.day - days_ago:02}")


def test_the_sample_email():
    email = email_for([MISSING, UNREADABLE], TODAY)
    assert email.subject == "Omni Pilot: 1 new problem, 1 still open"
    assert email.text == """NEW

A Watch Workout uploaded on Mon 5 Jan 2026 can't be read.
  What to do: Export that workout again from My Workouts.

STILL OPEN

Nutrition is missing for Tue 2 Dec 2025 to Thu 4 Dec 2025.
  What to do: Share a MacroFactor export that starts on Tue 2 Dec 2025 or earlier.
  After Sat 31 Jan 2026, Tue 2 Dec 2025 can no longer be exported.
"""
    assert email.named == {"unreadable:a", "missing_data"}


@pytest.mark.parametrize(("problems", "subject"), [
    ([UNREADABLE], "Omni Pilot: 1 new problem"),
    ([UNREADABLE, COLUMNS], "Omni Pilot: 2 new problems"),
    ([emailed(MISSING, 7)], "Omni Pilot: 1 problem still open"),
    ([emailed(MISSING, 7), emailed(replace(MISSING, id="no_workouts"), 1)], "Omni Pilot: 2 problems still open"),
    ([UNREADABLE, COLUMNS, MISSING, replace(MISSING, id="no_workouts")], "Omni Pilot: 2 new problems, 2 still open"),
])
def test_the_subject(problems, subject):
    assert email_for(problems, TODAY).subject == subject


@pytest.mark.parametrize(("problem", "is_sent"), [
    (emailed(MISSING, None), True), (emailed(MISSING, 0), False), (emailed(MISSING, 6), False),
    (emailed(MISSING, 7), True), (emailed(MISSING, 8), True),
    (emailed(UNREADABLE, None), True), (emailed(UNREADABLE, 0), False), (emailed(UNREADABLE, 11), False),
])
def test_when_an_email_is_due(problem, is_sent):
    assert (email_for([problem], TODAY) is not None) is is_sent


def test_nothing_open_is_no_email():
    assert email_for([], TODAY) is None


def test_a_problem_that_is_emailed_once_is_not_listed_again():
    email = email_for([emailed(UNREADABLE, 3), COLUMNS], TODAY)
    assert "can't be read" not in email.text
    assert email.named == {COLUMNS.id}
    assert email.subject == "Omni Pilot: 1 new problem"


def test_an_email_lists_every_open_weekly_problem():
    """Also one that isn't due, whose week starts again."""
    not_due = emailed(replace(MISSING, id="no_workouts", kind="no_workouts", text="No workout."), 1)
    email = email_for([emailed(MISSING, 7), not_due], TODAY)
    assert email.named == {"missing_data", "no_workouts"}
    assert "No workout." in email.text and "NEW" not in email.text


def test_many_problems_of_a_kind_are_counted():
    failed = [Problem(f"not_indexed:{n}", "not_indexed", True, f"File {n} failed.", "Ask.", None) for n in range(283)]
    email = email_for([*failed, UNREADABLE], TODAY)
    assert email.subject == "Omni Pilot: 284 new problems"
    assert email.subject.isascii() and len(email.subject) < 100
    assert email.text.count("failed.") == 5
    assert "File 4 failed.\n  What to do: Ask.\n\n… and 278 more like these.\n\nA Watch Workout" in email.text
    assert email.named == {problem.id for problem in failed} | {UNREADABLE.id}


def test_six_problems_of_a_kind():
    failed = [Problem(f"not_indexed:{n}", "not_indexed", True, f"File {n} failed.", "Ask.", None) for n in range(6)]
    assert email_for(failed, TODAY).text.endswith("\n\n… and 1 more like these.\n")
    assert "more like these" not in email_for(failed[:5], TODAY).text
