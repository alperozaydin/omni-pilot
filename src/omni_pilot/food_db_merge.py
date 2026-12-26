"""Merges two versions of the food database (`food_db.json`) that come from the same one.

No I/O and only the standard library, because the cloud needs it too: it reads the
database with `read_entries` already, and will merge later. What is compared is a
whole food (its lookup text and its match, which depend on each other) or a whole
recipe ingredient, never a single entry of a table.
"""

import json
from typing import Literal, NamedTuple

TRANSLATIONS = "translations"
MATCHES = "_default"  # TinyDB's name for the main table
INGREDIENTS = "usda_foods"

# Per table, the field that names what an entry is about, and its type.
_KEYS = {TRANSLATIONS: ("german", str), MATCHES: ("original_name", str), INGREDIENTS: ("fdc_id", int)}

# What only a person or the daily review writes into a match. See the custom-foods skill.
PERSON_MARKS = ("reviewed_fdc_id", "deferred_fdc_id", "deferred_query", "deferred_reason")


class MergeConflict(Exception):
    """Both sides edited the same foods. The message leaves the names out, because it may get logged."""

    def __init__(self, foods: list[str]):
        super().__init__("both versions have a person's edit of the same food")
        self.foods = foods


class UnmergeableDatabase(Exception):
    """A version is no food database this code knows. The message never holds content of the file."""


class Merged(NamedTuple):
    body: bytes  # the merged database as TinyDB writes it
    lost: list[str | int]  # the foods and FDC IDs whose version from `mine` was dropped


class _Database(NamedTuple):
    tables: dict[str, dict[str, dict]]  # as in the file: table → row ID → entry
    entries: dict[str, dict[str | int, dict]]  # every known table → food name or FDC ID → entry

    def food(self, name: str) -> tuple[dict | None, dict | None]:
        return self.entries[TRANSLATIONS].get(name), self.entries[MATCHES].get(name)

    def edits(self, name: str) -> list:
        """What a person decides about a food: its lookup text and the marks on its match."""
        text, match = self.food(name)
        return [(text or {}).get("english"), *((match or {}).get(mark) for mark in PERSON_MARKS)]


def _read(body: bytes) -> _Database:
    try:
        tables = json.loads(body)
    except ValueError:
        tables = None  # raised below: an error raised here would carry the JSON error, which can show content
    if not isinstance(tables, dict):
        raise UnmergeableDatabase("the food database is no JSON object")
    if not tables.keys() <= _KEYS.keys():
        raise UnmergeableDatabase("the food database has an unknown table")

    entries: dict[str, dict[str | int, dict]] = {}
    for table, (field, kind) in _KEYS.items():
        rows = tables.get(table, {})
        if not isinstance(rows, dict):
            raise UnmergeableDatabase(f"{table} is no table")
        entries[table] = {}
        for row_id, entry in rows.items():
            if not row_id.isdecimal():
                raise UnmergeableDatabase(f"{table} has a row ID that is no number")
            key = entry.get(field) if isinstance(entry, dict) else None
            if type(key) is not kind:
                raise UnmergeableDatabase(f"{table} has an entry without a usable {field}")
            if key in entries[table]:
                raise UnmergeableDatabase(f"{table} has two entries with the same {field}")
            entries[table][key] = entry
    return _Database(tables, entries)


def merge_food_db(base: bytes, mine: bytes, theirs: bytes, *, winner: Literal["mine", "theirs"]) -> Merged:
    """Apply the changes from `base` to `mine` on `theirs`, the version in S3.

    When both sides changed the same food or ingredient, `winner` says whose
    version stays. "mine" is for a person's push: it raises MergeConflict when
    `theirs` has a person's edit of such a food. "theirs" is for the cloud,
    which learns from `lost` what it has to do again.
    """
    old, own, s3 = _read(base), _read(mine), _read(theirs)

    def names(*tables: str) -> list:
        return sorted({key for version in (old, own, s3) for table in tables for key in version.entries[table]})

    from_mine: dict[str, set[str | int]] = {table: set() for table in _KEYS}
    lost: list[str | int] = []
    refused: list[str] = []

    for name in names(TRANSLATIONS, MATCHES):
        if own.food(name) in (old.food(name), s3.food(name)):
            continue
        if s3.food(name) != old.food(name):
            if winner == "theirs":
                lost.append(name)
                continue
            if any(
                in_s3 not in (before, here)
                for before, here, in_s3 in zip(old.edits(name), own.edits(name), s3.edits(name))
            ):
                refused.append(name)
        from_mine[TRANSLATIONS].add(name)
        from_mine[MATCHES].add(name)
    if refused:
        raise MergeConflict(refused)

    for fdc_id in names(INGREDIENTS):
        before, here, in_s3 = (version.entries[INGREDIENTS].get(fdc_id) for version in (old, own, s3))
        if here in (before, in_s3):
            continue
        if in_s3 != before and winner == "theirs":
            lost.append(fdc_id)
            continue
        from_mine[INGREDIENTS].add(fdc_id)

    tables = dict(s3.tables)
    for table, keys in from_mine.items():
        rows = _with_mine(table, keys, own, s3)
        if rows or table in tables:
            tables[table] = rows
    body = theirs if tables == s3.tables else json.dumps(tables).encode("utf-8")
    return Merged(body, lost)


def _with_mine(table: str, keys: set[str | int], own: _Database, s3: _Database) -> dict[str, dict]:
    """S3's rows in their place, with own's version (or none, if own deleted it) of `keys`; new ones follow."""
    field, _ = _KEYS[table]
    in_s3 = s3.tables.get(table, {})
    rows: dict[str, dict] = {}
    for row_id, entry in in_s3.items():
        key = entry[field]
        kept = own.entries[table].get(key) if key in keys else entry
        if kept is not None:
            rows[row_id] = kept
    next_id = max(map(int, in_s3), default=0) + 1
    new = [entry for key, entry in own.entries[table].items() if key in keys and key not in s3.entries[table]]
    rows.update((str(row_id), entry) for row_id, entry in enumerate(new, start=next_id))
    return rows


def read_entries(body: bytes) -> dict[str, dict[str | int, dict]]:
    """Every table of a database by food name or FDC ID instead of row ID. A missing table is empty."""
    return _read(body).entries


def lookup_texts(body: bytes) -> dict[str, str]:
    """Every food's lookup text in a database, empty ones left out: what food_mappings.yaml holds."""
    texts = {name: entry.get("english") for name, entry in read_entries(body)[TRANSLATIONS].items()}
    return {name: str(text).strip() for name, text in texts.items() if text and str(text).strip()}
