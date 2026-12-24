"""exercise_aliases.yaml: which names it joins, and what is wrong with a file that joins none."""
from __future__ import annotations

from pathlib import Path

import pytest

from omni_pilot_cloud.aliases import plain, read_aliases
from omni_pilot_cloud.errors import FieldError

EXAMPLE = Path(__file__).parents[1] / "config" / "exercise_aliases.example.yaml"

NO_YAML = "the alias file is not valid YAML"
FORM = "the alias file has to be a list of names, each with its old names"
OLD_TWICE = "the alias file has an old name twice"
CURRENT_AS_OLD = "the alias file uses a current name as an old one"
CURRENT_TWICE = "the alias file has a current name twice"


def test_reads_old_names():
    body = "Test Row (Cable):\n  - Test Row\n  - 'Old  Test Row ∈ SS1'\nTest Dip: [Test Chair Dip]\n".encode()
    assert read_aliases(body) == {
        "test row": "Test Row (Cable)", "old test row": "Test Row (Cable)", "test chair dip": "Test Dip"}


@pytest.mark.parametrize(("name", "expected"), [
    ("Test Row", "test row"), ("  TEST   row ", "test row"), ("Test Row ∈ SS1", "test row"), ("Straße", "strasse")])
def test_plain(name, expected):
    assert plain(name) == expected


@pytest.mark.parametrize("body", [b"", b"# nothing\n"])
def test_an_empty_file_joins_nothing(body):
    assert read_aliases(body) == {}


@pytest.mark.parametrize(("body", "error"), [
    (b"SECRET: [a", NO_YAML),
    (b"SECRET: [a]\n---\nb: [c]", NO_YAML),
    (b"SECRET: [\xff]", NO_YAML),
    (b"SECRET: " + b"[" * 5000 + b"]" * 5000, NO_YAML),
    (b"- SECRET\n", FORM),
    (b"SECRET\n", FORM),
    (b"SECRET: old\n", FORM),
    (b"SECRET:\n", FORM),
    (b"SECRET: []\n", FORM),
    (b"SECRET: [7]\n", FORM),
    (b"7: [SECRET]\n", FORM),
    (b"SECRET: ['']\n", FORM),
    (b"' ': [SECRET]\n", FORM),
    (b"SECRET: {a: b}\n", FORM),
    (b'SECRET: ["\\ud800"]\n', FORM),
    (b"SECRET: [!!python/name:os.system a]\n", FORM),
    (b"SECRET: [a, A]\n", OLD_TWICE),
    (b"SECRET: [a]\nb: [' a ']\n", OLD_TWICE),
    (b"SECRET: [secret]\n", CURRENT_AS_OLD),
    (b"SECRET: [a]\nb: [SECRET]\n", CURRENT_AS_OLD),
    (b"SECRET: [a]\nSECRET: [b]\n", CURRENT_TWICE),
    (b"SECRET: [a]\nsecret: [b]\n", CURRENT_TWICE),
])
def test_a_broken_file(body, error):
    with pytest.raises(FieldError) as raised:
        read_aliases(body)
    assert str(raised.value) == error


def test_the_example_file_is_valid():
    assert read_aliases(EXAMPLE.read_bytes()) == {
        "test row": "Test Row (Cable)", "old test row": "Test Row (Cable)"}
