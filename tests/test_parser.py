from __future__ import annotations

import pytest
import yaml

from omni_pilot.macrofactor import MacroFactorError, is_placeholder_weight
from omni_pilot.parser import (
    food_names_in_exports,
    generate_food_mappings,
    parse_food_log,
    parse_food_logs,
)
from tests.helpers import (
    FOOD_LOG_HEADERS,
    WORKOUT_LOG_HEADERS,
    food_row,
    sheet,
    write_food_log,
    write_strength_export,
    write_workbook,
)


class TestParseFoodLog:
    def test_food_entry_has_exactly_these_fields_and_values(self, tmp_path):
        """The custom-foods skill compares whole entries, so nothing here may change."""
        row = ["2026-01-05", "08:00", " Test Porridge ", "bowl", 2, 150, 320.0, 6.0, None, 12.0]
        [entry] = parse_food_log(write_food_log(tmp_path / "export.xlsx", [row]))
        assert list(entry.items()) == [
            ("date", "2026-01-05"), ("time", "08:00"), ("food_name", "Test Porridge"), ("serving_size", "bowl"),
            ("serving_qty", 2.0), ("serving_weight_g", 150.0), ("total_weight_g", 300.0), ("calories_kcal", 320.0),
            ("protein_g", 12.0), ("fat_g", 6.0), ("carbs_g", 0.0), ("fiber_g", None),
            ("weight_is_placeholder", False),
        ]

    def test_skips_entries_with_no_food_name(self, tmp_path):
        rows = [food_row("Test Porridge"), food_row(None), food_row("  ")]
        entries = parse_food_log(write_food_log(tmp_path / "export.xlsx", rows))
        assert [e["food_name"] for e in entries] == ["Test Porridge"]

    def test_export_without_food_log_sheet_has_no_entries(self, tmp_path):
        """A strength-only export (BAR-143)."""
        assert parse_food_log(write_strength_export(tmp_path / "strength.xlsx")) == []


class TestParseLoggedFiber:
    def test_reads_logged_fiber(self, tmp_path):
        path = write_food_log(tmp_path / "export.xlsx", [food_row("Himbeeren", fiber=8.1)])

        assert parse_food_log(path)[0]["fiber_g"] == pytest.approx(8.1)

    def test_empty_fiber_cell_is_none_not_zero(self, tmp_path):
        """MacroFactor leaves the cell empty when it has no value; that is not a measured zero."""
        path = write_food_log(tmp_path / "export.xlsx", [food_row("Pretzel")])

        assert parse_food_log(path)[0]["fiber_g"] is None

    def test_logged_zero_fiber_is_kept_as_zero(self, tmp_path):
        path = write_food_log(tmp_path / "export.xlsx", [food_row("Honey", fiber=0.0)])

        assert parse_food_log(path)[0]["fiber_g"] == 0.0

    def test_export_without_fiber_column_has_no_logged_fiber(self, tmp_path):
        rows = [food_row("Reis", columns=10)]
        path = write_food_log(tmp_path / "export.xlsx", rows, headers=FOOD_LOG_HEADERS[:10])

        assert parse_food_log(path)[0]["fiber_g"] is None


