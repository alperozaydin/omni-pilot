"""The email of the Ingest Check: which problems are due, its subject and its text. No AWS."""
from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import NamedTuple

from omni_pilot_cloud.open_problems import Problem

_REPEATED_AFTER_DAYS = 7
_MOST_OF_A_KIND = 5  # in one part of the email; the rest is counted


class Email(NamedTuple):
    subject: str
    text: str
    named: frozenset[str]  # the IDs it lists, whose week starts again


def email_for(problems: Sequence[Problem], today: date) -> Email | None:
    """None when no problem is new and no weekly one is due.

    It lists the new problems and every weekly one that is still open, also those that aren't due yet.
    """
    new = [one for one in problems if one.emailed is None]
    still_open = [one for one in problems if one.emailed is not None and one.weekly]
    is_due = any((today - date.fromisoformat(one.emailed)).days >= _REPEATED_AFTER_DAYS for one in still_open)
    if not new and not is_due:
        return None
    parts = [text for heading, listed in (("NEW", new), ("STILL OPEN", still_open)) if listed
             for text in (heading, *_paragraphs(listed))]
    return Email(_subject(len(new), len(still_open)), "\n\n".join(parts) + "\n",
                 frozenset(one.id for one in new + still_open))


def paragraph(text: str, advice: str) -> str:
    """A problem as the email and `make ingest-check` show it."""
    first, *more = advice.splitlines()
    return "\n".join([text, f"  What to do: {first}", *(f"  {line}" for line in more)])


def _paragraphs(problems: Sequence[Problem]) -> list[str]:
    by_kind: dict[str, list[Problem]] = {}
    for one in problems:
        by_kind.setdefault(one.kind, []).append(one)
    found = []
    for alike in by_kind.values():
        found += [paragraph(one.text, one.advice) for one in alike[:_MOST_OF_A_KIND]]
        if len(alike) > _MOST_OF_A_KIND:
            found.append(f"… and {len(alike) - _MOST_OF_A_KIND} more like these.")
    return found


def _subject(new: int, still_open: int) -> str:
    """Short and only ASCII, or SNS refuses it."""
    if not new:
        return f"Omni Pilot: {still_open} problem{'' if still_open == 1 else 's'} still open"
    more = f", {still_open} still open" if still_open else ""
    return f"Omni Pilot: {new} new problem{'' if new == 1 else 's'}{more}"
