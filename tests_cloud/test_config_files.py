"""supplements.yaml and reference_ranges.yaml: what passes the check, and what is said about a file that doesn't."""
from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

from omni_pilot.analysis_inputs import NUTRIENT_CATEGORIES
from omni_pilot_cloud import RANGES_KEY, SUPPLEMENTS_KEY
from omni_pilot_cloud.config_files import read_config
from omni_pilot_cloud.errors import FieldError

CONFIG = Path(__file__).parents[1] / "config"
EXAMPLE = CONFIG / "reference_ranges.example.yaml"
TEXT = EXAMPLE.read_text(encoding="utf-8")
KNOWN = [key for keys in NUTRIENT_CATEGORIES.values() for key in keys]
SLOW = {"vitamin_a_mcg", "vitamin_d_mcg", "b12_cobalamin_mcg", "iron_mg", "omega3_ala_g", "omega3_epa_dha_mg"}

EMPTY = "the file is empty; write {} for no supplements"
FORM = 'line 1: has to be a list of entries such as "name: value"'
PLAIN = "line 1: iron_mg has to be a plain number"
DAYS = "iron_mg: averaging_period_days has to be a whole number above zero"


def error_of(key: str, body: bytes) -> str:
    with pytest.raises(FieldError) as raised:
        read_config(key, body)
    return str(raised.value)


def test_the_example_ranges_pass():
    ranges = read_config(RANGES_KEY, EXAMPLE.read_bytes())
    assert list(ranges["nutrients"]) == KNOWN
    periods = {key: one["averaging_period_days"] for key, one in ranges["nutrients"].items()}
    assert {key for key, days in periods.items() if days == 28} == SLOW
    assert {days for key, days in periods.items() if key not in SLOW} == {7}
    assert "ul" not in ranges["nutrients"]["potassium_mg"]
    assert ranges["demographic"] == {"sex": "male", "age_group": "25-50", "body_weight_kg": 70}
    assert ranges["nutrients"]["vitamin_a_mcg"] == {
        "name": "Vitamin A", "unit": "mcg", "type": "rda", "rda": 850, "ul": 3000, "ul_applies_to": "retinol",
        "averaging_period_days": 28, "source": "DGE"}
    assert ranges["nutrients"]["leucine_g"] == {
        "name": "Leucine", "unit": "g", "type": "who_per_kg", "mg_per_kg": 39, "safe_mg_per_kg": 48,
        "source": "FAO/WHO/UNU 2007", "averaging_period_days": 7}


def test_shipped_reference_ranges_mark_the_partial_upper_limits():
    nutrients = read_config(RANGES_KEY, EXAMPLE.read_bytes())["nutrients"]
    assert {key for key, one in nutrients.items() if one.get("ul_applies_to") == "supplements"} == {
        "b3_niacin_mg", "folate_mcg", "vitamin_e_mg", "magnesium_mg"}
    assert nutrients["vitamin_a_mcg"]["ul_applies_to"] == "retinol"
    assert nutrients["magnesium_mg"]["ul"] == 350


@pytest.mark.parametrize(("body", "expected"), [
    (b"{}", {}),
    (b"vitamin_d_mcg: 25\niron_mg: 1.5\n", {"vitamin_d_mcg": 25, "iron_mg": 1.5}),
    (b"iron_mg: 0", {"iron_mg": 0}),
])
def test_supplements(body, expected):
    assert read_config(SUPPLEMENTS_KEY, body) == expected


def test_the_example_supplements_pass_with_one_line_filled_in():
    text = (CONFIG / "supplements.example.yaml").read_text(encoding="utf-8")
    assert error_of(SUPPLEMENTS_KEY, text.encode()) == EMPTY
    filled = text.replace("# vitamin_e_mg: 0.0 ", "vitamin_e_mg: 12.5 ")
    assert read_config(SUPPLEMENTS_KEY, filled.encode()) == {"vitamin_e_mg": 12.5}


