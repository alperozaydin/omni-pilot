"""Days as the answers and the emails write them, and today in Berlin."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

# Spelled out, because strftime follows the machine's locale.
_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

_BERLIN = ZoneInfo("Europe/Berlin")
_MAX_RANGES = 50  # that one line names, unless it says otherwise


def day(iso_date: str | None) -> str | None:
    if iso_date is None:
        return None
    parsed = date.fromisoformat(iso_date)
    return f"{_WEEKDAYS[parsed.weekday()]} {parsed.day} {_MONTHS[parsed.month - 1]} {parsed.year}"


def month(iso_date: str) -> str:
    """`Jan 2026`"""
    parsed = date.fromisoformat(iso_date)
    return f"{_MONTHS[parsed.month - 1]} {parsed.year}"


def today_in_berlin(now: datetime) -> date:
    return now.astimezone(_BERLIN).date()


def ranges(days: list[date]) -> list[tuple[date, date]]:
    """Days in order, neighbours as one range, both ends included."""
    found: list[tuple[date, date]] = []
    for one in days:
        if found and one - found[-1][1] == timedelta(days=1):
            found[-1] = (found[-1][0], one)
        else:
            found.append((one, one))
    return found


def day_ranges(days: list[date], most: int = _MAX_RANGES) -> str:
    """Days in order, neighbours as one range: `Thu 1 Jan 2026, Sat 3 Jan 2026 to Mon 5 Jan 2026`. `most` ranges are
    named, and the others counted."""
    names = [day(first.isoformat()) + ("" if first == last else f" to {day(last.isoformat())}")
             for first, last in ranges(days)]
    more = f" and {len(names) - most} more" if len(names) > most else ""
    return ", ".join(names[:most]) + more