class TestGenerateFoodMappings:
    def test_creates_empty_mappings_when_no_valid_mappings(self, tmp_path):
        output_path = str(tmp_path / "food_mappings.yaml")
        foods = ["Banana", "Haferflocken", "Quick Add"]
        generate_food_mappings(foods, {}, output_path)

        with open(output_path) as f:
            data = yaml.safe_load(f)
        assert "mappings" in data
        assert data["mappings"] == {}

    def test_preserves_existing_valid_mappings_only(self, tmp_path):
        output_path = str(tmp_path / "food_mappings.yaml")
        foods = ["Banana", "Haferflocken", "New Food"]
        existing = {"Banana": "banana", "Haferflocken": "rolled oats", "New Food": ""}
        result = generate_food_mappings(foods, existing, output_path)
        assert result is True

        with open(output_path) as f:
            data = yaml.safe_load(f)
        assert data["mappings"] == {
            "Banana": "banana",
            "Haferflocken": "rolled oats",
        }

    def test_does_not_modify_file_if_mappings_are_identical(self, tmp_path):
        import os
        output_path = str(tmp_path / "food_mappings.yaml")
        foods = ["Banana", "Haferflocken"]
        existing = {"Banana": "banana", "Haferflocken": "rolled oats"}
        # Initial write
        first_result = generate_food_mappings(foods, existing, output_path)
        assert first_result is True

        # Set specific old mtime
        os.utime(output_path, (1000000.0, 1000000.0))
        mtime_before = os.path.getmtime(output_path)

        # Call again with identical data
        second_result = generate_food_mappings(foods, existing, output_path)
        assert second_result is False

        mtime_after = os.path.getmtime(output_path)
        assert mtime_after == mtime_before

    @pytest.mark.parametrize("content", [
        b"mappings: [Secret Food", b"mappings: \xff", b"mappings: {Secret Food: 2026-99-99}",
    ], ids=["no YAML", "no UTF-8", "no date"])
    def test_a_file_that_cannot_be_read_is_replaced_with_a_warning(self, tmp_path, caplog, content):
        path = tmp_path / "food_mappings.yaml"
        path.write_bytes(content)

        assert generate_food_mappings([], {"Banana": "banana"}, str(path)) is True

        assert yaml.safe_load(path.read_text())["mappings"] == {"Banana": "banana"}
        [record] = caplog.records
        assert record.levelname == "WARNING" and "food_mappings.yaml" in record.message
        assert "Secret Food" not in caplog.text

    def test_a_bug_while_comparing_is_no_unreadable_file(self, tmp_path, mocker):
        path = tmp_path / "food_mappings.yaml"
        path.write_text("mappings: {Banana: banana}")
        mocker.patch("omni_pilot.parser.yaml.safe_load", side_effect=AttributeError("a bug"))

        with pytest.raises(AttributeError, match="a bug"):
            generate_food_mappings([], {"Apple": "apple"}, str(path))

        assert path.read_text() == "mappings: {Banana: banana}"


class TestPlaceholderWeight:
    @pytest.mark.parametrize("serving_g, total_g, p, f, c, expected", [
        (100.0, 100.0, 53, 56, 54, True),     # King's Steakhouse: 163 g of macros in 100 g
        (100.0, 110.0, 55, 39, 99, True),     # Custom Chicken Doner: 1.1 x 100 g
        (100.0, 100.0, 7, 0.4, 80.6, False),  # Basmatireis: a real 100 g serving, 88 g of macros
        (100.0, 100.0, 25, 22, 34, False),    # Double Cheeseburger: 81 g, possible
        (100.0, 100.0, 50, 4, 50, False),     # exactly 104 g: inside the 5% margin
        (5.0, 5.0, 0, 5, 0, False),           # 5 g of oil: not a 100 g serving
    ])
    def test_rule(self, serving_g, total_g, p, f, c, expected):
        assert is_placeholder_weight(serving_g, total_g, p, f, c) is expected

    def test_parse_food_log_sets_the_flag(self, tmp_path):
        kings = ["2026-10-11", "12:00", "King's Steakhouse Double", "serving", 1, 100, 930.0, 56.0, 54.0, 53.0]
        reis = ["2026-10-11", "13:00", "Basmatireis", "serving", 1, 100, 356.0, 0.4, 80.6, 7.0]
        path = write_food_log(tmp_path / "export.xlsx", [kings, reis])
        entries = parse_food_log(path)
        assert [e["weight_is_placeholder"] for e in entries] == [True, False]


def test_food_names_in_exports_unions_every_file(tmp_path):
    a = write_food_log(tmp_path / "a.xlsx", [food_row("Apfel"), food_row("Haferflocken")])
    b = write_food_log(tmp_path / "b.xlsx", [food_row("Haferflocken"), food_row("Milch")])

    assert food_names_in_exports([a, b]) == {"Apfel", "Haferflocken", "Milch"}


NEEDED = [
    "Date", "Food Name", "Serving Qty", "Serving Weight (g)", "Calories (kcal)", "Fat (g)", "Carbs (g)", "Protein (g)",
]


@pytest.mark.parametrize("column", NEEDED)
def test_a_missing_needed_column_stops_the_run(tmp_path, column):
    headers = [h if h != column else "Renamed" for h in FOOD_LOG_HEADERS]
    path = write_food_log(tmp_path / "export.xlsx", [food_row("Test Porridge")], headers=headers)
    with pytest.raises(MacroFactorError) as exc:
        parse_food_log(path)
    assert str(exc.value) == f'{path}: the Food Log sheet has no column "{column}" (renamed by MacroFactor?)'


