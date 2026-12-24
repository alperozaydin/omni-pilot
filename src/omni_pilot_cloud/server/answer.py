"""Puts an answer together: tables, the size limit and the last line with the age of the data."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from omni_pilot_cloud.server.data_age import DataAge, data_age_line

MAX_CHARACTERS = 40_000
MAX_ROWS = 50  # of a list; a tool cuts it itself and says how to get the rest
GAP = "–"
SEPARATOR = "\n\n"


class ReadableError(Exception):
    """An error the user should read, so its text says what to change.

    Not an IngestError: those texts may be logged, these never. `reason` is a fixed word that may be.
    """

    def __init__(self, text: str, *, age: DataAge | None = None, reason: str | None = None):
        super().__init__(text if age is None else f"{text}\n{data_age_line(age)}")
        self.reason = reason


@dataclass(frozen=True)
class Table:
    columns: tuple[str, ...]
    rows: list[tuple[str | None, ...]]  # None is a gap
    title: str = ""  # directly above the column names, may have several lines
    optional: frozenset[str] = frozenset()  # left out when no row has a value


@dataclass(frozen=True)
class Section:
    """One workout or one day, or a whole list."""

    name: str  # what the note about left-out sections calls it, such as the workout's ID
    parts: list[str | Table]


@dataclass(frozen=True)
class Notes:
    """What a tool says about the parts of its answer that didn't fit."""

    sections: Callable[[list[str]], str]  # gets the names of the sections that are left out
    rows: Callable[[int], str]  # gets how many rows are cut off the end of a table


class _Rendered:
    """A table as lines; `lines(count)` is its first `count` rows, laid out for all of them."""

    def __init__(self, table: Table):
        keep = [i for i, name in enumerate(table.columns)
                if name not in table.optional or any(row[i] is not None for row in table.rows)]
        self._heading = table.title.split("\n") if table.title else []
        cells = [[table.columns[i] for i in keep]] + [[GAP if row[i] is None else row[i] for i in keep]
                                                       for row in table.rows]
        widths = [max(len(row[n]) for row in cells) for n in range(len(keep))]
        self._lines = [" | ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip() for row in cells]
        self.row_count = len(table.rows)

    def lines(self, rows: int | None = None) -> list[str]:
        return self._heading + self._lines[: 1 + (self.row_count if rows is None else rows)]

    def row_length(self, index: int) -> int:
        """Characters of a row with its line break."""
        return len(self._lines[1 + index]) + 1


def _cut_workout(count: int) -> str:
    what = "1 more row." if count == 1 else f"{count} more rows."
    return f"… {what} get_workout_series shows any part of this workout."


def _more_workouts(ids: list[str]) -> str:
    listed = ", ".join(ids)
    if len(ids) == 1:
        return f"1 more workout doesn't fit in this answer. Ask for it by ID: {listed}."
    return f"{len(ids)} more workouts don't fit in this answer. Ask for each by ID: {listed}."


WORKOUT_NOTES = Notes(_more_workouts, _cut_workout)


def _section_text(section: Section, rendered: dict[int, _Rendered], cut: dict[int, int], notes: Notes) -> str:
    texts = []
    for number, part in enumerate(section.parts):
        if isinstance(part, str):
            texts.append(part)
            continue
        table = rendered[id(part)]
        lines = table.lines(table.row_count - cut.get(number, 0))
        if cut.get(number):
            lines.append(notes.rows(cut[number]))
        texts.append("\n".join(lines))
    return SEPARATOR.join(texts)


def _cut_tables(section: Section, rendered: dict[int, _Rendered], room: int, notes: Notes) -> dict[int, int]:
    """How many rows to take off the end of each table: the longest first, until the section is `room` long."""
    cut: dict[int, int] = {}
    over = len(_section_text(section, rendered, cut, notes)) - room
    tables = sorted((n for n, part in enumerate(section.parts) if isinstance(part, Table)),
                    key=lambda n: -sum(rendered[id(section.parts[n])].row_length(i)
                                       for i in range(rendered[id(section.parts[n])].row_count)))
    for number in tables:
        if over <= 0:
            break
        table = rendered[id(section.parts[number])]
        removed = 0
        # a cut table gains a note, so count the net change per row instead of writing the table again
        note_before = 0
        while over > 0 and removed < table.row_count:
            removed += 1
            note_after = len(notes.rows(removed)) + 1
            over -= table.row_length(table.row_count - removed)
            over += note_after - note_before
            note_before = note_after
        cut[number] = removed
    return cut


def write(sections: list[Section], age: DataAge, notes: Notes = WORKOUT_NOTES) -> str:
    rendered = {id(part): _Rendered(part) for section in sections for part in section.parts if isinstance(part, Table)}
    last = data_age_line(age)
    texts = [_section_text(section, rendered, {}, notes) for section in sections]

    def size(shown: int) -> int:
        """Characters of the answer when the first `shown` sections stay."""
        pieces = [len(text) for text in texts[:shown]] + [len(last)]
        if shown < len(sections):
            pieces.append(len(notes.sections([section.name for section in sections[shown:]])))
        return sum(pieces) + len(SEPARATOR) * (len(pieces) - 1)

    shown = len(sections)
    while shown > 1 and size(shown) > MAX_CHARACTERS:
        shown -= 1
    if shown == 0:
        return last

    if size(shown) > MAX_CHARACTERS:
        others = size(shown) - len(texts[0])
        cut = _cut_tables(sections[0], rendered, MAX_CHARACTERS - others, notes)
        texts[0] = _section_text(sections[0], rendered, cut, notes)

    pieces = texts[:shown]
    if shown < len(sections):
        pieces.append(notes.sections([section.name for section in sections[shown:]]))
    return SEPARATOR.join(pieces + [last])
