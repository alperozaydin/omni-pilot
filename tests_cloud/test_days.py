"""Days as the answers and the emails write them, and today in Berlin."""
from datetime import date, datetime, timedelta

import pytest

from omni_pilot_cloud.days import day, day_ranges, month, today_in_berlin


def test_a_day_and_a_month():
    assert day("2026-01-05") == "Mon 5 Jan 2026"
    assert month("2026-01-05") == "Jan 2026"
    assert day(None) is None


def test_day_names_are_english_whatever_the_locale():
    assert day("2026-03-01") == "Sun 1 Mar 2026"
    assert day("2025-12-09") == "Tue 9 Dec 2025"


@pytest.mark.parametrize(("now", "expected"), [
    ("2026-01-05T22:59:00+00:00", "2026-01-05"), ("2026-01-05T23:00:00+00:00", "2026-01-06"),
    ("2026-07-05T22:00:00+00:00", "2026-07-06"),
])
def test_today_is_the_day_in_berlin(now, expected):
    assert today_in_berlin(datetime.fromisoformat(now)).isoformat() == expected


def test_day_ranges():
    def days(*texts: str) -> list[date]:
        return [date.fromisoformat(text) for text in texts]

    assert day_ranges(days("2026-01-01")) == "Thu 1 Jan 2026"
    assert day_ranges(days("2026-01-01", "2026-01-03", "2026-01-04", "2026-01-05")) == (
        "Thu 1 Jan 2026, Sat 3 Jan 2026 to Mon 5 Jan 2026")
    every_other = [date(2025, 1, 1) + timedelta(days=2 * n) for n in range(62)]
    assert day_ranges(every_other[:50]).count(",") == 49 and "more" not in day_ranges(every_other[:50])
    assert day_ranges(every_other).endswith("Wed 9 Apr 2025 and 12 more")
    assert day_ranges(every_other, most=62).count(",") == 61 and "more" not in day_ranges(every_other, most=62)