REFUSED_SUPPLEMENTS = [
    (b"", EMPTY),
    (b"# only a comment", EMPTY),
    (b"- iron_mg", FORM),
    (b"SECRET", FORM),
    (b"iron_mg: 1\nSECRET: 1", "line 2: unknown nutrient"),
    (b"iron_mg: 1\n1: 1", "line 2: unknown nutrient"),
    (b"iron_mg: 1\n[SECRET]: 1", "line 2: unknown nutrient"),
    (b"iron_mg: 1\n<<: {zinc_mg: 1}", "line 2: unknown nutrient"),
    (b"SECRET: 1\nSECRET: 1", "line 1: unknown nutrient"),
    (b"iron_mg: 1\niron_mg: 2", "line 2: iron_mg is there twice"),
    *((b"iron_mg: " + value, PLAIN) for value in (
        b"", b"SECRET", b'"5"', b"true", b"2,5", b"[1]", b"{SECRET: 1}", b".nan", b".inf", b"-.inf", b"010", b"1:30",
        b"9" * 400, b"9" * 5000, b"1.0e+400", b"!!int SECRET", b'!!float ""')),
    (b"iron_mg: -1", "line 1: iron_mg can't be negative"),
]


@pytest.mark.parametrize(("body", "error"), REFUSED_SUPPLEMENTS)
def test_supplements_that_are_refused(body, error):
    assert error_of(SUPPLEMENTS_KEY, body) == error


NO_YAML = [b"iron_mg: [\n", b"iron_mg: SECRET: 1\n", b"iron_mg: 1\n---\niron_mg: 1\n", b'iron_mg: "\\UFFFFFFFF"',
           b"\xff\xfe\xff", b"[" * 5000]


@pytest.mark.parametrize("body", NO_YAML)
def test_a_file_that_is_no_yaml(body):
    assert re.fullmatch(r"(line \d+: )?not valid YAML", error_of(SUPPLEMENTS_KEY, body))


def test_an_error_of_yaml_names_the_line():
    assert error_of(SUPPLEMENTS_KEY, b"iron_mg: 1\nzinc_mg: SECRET: 1\n") == "line 2: not valid YAML"


def changed(change: Callable[[dict], object]) -> bytes:
    """The example ranges as a file, after `change` got its content."""
    content = yaml.safe_load(TEXT)
    change(content)
    return yaml.safe_dump(content, sort_keys=False).encode()


def without(*names: str) -> Callable[[dict], object]:
    """Leave out the entry at this path."""
    def change(content: dict) -> None:
        *path, last = names
        for name in path:
            content = content[name]
        del content[last]
    return change


def iron(**fields: object) -> bytes:
    """The example with other fields of iron."""
    return changed(lambda content: content["nutrients"]["iron_mg"].update(fields))


def replaced(old: str, new: str) -> bytes:
    """The example with one line of its text replaced, where YAML's own form of a value matters."""
    assert TEXT.count(old) == 1
    return TEXT.replace(old, new).encode()


