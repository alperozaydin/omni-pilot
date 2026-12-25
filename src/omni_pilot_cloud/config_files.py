"""supplements.yaml and reference_ranges.yaml, the files the user edits with `make edit-config`: their check, and their
rows in the Health Index. No S3.

`make edit-config` and the ingest function use the same check. Its errors name the line and the field, but never repeat
a value or an unknown name, because they end up in logs, in the status file and in the email. The index keeps the whole
content of a valid file as JSON, and nothing of a broken one, so that a rebuild gives the same index.
"""
from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Collection
from typing import NamedTuple

import yaml

from omni_pilot.analysis_inputs import NUTRIENT_CATEGORIES, UL_APPLIES_TO
from omni_pilot_cloud import SUPPLEMENTS_KEY
from omni_pilot_cloud.errors import FieldError
from omni_pilot_cloud.health_index import insert

DEFAULT_PERIOD_DAYS = 7

_NUTRIENTS = tuple(key for keys in NUTRIENT_CATEGORIES.values() for key in keys)
_TARGETS = {"rda": "rda", "ai": "ai", "who_per_kg": "safe_mg_per_kg"}  # the field each type needs
_USED = {"rda": {"rda"}, "ai": {"ai"}, "who_per_kg": {"safe_mg_per_kg", "mg_per_kg"}}
_AMOUNTS = ("rda", "ai", "safe_mg_per_kg", "mg_per_kg")  # only used with one type
_TEXTS = ("name", "source", "note")
_FIELDS = (*_TEXTS, "unit", "type", *_AMOUNTS, "ul", "ul_applies_to", "averaging_period_days")

_TAG = "tag:yaml.org,2002:"


class _Entry(NamedTuple):
    line: int  # of its name; an alias (`*other`) would have the line of what it stands for
    node: yaml.Node


def read_config(key: str, body: bytes) -> dict:
    """The checked content of one of the two files. Raises FieldError.

    Supplements are {nutrient: daily amount}. Ranges are {"demographic": {…}, "nutrients": {nutrient: {…}}} without
    empty fields, and every nutrient has its averaging_period_days.

    Read from the nodes and not from a dict, which has no lines and silently keeps only the last of two equal names.
    """
    root = _root(body)
    if root is None:
        raise FieldError("the file is empty" + ("; write {} for no supplements" if key == SUPPLEMENTS_KEY else ""))
    if not isinstance(root.node, yaml.MappingNode):
        raise _wrong(root, 'has to be a list of entries such as "name: value"')
    return _supplements(root) if key == SUPPLEMENTS_KEY else _ranges(root)


def replace_config(connection: sqlite3.Connection, key: str, content: dict, etag: str) -> None:
    """Put this checked content in place of the older one."""
    with connection:  # one transaction
        _set_state(connection, key, "ok", None, json.dumps(content, ensure_ascii=False))
        connection.execute("DELETE FROM indexed_sources WHERE source_key = ?", (key,))
        insert(connection, "indexed_sources", {"source_key": key, "etag": etag})


def refuse_config(connection: sqlite3.Connection, key: str, reason: str) -> bool:
    """Take out the older content of a file that is broken now, and note why. Returns whether anything changed."""
    with connection:  # one transaction
        changed = _set_state(connection, key, "invalid", reason, None)
        forgotten = connection.execute("DELETE FROM indexed_sources WHERE source_key = ?", (key,)).rowcount > 0
    return changed or forgotten


def _set_state(connection: sqlite3.Connection, key: str, state: str, reason: str | None, content: str | None) -> bool:
    """Returns whether the row was another one."""
    return connection.execute(
        "UPDATE config_files SET state = :state, reason = :reason, content_json = :content WHERE source_key = :key "
        "AND (state, reason, content_json) IS NOT (:state, :reason, :content)",
        {"key": key, "state": state, "reason": reason, "content": content}).rowcount > 0


def _root(body: bytes) -> _Entry | None:
    """The whole document, None when it is empty."""
    line = None
    try:
        node = yaml.compose(body, Loader=yaml.SafeLoader)
    except yaml.MarkedYAMLError as error:
        if error.problem_mark is not None:
            line = error.problem_mark.line + 1
    except (yaml.YAMLError, RecursionError, ValueError, OverflowError):
        pass  # RecursionError: thousands of brackets in each other. The last two: an escape that is no character
    else:
        return None if node is None else _Entry(node.start_mark.line + 1, node)
    raise FieldError("not valid YAML" if line is None else f"line {line}: not valid YAML")


def _supplements(root: _Entry) -> dict[str, float]:
    return {key: _amount(entry, key) for key, entry in _entries(root, _NUTRIENTS, "unknown nutrient").items()}


def _ranges(root: _Entry) -> dict:
    parts = _entries(root, ("demographic", "nutrients"), "unknown entry")
    for part in ("demographic", "nutrients"):
        if part not in parts:
            raise FieldError(f"{part} is missing")
        _check_is_mapping(parts[part], part)
    nutrients = _entries(parts["nutrients"], _NUTRIENTS, "unknown nutrient")
    missing = [key for key in _NUTRIENTS if key not in nutrients]
    if missing:
        raise _wrong(parts["nutrients"], f"nutrients has no {', '.join(missing)}")
    return {"demographic": _demographic(parts["demographic"]),
            "nutrients": {key: _nutrient(key, entry) for key, entry in nutrients.items()}}


