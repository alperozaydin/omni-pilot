from __future__ import annotations

import logging
from datetime import datetime

import openpyxl
import pytest
import yaml

from omni_pilot.macrofactor import MacroFactorError
from omni_pilot.parser import (
    check_last_day,
    extract_unique_foods,
    food_names_in_exports,
    generate_food_mappings,
    is_placeholder_weight,
    parse_daily_expenditure,
    parse_food_log,
    parse_food_logs,
)
from tests.helpers import (
    FOOD_LOG_HEADERS,
    QUICK_EXPORT_HEADERS,
    WORKOUT_LOG_HEADERS,
    food_entry,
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


class TestExtractUniqueFoods:
    def test_returns_sorted_unique_names(self):
        entries = [
            {"food_name": "Banana", "date": "2026-01-01"},
            {"food_name": "Apple", "date": "2026-01-01"},
            {"food_name": "Banana", "date": "2026-01-02"},
        ]
        result = extract_unique_foods(entries)
        assert result == ["Apple", "Banana"]

    def test_empty_entries(self):
        assert extract_unique_foods([]) == []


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


def _write_export(path, quick_export: list[list] | None) -> str:
    """Write a Food Log sheet and, unless None, a "Quick Export" sheet with the given rows."""
    wb = openpyxl.Workbook()
    wb.active.title = "Food Log"
    if quick_export is not None:
        ws = wb.create_sheet("Quick Export")
        ws.append(["Date", "Expenditure", "Trend Weight (kg)", "Calories (kcal)", "Target Calories (kcal)"])
        for row in quick_export:
            ws.append(row)
    wb.save(path)
    return str(path)


class TestParseDailyExpenditure:
    def test_reads_expenditure_by_date(self, tmp_path):
        path = _write_export(tmp_path / "export.xlsx", [
            [datetime(2026, 8, 8), 2570.0, 74.9, 2400.0, 2600.0],
            [datetime(2026, 8, 9), 2565.0, 74.9, None, 2600.0],
        ])
        assert parse_daily_expenditure(path) == {"2026-08-08": 2570.0, "2026-08-09": 2565.0}

    def test_falls_back_to_target_calories(self, tmp_path):
        path = _write_export(tmp_path / "export.xlsx", [[datetime(2026, 8, 9), None, 74.9, None, 2600.0]])
        assert parse_daily_expenditure(path) == {"2026-08-09": 2600.0}

    def test_leaves_out_days_with_neither_figure(self, tmp_path):
        path = _write_export(tmp_path / "export.xlsx", [[datetime(2026, 8, 9), None, 74.9, None, None]])
        assert parse_daily_expenditure(path) == {}

    def test_export_without_quick_export_sheet_has_no_expenditure(self, tmp_path):
        path = _write_export(tmp_path / "export.xlsx", None)
        assert parse_daily_expenditure(path) == {}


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


class TestCheckLastDay:
    def _entries(self, kcal_by_date: dict[str, float]) -> list:
        return [food_entry("Reis", date=d, calories_kcal=kcal) for d, kcal in kcal_by_date.items()]

    def test_last_day_under_70_percent_of_expenditure_is_partial(self):
        entries = self._entries({"2026-08-08": 2500.0, "2026-08-09": 1196.0})
        check = check_last_day(entries, {"2026-08-08": 2570.0, "2026-08-09": 2570.0})
        assert check == {"date": "2026-08-09", "logged_kcal": 1196.0, "expenditure_kcal": 2570.0, "partial": True}

    def test_lunch_only_export_just_over_half_is_partial(self):
        """The 2026-10-21 export: breakfast and lunch logged, 52% of the expenditure."""
        entries = self._entries({"2026-10-20": 2922.0, "2026-10-21": 1410.0})
        check = check_last_day(entries, {"2026-10-21": 2712.0})
        assert check is not None and check["partial"] is True

    def test_last_day_at_or_over_70_percent_of_expenditure_counts(self):
        entries = self._entries({"2026-08-08": 2500.0, "2026-08-09": 1800.0})
        check = check_last_day(entries, {"2026-08-09": 2570.0})
        assert check is not None and check["partial"] is False

    def test_lowest_full_day_seen_counts(self):
        """The lowest full day in the exports so far reached 79% of its expenditure."""
        entries = self._entries({"2026-08-08": 2500.0, "2026-08-09": 2030.0})
        check = check_last_day(entries, {"2026-08-09": 2570.0})
        assert check is not None and check["partial"] is False

    def test_sums_every_entry_of_the_last_day(self):
        entries = self._entries({"2026-08-08": 2500.0}) + [
            food_entry("Reis", date="2026-08-09", calories_kcal=1000.0),
            food_entry("Quick Add", date="2026-08-09", calories_kcal=900.0),
        ]
        check = check_last_day(entries, {"2026-08-09": 2570.0})
        assert check is not None
        assert check["logged_kcal"] == 1900.0
        assert check["partial"] is False

    def test_last_day_without_expenditure_counts(self):
        entries = self._entries({"2026-08-08": 2500.0, "2026-08-09": 300.0})
        check = check_last_day(entries, {"2026-08-08": 2570.0})
        assert check == {"date": "2026-08-09", "logged_kcal": 300.0, "expenditure_kcal": None, "partial": False}

    def test_only_day_is_never_partial(self):
        """Leaving out the only day would leave nothing to analyse."""
        assert check_last_day(self._entries({"2026-08-09": 300.0}), {"2026-08-09": 2570.0}) is None

    def test_no_entries(self):
        assert check_last_day([], {}) is None


def test_food_names_in_exports_unions_every_file(tmp_path):
    a = write_food_log(tmp_path / "a.xlsx", [food_row("Apfel"), food_row("Haferflocken")])
    b = write_food_log(tmp_path / "b.xlsx", [food_row("Haferflocken"), food_row("Milch")])

    assert food_names_in_exports([a, b]) == {"Apfel", "Haferflocken", "Milch"}


def test_food_names_in_exports_does_not_warn_about_quick_add(tmp_path, caplog):
    path = write_food_log(tmp_path / "a.xlsx", [food_row("Quick Add"), food_row("Apfel")])

    with caplog.at_level(logging.WARNING):
        names = food_names_in_exports([path])

    assert names == {"Apfel", "Quick Add"}
    assert caplog.records == []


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


@pytest.mark.parametrize("sheet_name, headers, row, column, parse", [
    ("Food Log", FOOD_LOG_HEADERS, {"Food Name": "Test Porridge", "Serving Qty": "many"}, "Serving Qty",
     parse_food_log),
    ("Quick Export", QUICK_EXPORT_HEADERS, {"Date": "2026-01-05", "Expenditure": "many"}, "Expenditure",
     parse_daily_expenditure),
])
def test_an_unusable_cell_is_named_with_the_file(tmp_path, sheet_name, headers, row, column, parse):
    path = write_workbook(tmp_path / "e.xlsx", {sheet_name: sheet(headers, row)})
    with pytest.raises(MacroFactorError) as exc:
        parse(path)
    assert str(exc.value) == f'{path}: {sheet_name}, row 2: "{column}" is not a number'


def test_rows_without_a_food_never_stop_reading_food(tmp_path):
    rows = sheet(FOOD_LOG_HEADERS, {"Date": "Total", "Calories (kcal)": "-"})
    path = write_workbook(tmp_path / "e.xlsx", {"Food Log": [*rows, food_row("Test Porridge")]})
    assert [e["food_name"] for e in parse_food_log(path)] == ["Test Porridge"]


def test_only_date_expenditure_and_target_matter_in_quick_export(tmp_path):
    path = write_workbook(tmp_path / "e.xlsx", {"Quick Export": sheet(
        QUICK_EXPORT_HEADERS,
        {"Date": "2026-01-05", "Expenditure": 2500, "Steps": "n/a"},
        {"Date": "Average", "Expenditure": 2400},
    )})
    assert parse_daily_expenditure(path) == {"2026-01-05": 2500.0}


def test_quick_add_warning_names_the_row_in_the_sheet(tmp_path, caplog):
    rows = [food_row("Test Porridge"), [None], food_row(None), food_row("Quick Add")]
    parse_food_log(write_food_log(tmp_path / "e.xlsx", rows))
    assert [r.getMessage()[:7] for r in caplog.records] == ["Row 5: "]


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
