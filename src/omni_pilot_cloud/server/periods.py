"""Days and periods as the tools' parameters give them."""
from __future__ import annotations

import re
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from omni_pilot_cloud.server.answer import ReadableError
from omni_pilot_cloud.server.formats import day, month

_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_BERLIN = ZoneInfo("Europe/Berlin")
_MAX_RANGES = 50  # that one line names

GroupBy = Literal["day", "week", "month"]
GROUP_COLUMNS: dict[GroupBy, str] = {"day": "Date", "week": "Week of", "month": "Month"}


@dataclass(frozen=True)
class Span:
    """A row of a table over time: a day, a week or a month, both ends included."""

    first: date
    last: date
    so_far: bool = False  # a week or month that has today in it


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
        raise _in_the_future(first)
    if first > last:
        raise _wrong_way_round(first, last)
    return first, last


def _in_the_future(first: date) -> ReadableError:
    return ReadableError(f"start_date {first.isoformat()} is in the future. Use an earlier day.")


def _wrong_way_round(first: date, last: date) -> ReadableError:
    return ReadableError(f"start_date {first.isoformat()} is after end_date {last.isoformat()}. "
                         "Change one of them, or leave end_date out for up to today.")


def whole_period(start: str | None, end: str | None, today: date, group_by: GroupBy, count: int, *,
                 latest: date | None = None) -> tuple[date, date]:
    """The period in whole days, weeks or months, up to `today` at the latest, or up to `latest` when that is later.

    Only a start: up to that last day. Only an end: `count` days, weeks or months, the last one with that day in it.
    Neither: `count` of them up to today, and what comes after today.
    """
    limit = today if latest is None else max(today, latest)
    last = limit if end is None else parse_day("end_date", end)
    first = None if start is None else parse_day("start_date", start)
    if first is not None and first > limit:
        raise _in_the_future(first)
    if first is not None and first > last:
        raise _wrong_way_round(first, last)
    last = min(last, limit)
    if first is None:
        first = _start_of(today if end is None else last, group_by)
        for _ in range(count - 1):
            if first == date.min:
                break
            first = _start_of(first - timedelta(days=1), group_by)
    return _start_of(first, group_by), min(_end_of(last, group_by), limit)


def spans(start: str | None, end: str | None, today: date, group_by: GroupBy, count: int, first_data: date, *,
          latest: date | None = None) -> list[Span]:
    """The rows of `whole_period`, oldest first. It begins with the row that has `first_data` in it when it would begin
    earlier. A period that ends before the first data is one single span."""
    first, last = whole_period(start, end, today, group_by, count, latest=latest)
    if last < first_data:
        return [Span(first, last)]
    found = []
    begin = max(first, _start_of(first_data, group_by))
    while begin <= last:
        finish = _end_of(begin, group_by)
        found.append(Span(begin, min(finish, last), so_far=group_by != "day" and begin <= today <= finish))
        begin = finish + timedelta(days=1)
    return found


def _start_of(one: date, group_by: GroupBy) -> date:
    if group_by == "week":
        return one - timedelta(days=one.weekday())
    return one.replace(day=1) if group_by == "month" else one


def _end_of(one: date, group_by: GroupBy) -> date:
    if group_by == "week":
        return one + timedelta(days=6 - one.weekday())
    return one.replace(day=monthrange(one.year, one.month)[1]) if group_by == "month" else one


def span_name(span: Span, group_by: GroupBy) -> str:
    """The first cell of the span's row."""
    first = span.first.isoformat()
    return (month(first) if group_by == "month" else day(first)) + (" (so far)" if span.so_far else "")


def call_again(left_out: list[Span], group_by: GroupBy, still_averaged: bool = False) -> str:
    """The line about the earlier rows that a table leaves out, with the way to get them."""
    one = len(left_out) == 1
    text = f"{len(left_out)} earlier {group_by}{' is' if one else 's are'} left out"
    if still_averaged:
        text += f", but the averages count {'it' if one else 'them'}"
    grouped = "" if group_by == "day" else f", group_by={group_by}"
    return (f"{text}. For {'it' if one else 'them'}, call again with start_date={left_out[0].first.isoformat()}, "
            f"end_date={left_out[-1].last.isoformat()}{grouped}")


def days_of(first: date, last: date) -> list[date]:
    return [first + timedelta(days=n) for n in range((last - first).days + 1)]


def day_ranges(days: list[date]) -> str:
    """Days in order, neighbours as one range: `Thu 1 Jan 2026, Sat 3 Jan 2026 to Mon 5 Jan 2026`."""
    ranges: list[list[date]] = []
    for one in days:
        if ranges and one - ranges[-1][1] == timedelta(days=1):
            ranges[-1][1] = one
        else:
            ranges.append([one, one])
    names = [day(first.isoformat()) + ("" if first == last else f" to {day(last.isoformat())}")
             for first, last in ranges]
    more = f" and {len(names) - _MAX_RANGES} more" if len(names) > _MAX_RANGES else ""
    return ", ".join(names[:_MAX_RANGES]) + more