def _demographic(entry: _Entry) -> dict:
    what = "demographic"
    fields = _fields(entry, what, ("sex", "age_group", "body_weight_kg"))
    if "body_weight_kg" not in fields:
        raise _wrong(entry, f"{what}: body_weight_kg is missing")
    found = {name: _amount(field, f"{what}: {name}") if name == "body_weight_kg" else _text(field, f"{what}: {name}")
             for name, field in fields.items()}
    if found["body_weight_kg"] == 0:
        raise _wrong(fields["body_weight_kg"], f"{what}: body_weight_kg has to be above zero")
    return found


def _nutrient(key: str, entry: _Entry) -> dict:
    _check_is_mapping(entry, key)
    fields = _fields(entry, key, _FIELDS)
    for name in ("name", "unit", "type"):
        if name not in fields:
            raise _wrong(entry, f"{key}: {name} is missing")
    unit = key.rpartition("_")[2]
    _choice(fields["unit"], (unit,), f"{key}: unit has to be {unit}")
    kind = _choice(fields["type"], _TARGETS, f"{key}: type has to be rda, ai or who_per_kg")
    for name in _AMOUNTS:
        if name in fields and name not in _USED[kind]:
            raise _wrong(fields[name], f"{key}: {name} isn't used with type {kind}")
    if _TARGETS[kind] not in fields:
        raise _wrong(entry, f"{key}: {_TARGETS[kind]} is missing")
    found = {name: _field(name, field, key) for name, field in fields.items()}
    return {**found, "averaging_period_days": found.get("averaging_period_days", DEFAULT_PERIOD_DAYS)}


def _field(name: str, entry: _Entry, key: str) -> str | float:
    what = f"{key}: {name}"
    if name in _TEXTS:
        return _text(entry, what)
    if name in ("unit", "type"):
        return entry.node.value  # already checked
    if name == "ul_applies_to":
        applies_to = _choice(entry, UL_APPLIES_TO, f"{what} has to be supplements or retinol")
        if applies_to == "retinol" and key != "vitamin_a_mcg":
            raise _wrong(entry, f"{what} can be retinol only for vitamin_a_mcg")
        return applies_to
    if name == "averaging_period_days":
        days = _number(entry.node)
        if not isinstance(days, int) or days < 1:
            raise _wrong(entry, f"{what} has to be a whole number above zero")
        return days
    return _amount(entry, what)


def _fields(entry: _Entry, what: str, known: Collection[str]) -> dict[str, _Entry]:
    """The fields that have a value."""
    fields = _entries(entry, known, f"{what} has an unknown field", f"{what}: ")
    return {name: field for name, field in fields.items() if field.node.tag != _TAG + "null"}


def _entries(entry: _Entry, known: Collection[str], unknown: str, prefix: str = "") -> dict[str, _Entry]:
    """What stands below a name, in the order of the file. An unknown name is refused first, so none is printed."""
    found: dict[str, _Entry] = {}
    for name, value in entry.node.value:
        one = _Entry(name.start_mark.line + 1, value)
        if not _is_text(name) or name.value not in known:
            raise _wrong(one, unknown)
        if name.value in found:
            raise _wrong(one, f"{prefix}{name.value} is there twice")
        found[name.value] = one
    return found


def _check_is_mapping(entry: _Entry, what: str) -> None:
    if not isinstance(entry.node, yaml.MappingNode):
        raise _wrong(entry, f'{what} has to be a list of fields such as "name: value"')


def _amount(entry: _Entry, what: str) -> float:
    number = _number(entry.node)
    if number is None:
        raise _wrong(entry, f"{what} has to be a plain number")
    if number < 0:
        raise _wrong(entry, f"{what} can't be negative")
    return number


def _number(node: yaml.Node) -> float | None:
    """A finite number that YAML reads as it looks. None for anything else: 010 is 8 for YAML, and 1:30 is 90."""
    if not isinstance(node, yaml.ScalarNode) or node.tag not in (_TAG + "int", _TAG + "float"):
        return None
    try:
        looks_like = float(node.value)
        number = yaml.constructor.SafeConstructor().construct_object(node)
    except (ValueError, OverflowError):
        return None
    return number if number == looks_like and math.isfinite(looks_like) else None


def _text(entry: _Entry, what: str) -> str:
    text = entry.node.value
    # The last part: half a character, which can't be saved.
    if not _is_text(entry.node) or not text.strip() or any("\ud800" <= letter <= "\udfff" for letter in text):
        raise _wrong(entry, f"{what} has to be a text")
    return text


def _choice(entry: _Entry, allowed: Collection[str], error: str) -> str:
    if not _is_text(entry.node) or entry.node.value not in allowed:
        raise _wrong(entry, error)
    return entry.node.value


def _is_text(node: yaml.Node) -> bool:
    return isinstance(node, yaml.ScalarNode) and node.tag == _TAG + "str"


def _wrong(entry: _Entry, what: str) -> FieldError:
    return FieldError(f"line {entry.line}: {what}")
