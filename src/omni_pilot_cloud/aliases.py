"""exercise_aliases.yaml: the old names of exercises that MacroFactor calls something else today. No S3.

The user writes and uploads the file. A broken one joins no names at all, so that a rebuild gives the same index, and
its errors never repeat a name.
"""
from __future__ import annotations

import sqlite3

import yaml

from omni_pilot.macrofactor import split_superset
from omni_pilot_cloud import ALIASES_KEY
from omni_pilot_cloud.errors import FieldError
from omni_pilot_cloud.health_index import insert, plain_name

_TEXT = "tag:yaml.org,2002:str"


def plain(name: str) -> str:
    """A name as it is compared, without a superset ending."""
    return plain_name(split_superset(name)[0])


def read_aliases(body: bytes) -> dict[str, str]:
    """Return the current name for each old one, as `plain` gives it. Raises FieldError.

    Read from the nodes and not from a dict, in which YAML silently keeps only the last of two equal names.
    """
    root = _root(body)
    if root is None:
        return {}
    if not isinstance(root, yaml.MappingNode):
        raise _wrong_form()
    entries = [(_name(current), _names(old)) for current, old in root.value]
    current_names = {plain(current) for current, _ in entries}
    if len(current_names) < len(entries):
        raise FieldError("the alias file has a current name twice")
    aliases: dict[str, str] = {}
    for current, old_names in entries:
        for old in map(plain, old_names):
            if old in current_names:
                raise FieldError("the alias file uses a current name as an old one")
            if old in aliases:
                raise FieldError("the alias file has an old name twice")
            aliases[old] = current
    return aliases


def _root(body: bytes) -> yaml.Node | None:
    """The document's node, None when it is empty."""
    try:
        return yaml.compose(body, Loader=yaml.SafeLoader)
    except (yaml.YAMLError, RecursionError):  # the latter for thousands of brackets in each other
        raise FieldError("the alias file is not valid YAML") from None


def _names(node: yaml.Node) -> list[str]:
    if not isinstance(node, yaml.SequenceNode) or not node.value:
        raise _wrong_form()
    return [_name(item) for item in node.value]


def _name(node: yaml.Node) -> str:
    """The text of a name, without a superset ending. A number or an empty text is none."""
    if not isinstance(node, yaml.ScalarNode) or node.tag != _TEXT or not node.value.strip():
        raise _wrong_form()
    if any("\ud800" <= letter <= "\udfff" for letter in node.value):  # half a character, which SQLite refuses
        raise _wrong_form()
    return split_superset(node.value)[0]


def _wrong_form() -> FieldError:
    return FieldError("the alias file has to be a list of names, each with its old names")


def replace_aliases(connection: sqlite3.Connection, aliases: dict[str, str], etag: str | None) -> None:
    """Put these aliases in place of all others. Without an ETag the index forgets the file too."""
    with connection:  # one transaction
        connection.execute("DELETE FROM exercise_aliases")
        connection.execute("DELETE FROM indexed_sources WHERE source_key = ?", (ALIASES_KEY,))
        for old_name, name in aliases.items():
            insert(connection, "exercise_aliases", {"old_name": old_name, "name": name})
        if etag is not None:
            insert(connection, "indexed_sources", {"source_key": ALIASES_KEY, "etag": etag})