REFUSED_RANGES = [
    (b"", "the file is empty"),
    (changed(without("nutrients")), "nutrients is missing"),
    (changed(without("demographic")), "demographic is missing"),
    (changed(lambda content: content.update(SECRET=1)), "unknown entry"),
    (changed(lambda content: content["demographic"].update(SECRET=1)), "demographic has an unknown field"),
    (changed(lambda content: content.update(demographic=5)),
     'demographic has to be a list of fields such as "name: value"'),
    (changed(without("demographic", "body_weight_kg")), "demographic: body_weight_kg is missing"),
    (changed(lambda content: content["demographic"].update(body_weight_kg=0)),
     "demographic: body_weight_kg has to be above zero"),
    (changed(lambda content: content["demographic"].update(body_weight_kg="SECRET")),
     "demographic: body_weight_kg has to be a plain number"),
    (changed(lambda content: content["demographic"].update(sex=5)), "demographic: sex has to be a text"),
    (changed(lambda content: (content["nutrients"].pop("iron_mg"), content["nutrients"].pop("zinc_mg"))),
     "nutrients has no iron_mg, zinc_mg"),
    (changed(lambda content: content["nutrients"].update(SECRET=1)), "unknown nutrient"),
    (changed(lambda content: content["nutrients"].update(iron_mg=5)),
     'iron_mg has to be a list of fields such as "name: value"'),
    (iron(ul_aplies_to="supplements"), "iron_mg has an unknown field"),
    (replaced("    ul: 45\n", "    ul: 45\n    ul: 46\n"), "iron_mg: ul is there twice"),
    (changed(without("nutrients", "iron_mg", "name")), "iron_mg: name is missing"),
    (changed(without("nutrients", "iron_mg", "unit")), "iron_mg: unit is missing"),
    (changed(without("nutrients", "iron_mg", "type")), "iron_mg: type is missing"),
    (changed(without("nutrients", "iron_mg", "rda")), "iron_mg: rda is missing"),
    (iron(rda=None), "iron_mg: rda is missing"),
    (changed(without("nutrients", "potassium_mg", "ai")), "potassium_mg: ai is missing"),
    (changed(without("nutrients", "leucine_g", "safe_mg_per_kg")), "leucine_g: safe_mg_per_kg is missing"),
    (iron(unit="mcg"), "iron_mg: unit has to be mg"),
    (iron(type="SECRET"), "iron_mg: type has to be rda, ai or who_per_kg"),
    (iron(ai=5), "iron_mg: ai isn't used with type rda"),
    (iron(mg_per_kg=5), "iron_mg: mg_per_kg isn't used with type rda"),
    (iron(rda="SECRET"), "iron_mg: rda has to be a plain number"),
    (iron(rda=-1), "iron_mg: rda can't be negative"),
    (replaced("    ul: 45\n", "    ul: 010\n"), "iron_mg: ul has to be a plain number"),
    (iron(ul_applies_to="SECRET"), "iron_mg: ul_applies_to has to be supplements or retinol"),
    (iron(ul_applies_to=["retinol"]), "iron_mg: ul_applies_to has to be supplements or retinol"),
    (iron(ul_applies_to="retinol"), "iron_mg: ul_applies_to can be retinol only for vitamin_a_mcg"),
    *((iron(averaging_period_days=days), DAYS) for days in (0, -1, 7.5, 7.0, True, "SECRET")),
    (iron(name=5), "iron_mg: name has to be a text"),
    (iron(name=""), "iron_mg: name has to be a text"),
    (iron(name=["SECRET"]), "iron_mg: name has to be a text"),
    (replaced('    name: "Iron"\n', '    name: "\\ud800"\n'), "iron_mg: name has to be a text"),
]
WITHOUT_LINE = {"the file is empty", "nutrients is missing", "demographic is missing"}


@pytest.mark.parametrize(("body", "error"), REFUSED_RANGES)
def test_ranges_that_are_refused(body, error):
    found = error_of(RANGES_KEY, body)
    if error not in WITHOUT_LINE:
        found, count = re.subn(r"^line \d+: ", "", found)
        assert count == 1
    assert found == error


def test_an_error_names_the_line():
    lines = TEXT.splitlines()
    index = next(at for at in range(lines.index("  iron_mg:"), len(lines)) if lines[at].startswith("    rda:"))
    lines[index] = "    rda: SECRET"
    assert error_of(RANGES_KEY, "\n".join(lines).encode()) == f"line {index + 1}: iron_mg: rda has to be a plain number"


def test_a_missing_field_names_the_line_of_its_nutrient():
    lines = TEXT.splitlines()
    index = lines.index("  iron_mg:")
    del lines[index + 1]
    assert error_of(RANGES_KEY, "\n".join(lines).encode()) == f"line {index + 1}: iron_mg: name is missing"


def test_an_empty_optional_field_is_left_out():
    ranges = read_config(RANGES_KEY, iron(ul=None, ul_applies_to=None, averaging_period_days=None, source=None))
    assert ranges["nutrients"]["iron_mg"] == {
        "name": "Iron", "unit": "mg", "type": "rda", "rda": 11, "averaging_period_days": 7}


def test_no_error_repeats_what_is_in_the_file():
    bodies = [(SUPPLEMENTS_KEY, body) for body in [*NO_YAML, *(body for body, _ in REFUSED_SUPPLEMENTS)]]
    bodies += [(RANGES_KEY, body) for body, _ in REFUSED_RANGES]
    assert [body for key, body in bodies if "SECRET" in error_of(key, body)] == []
