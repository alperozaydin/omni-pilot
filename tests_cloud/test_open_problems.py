"""index/status.json, and which questions a problem is about."""
import json
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from omni_pilot_cloud.open_problems import Affected, Mornings, Problem, Status, read_status, write_status

PROBLEM = Problem(
    "no_workouts", "no_workouts", True, "No Watch Workout has arrived since Mon 5 Jan 2026 (7 days).", "Two\nlines.",
    "no Watch Workout has arrived since Mon 5 Jan 2026, so newer ones may be missing",
    (Affected("workouts", "2026-01-06"), Affected("strength", None, "2026-01-08")), "2026-01-10", "2026-01-11")
ONCE = Problem("unknown_sheets:12345678", "unknown_sheets", False, "Text “ä”.", "Advice.", None, (), "2026-01-12")
STATUS = Status(datetime(2026, 1, 12, 7, 0, 1, tzinfo=UTC), (PROBLEM, ONCE),
                {"1a2b3c4d": Mornings(2, "2026-01-12"), "5e6f7a8b": Mornings(1, "2026-01-10")},
                Mornings(3, "2026-01-12"))


def test_a_status_is_read_as_it_was_written():
    assert read_status(write_status(STATUS)) == STATUS
    micronutrients = replace(STATUS, problems=(replace(PROBLEM, affects=(Affected("micronutrients"),)),))
    assert read_status(write_status(micronutrients)) == micronutrients
    assert read_status(write_status(replace(STATUS, problems=()))) == replace(STATUS, problems=())
    without_counts = Status(STATUS.checked_at, STATUS.problems)
    assert read_status(write_status(without_counts)) == without_counts


def changed(change) -> bytes:
    content = json.loads(write_status(STATUS))
    change(content)
    return json.dumps(content).encode()


def test_a_status_without_counts_has_none():
    """As the check wrote it before it counted mornings."""
    status = read_status(changed(lambda status: (status.pop("failing"), status.pop("crashed"))))
    assert (status.problems, status.failing, status.crashed) == (STATUS.problems, {}, None)


@pytest.mark.parametrize("body", [
    b"", b"broken", b"[]", b"null", b"\xff", b"{}",
    changed(lambda status: status.pop("checked_at")),
    changed(lambda status: status.update(checked_at="soon")),
    changed(lambda status: status.update(checked_at="2026-01-12T07:00:00")),
    changed(lambda status: status.update(problems={})),
    changed(lambda status: status["problems"].append("x")),
    changed(lambda status: status["problems"][0].pop("text")),
    changed(lambda status: status["problems"][0].update(note=5)),
    changed(lambda status: status["problems"][0].update(weekly="yes")),
    changed(lambda status: status["problems"][0].update(emailed="soon")),
    changed(lambda status: status["problems"][0].update(affects=None)),
    changed(lambda status: status["problems"][0]["affects"][0].update(first=20260106)),
    changed(lambda status: status["problems"][0]["affects"][0].update(data="weather")),
    changed(lambda status: status.update(failing=[])),
    changed(lambda status: status["failing"].update({"1a2b3c4d": 2})),
    changed(lambda status: status["failing"]["1a2b3c4d"].update(count="2")),
    changed(lambda status: status["failing"]["1a2b3c4d"].update(count=0)),
    changed(lambda status: status["failing"]["1a2b3c4d"].update(last="soon")),
    changed(lambda status: status["failing"]["1a2b3c4d"].update(last=None)),
    changed(lambda status: status["failing"]["1a2b3c4d"].pop("last")),
    changed(lambda status: status.update(crashed="3")),
])
def test_anything_else_is_no_status(body):
    assert read_status(body) is None


@pytest.mark.parametrize(("affected", "first", "last", "expected"), [
    (("2026-01-05", "2026-01-07"), "2026-01-07", "2026-01-09", True),
    (("2026-01-05", "2026-01-07"), "2026-01-03", "2026-01-05", True),
    (("2026-01-05", "2026-01-07"), "2026-01-06", "2026-01-06", True),
    (("2026-01-05", "2026-01-07"), "2026-01-01", "2026-01-31", True),
    (("2026-01-05", "2026-01-07"), "2026-01-01", "2026-01-04", False),
    (("2026-01-05", "2026-01-07"), "2026-01-08", "2026-01-09", False),
    (("2026-01-05", "2026-01-07"), None, None, True),
    (("2026-01-05", "2026-01-07"), "2026-01-08", None, False),
    (("2026-01-05", "2026-01-07"), None, "2026-01-04", False),
    (("2026-01-05", None), "2030-01-01", None, True),
    (("2026-01-05", None), None, "2026-01-04", False),
    ((None, "2026-01-07"), "2020-01-01", "2020-01-01", True),
    ((None, None), "2020-01-01", "2020-01-01", True),
    ((None, None), None, None, True),
])
def test_touches(affected, first, last, expected):
    problem = replace(PROBLEM, affects=(Affected("workouts", *affected),))
    assert problem.touches(("workouts",), first, last) is expected
    assert problem.touches(["nutrition", "workouts"], first, last) is expected
    assert problem.touches(("nutrition", "strength", "recordings"), first, last) is False
    assert problem.touches((), first, last) is False
    assert replace(PROBLEM, affects=()).touches(("workouts",), first, last) is False
