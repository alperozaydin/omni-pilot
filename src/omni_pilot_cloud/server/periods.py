"""Days as the tools' parameters give them."""
from __future__ import annotations

from datetime import date

from omni_pilot_cloud.server.answer import ReadableError


def parse_day(name: str, text: str) -> date:
    """`name` is the parameter that holds `text`, for the error."""
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise ReadableError(f"{name} has to be a day in the form 2026-01-05.") from None