def test_other_missing_columns_count_as_empty(tmp_path):
    headers = [h for h in FOOD_LOG_HEADERS if h not in ("Time", "Serving Size", "Fiber (g)")]
    row = {"Date": "2026-01-05", "Food Name": "Test Porridge", "Serving Qty": 2, "Serving Weight (g)": 150}
    [entry] = parse_food_log(write_workbook(tmp_path / "e.xlsx", {"Food Log": sheet(headers, row)}))
    assert (entry["time"], entry["serving_size"], entry["fiber_g"]) == ("", "", None)


def test_columns_can_move(tmp_path):
    row = dict(zip(FOOD_LOG_HEADERS, food_row("Test Porridge", fiber=3.0)))
    usual = write_workbook(tmp_path / "a.xlsx", {"Food Log": sheet(FOOD_LOG_HEADERS, row)})
    moved = write_workbook(tmp_path / "b.xlsx", {"Food Log": sheet(FOOD_LOG_HEADERS[::-1], row)})
    assert parse_food_log(moved) == parse_food_log(usual) != []


def test_an_odd_strength_sheet_does_not_stop_reading_food(tmp_path):
    path = write_workbook(tmp_path / "e.xlsx", {
        "Food Log": [FOOD_LOG_HEADERS, food_row("Test Porridge")],
        "Workout Log": sheet(WORKOUT_LOG_HEADERS, {"Date": "2026-01-05", "Reps": "many"}),
    })
    assert len(parse_food_log(path)) == 1


def test_several_missing_needed_columns_are_all_named(tmp_path):
    headers = [h for h in FOOD_LOG_HEADERS if h not in ("Serving Qty", "Protein (g)")]
    path = write_workbook(tmp_path / "e.xlsx", {"Food Log": sheet(headers, {"Food Name": "Test Porridge"})})
    with pytest.raises(MacroFactorError) as exc:
        parse_food_log(path)
    assert str(exc.value) == (
        f'{path}: the Food Log sheet has no columns "Serving Qty", "Protein (g)" (renamed by MacroFactor?)'
    )


def test_an_unusable_cell_is_named_with_the_file(tmp_path):
    row = {"Food Name": "Test Porridge", "Serving Qty": "many"}
    path = write_workbook(tmp_path / "e.xlsx", {"Food Log": sheet(FOOD_LOG_HEADERS, row)})
    with pytest.raises(MacroFactorError) as exc:
        parse_food_log(path)
    assert str(exc.value) == f'{path}: Food Log, row 2: "Serving Qty" is not a number'


def test_rows_without_a_food_never_stop_reading_food(tmp_path):
    rows = sheet(FOOD_LOG_HEADERS, {"Date": "Total", "Calories (kcal)": "-"})
    path = write_workbook(tmp_path / "e.xlsx", {"Food Log": [*rows, food_row("Test Porridge")]})
    assert [e["food_name"] for e in parse_food_log(path)] == ["Test Porridge"]


def test_a_food_log_with_an_empty_header_row_stops_the_run(tmp_path):
    path = write_workbook(tmp_path / "e.xlsx", {"Food Log": [[None], FOOD_LOG_HEADERS, food_row("Test Porridge")]})
    with pytest.raises(MacroFactorError, match='the Food Log sheet has no columns "Date", "Food Name"'):
        parse_food_log(path)


def test_parse_food_logs_skips_an_export_with_a_renamed_column(tmp_path, capsys):
    first = write_food_log(tmp_path / "a.xlsx", [food_row("Test Porridge")])
    renamed = write_food_log(tmp_path / "b.xlsx", [food_row("Test Lasagne")],
                             headers=["Eiweiß (g)" if h == "Protein (g)" else h for h in FOOD_LOG_HEADERS])
    last = write_food_log(tmp_path / "c.xlsx", [food_row("Test Soup")])

    logs = parse_food_logs([first, renamed, last])

    assert [[entry["food_name"] for entry in log] for log in logs] == [["Test Porridge"], ["Test Soup"]]
    captured = capsys.readouterr()
    assert captured.err == (
        f'Skipped {renamed}: the Food Log sheet has no column "Protein (g)" (renamed by MacroFactor?)\n'
    )
    assert captured.out == ""


def test_parse_food_logs_stops_for_a_broken_cell(tmp_path):
    good = write_food_log(tmp_path / "a.xlsx", [food_row("Test Porridge")])
    broken = write_workbook(tmp_path / "b.xlsx", {
        "Food Log": sheet(FOOD_LOG_HEADERS, {"Food Name": "Test Soup", "Serving Qty": "x"}),
    })
    with pytest.raises(MacroFactorError, match='"Serving Qty" is not a number'):
        parse_food_logs([good, broken])
