"""Spans of days, weeks and months, and days written as ranges."""
from datetime import date, timedelta

import pytest

from omni_pilot_cloud.server.answer import ReadableError
from omni_pilot_cloud.server.periods import Span, day_ranges, spans

MONDAY, SUNDAY = date(2026, 1, 5), date(2026, 1, 4)
LONG_AGO = date(2020, 1, 1)


def shown(found: list[Span]) -> list[tuple[str, str, bool]]:
    return [(span.first.isoformat(), span.last.isoformat(), span.so_far) for span in found]


def test_days():
    assert shown(spans(None, None, MONDAY, "day", 7, LONG_AGO)) == [
        (f"{day}", f"{day}", False) for day in (MONDAY - timedelta(days=n) for n in range(6, -1, -1))]
    assert [span.first.isoformat() for span in spans(None, "2026-01-02", MONDAY, "day", 2, LONG_AGO)] == [
        "2026-01-01", "2026-01-02"]
    assert len(spans("2026-01-02", None, MONDAY, "day", 7, LONG_AGO)) == 4


def test_weeks():
    assert shown(spans(None, None, MONDAY, "week", 4, LONG_AGO)) == [
        ("2025-12-15", "2025-12-21", False), ("2025-12-22", "2025-12-28", False), ("2025-12-29", "2026-01-04", False),
        ("2026-01-05", "2026-01-05", True)]
    assert shown(spans(None, None, SUNDAY, "week", 1, LONG_AGO)) == [("2025-12-29", "2026-01-04", True)]
    assert shown(spans("2025-12-10", "2025-12-20", MONDAY, "week", 4, LONG_AGO)) == [
        ("2025-12-08", "2025-12-14", False), ("2025-12-15", "2025-12-21", False)]
    assert shown(spans(None, "2025-12-20", MONDAY, "week", 2, LONG_AGO)) == [
        ("2025-12-08", "2025-12-14", False), ("2025-12-15", "2025-12-21", False)]


def test_months():
    found = shown(spans(None, None, MONDAY, "month", 6, LONG_AGO))
    assert [first for first, _, _ in found] == [
        "2025-08-01", "2025-09-01", "2025-10-01", "2025-11-01", "2025-12-01", "2026-01-01"]
    assert found[-2:] == [("2025-12-01", "2025-12-31", False), ("2026-01-01", "2026-01-05", True)]
    assert shown(spans("2024-02-10", "2024-02-11", MONDAY, "month", 6, LONG_AGO)) == [
        ("2024-02-01", "2024-02-29", False)]


@pytest.mark.parametrize("group_by", ["day", "week", "month"])
def test_a_period_ends_today_at_the_latest(group_by):
    assert spans("2026-01-01", "2027-01-01", MONDAY, group_by, 7, LONG_AGO)[-1].last == MONDAY
    for end in (None, "2027-02-01"):
        with pytest.raises(ReadableError, match="^start_date 2027-01-01 is in the future. Use an earlier day.$"):
            spans("2027-01-01", end, MONDAY, group_by, 7, LONG_AGO)
    with pytest.raises(ReadableError, match="start_date 2026-01-03 is after end_date 2026-01-02"):
        spans("2026-01-03", "2026-01-02", MONDAY, group_by, 7, LONG_AGO)


def test_days_after_today_that_have_data():
    """They are added at the end: `count` still goes back from today, and `so far` marks the span with today in it."""
    tuesday = date(2026, 1, 6)
    assert [span.first.day for span in spans(None, None, SUNDAY, "day", 2, LONG_AGO, latest=tuesday)] == [3, 4, 5, 6]
    assert shown(spans(None, None, SUNDAY, "week", 2, LONG_AGO, latest=tuesday)) == [
        ("2025-12-22", "2025-12-28", False), ("2025-12-29", "2026-01-04", True), ("2026-01-05", "2026-01-06", False)]
    assert shown(spans(None, None, MONDAY, "week", 1, LONG_AGO, latest=tuesday)) == [("2026-01-05", "2026-01-06", True)]
    assert shown(spans("2026-01-06", None, SUNDAY, "day", 7, LONG_AGO, latest=tuesday)) == [
        ("2026-01-06", "2026-01-06", False)]
    assert shown(spans(None, None, MONDAY, "week", 1, LONG_AGO, latest=SUNDAY)) == [("2026-01-05", "2026-01-05", True)]


def test_a_period_starts_with_the_span_of_the_first_data():
    first_data = date(2025, 12, 31)
    assert shown(spans("0001-01-01", None, MONDAY, "day", 7, first_data))[0] == ("2025-12-31", "2025-12-31", False)
    assert [first for first, _, _ in shown(spans("2000-01-01", None, MONDAY, "week", 4, first_data))] == [
        "2025-12-29", "2026-01-05"]
    assert [first for first, _, _ in shown(spans(None, None, MONDAY, "month", 6, first_data))] == [
        "2025-12-01", "2026-01-01"]


@pytest.mark.parametrize(("group_by", "last"), [("day", "0001-01-05"), ("week", "0001-01-07"), ("month", "0001-01-31")])
def test_a_period_before_the_first_data_is_one_span(group_by, last):
    assert shown(spans(None, "0001-01-05", MONDAY, group_by, 7, LONG_AGO)) == [("0001-01-01", last, False)]


def test_day_ranges():
    def days(*texts: str) -> list[date]:
        return [date.fromisoformat(text) for text in texts]

    assert day_ranges(days("2026-01-01")) == "Thu 1 Jan 2026"
    assert day_ranges(days("2026-01-01", "2026-01-03", "2026-01-04", "2026-01-05")) == (
        "Thu 1 Jan 2026, Sat 3 Jan 2026 to Mon 5 Jan 2026")
    every_other = [date(2025, 1, 1) + timedelta(days=2 * n) for n in range(62)]
    assert day_ranges(every_other[:50]).count(",") == 49 and "more" not in day_ranges(every_other[:50])
    assert day_ranges(every_other).endswith("Wed 9 Apr 2025 and 12 more")
