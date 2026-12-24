"""Days and periods as the tools' parameters give them."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from omni_pilot_cloud.server.answer import ReadableError

_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_BERLIN = ZoneInfo("Europe/Berlin")


def parse_day(name: str, text: str) -> date:
    """`name` is the parameter that holds `text`, for the error. Only `2026-01-05` counts: fromisoformat takes more."""
    try:
        if not _DAY.fullmatch(text):
            raise ValueError(text)
        return date.fromisoformat(text)
    except ValueError:
        raise ReadableError(f"{name} has to be a day in the form 2026-01-05.") from None


def today_in_berlin(now: datetime) -> date:
    return now.astimezone(_BERLIN).date()


def period(start: str | None, end: str | None, today: date, days: int = 28) -> tuple[date, date]:
    """Both ends included. Only a start: up to `today`. Only an end, or nothing: the `days` days up to it."""
    last = today if end is None else parse_day("end_date", end)
    if start is None:
        try:
            first = last - timedelta(days=days - 1)
        except OverflowError:
            first = date.min
    else:
        first = parse_day("start_date", start)
    if first > last and end is None:
        raise ReadableError(f"start_date {first.isoformat()} is in the future. Use an earlier day.")
    if first > last:
        raise ReadableError(f"start_date {first.isoformat()} is after end_date {last.isoformat()}. "
                            "Change one of them, or leave end_date out for up to today.")
    return first, last
