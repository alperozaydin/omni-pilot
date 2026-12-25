"""Numbers, times, dates and type names as the answers write them."""
from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from math import floor

NOT_RECORDED = "not recorded"
UNKNOWN_TYPE = "Unknown type"
MAX_TYPE_NAME = 60

# Spelled out, because strftime follows the machine's locale.
_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _round(value: float) -> int:
    """Half up; Python's round() goes to the even number."""
    return floor(value + 0.5)


def whole(value: float | None) -> str | None:
    return None if value is None else str(_round(value))


def clock(seconds: float | None) -> str | None:
    """min:s, or h:min:s from an hour on. The seconds are rounded first, or 5:59.7 would read 5:60."""
    if seconds is None:
        return None
    total = _round(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def km(meters: float | None) -> str | None:
    return None if meters is None else f"{meters / 1000:.2f} km"


def decimal(value: float | None) -> str | None:
    """With one decimal: `42.0`."""
    return None if value is None else f"{_round(value * 10) / 10:.1f}"


def kg(value: float | None) -> str | None:
    return None if value is None else f"{decimal(value)} kg"


def load(value: float) -> str:
    """A load in kg, reps or RIR: up to two decimals, without zeros at the end."""
    rounded = Decimal(str(value)).quantize(Decimal("0.01"), ROUND_HALF_UP)  # as it reads: 1.255 is 1.26
    return f"{rounded:f}".rstrip("0").rstrip(".")


def signed(value: float, show: Callable[[float], str | None]) -> str:
    """`+2.5` or `−2`, with a real minus sign."""
    return f"{'−' if value < 0 else '+'}{show(abs(value))}"


def with_target(value: float | None, target: float | None) -> str | None:
    """`2050 (2200)`, or `2050` without a target."""
    if value is None or target is None:
        return whole(value)
    return f"{whole(value)} ({whole(target)})"


def pace(seconds: float | None, meters: float | None, swim: bool = False) -> str | None:
    """Time per km, or per 100 m for swims."""
    if seconds is None or not meters:
        return None
    unit, per = ("/100 m", 100) if swim else ("/km", 1000)
    return f"{clock(seconds * per / meters)} {unit}"


def day(iso_date: str | None) -> str | None:
    if iso_date is None:
        return None
    parsed = date.fromisoformat(iso_date)
    return f"{_WEEKDAYS[parsed.weekday()]} {parsed.day} {_MONTHS[parsed.month - 1]} {parsed.year}"


def month(iso_date: str) -> str:
    """`Jan 2026`"""
    parsed = date.fromisoformat(iso_date)
    return f"{_MONTHS[parsed.month - 1]} {parsed.year}"


def time_of_day(iso_time: str) -> str:
    """The local time as the file has it: `07:00`."""
    return datetime.fromisoformat(iso_time).strftime("%H:%M")


def letters(text: str) -> str:
    """A name without case, spaces and punctuation, to find what someone typed."""
    return "".join(letter for letter in text.casefold() if letter.isalnum())


def one_line(text: str, longest: int = 100) -> str:
    """A text from a file for one cell of a table: without line breaks and `|`, and not too long."""
    joined = " ".join(text.replace("|", " ").split())
    return joined if len(joined) <= longest else joined[: longest - 1] + "…"


def effort(score: float | None, is_estimate: bool = False) -> str | None:
    """`7` or `5.5`, and `6 (est.)` for Apple's estimate."""
    if score is None:
        return None
    return f"{_round(score * 10) / 10:g}{' (est.)' if is_estimate else ''}"


def type_name(raw: str | None) -> str:
    """`traditionalStrengthTraining` as `Traditional strength training`."""
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", (raw or "").strip()).lower()
    if not words:
        return UNKNOWN_TYPE
    return (words[0].upper() + words[1:])[:MAX_TYPE_NAME]
