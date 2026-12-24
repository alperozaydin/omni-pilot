"""What the Health Index keeps of a MacroFactor export, with made-up workbooks."""
from __future__ import annotations

from datetime import datetime
from io import BytesIO
from zipfile import ZipFile

import pytest

from omni_pilot import macrofactor
from omni_pilot_cloud.errors import UnreadableFile
from omni_pilot_cloud.export_file import Finding, read_export_file
from tests.helpers import MUSCLE_GROUPS
from tests_cloud.helpers import export_file, food, quick_day, strength_set


def test_reads_days_and_foods_by_date():
    body = export_file(
        [quick_day("2026-01-03", 2000, steps=8000), quick_day("2026-01-04")],
        [food("2026-01-04", "Test Soup", time="19:00"), food("2026-01-03"), food("2026-01-04", "Test Porridge"),
         food("2026-01-04", None), food(None, "Test Lasagne")],
    )

    export = read_export_file(body)

    assert export.key == macrofactor.export_key(body, macrofactor.read_export(body))
    assert export.key.startswith("exports/2026-01-03_2026-01-04_")
    assert [(day["date"], day["calories_kcal"], day["steps"]) for day in export.days] == [
        ("2026-01-03", 2000, 8000), ("2026-01-04", None, None)]
    assert {day: [row["food_name"] for row in rows] for day, rows in export.foods.items()} == {
        "2026-01-03": ["Test Porridge"], "2026-01-04": ["Test Soup", "Test Porridge"]}
    assert export.made_at == "2026-01-05T12:00:00.000000"
    assert (export.latest_date, export.last_day) == ("2026-01-04", "2026-01-04")
    assert (export.food_log_complete, export.findings) == (True, [])


def test_a_day_without_a_date_is_left_out():
    row = {**quick_day("2026-01-03", 2000), "Date": None}
    assert read_export_file(export_file([row, quick_day("2026-01-04", 1900)])).days[0]["date"] == "2026-01-04"


def test_the_latest_date_counts_every_sheet():
    days, foods = [quick_day("2026-01-03", 2000)], [food("2026-01-04")]
    assert read_export_file(export_file(days, foods)).latest_date == "2026-01-04"
    assert read_export_file(export_file(days, foods, [strength_set("2026-01-05")])).latest_date == "2026-01-05"
    muscles = {"Muscle Groups - Sets": [["Date", *(f"{group} (sets)" for group in MUSCLE_GROUPS)], ["2026-01-06", 3]]}
    assert read_export_file(export_file(days, foods, sheets=muscles)).latest_date == "2026-01-06"


DAY, NEXT = "2026-01-03", "2026-01-04"


@pytest.mark.parametrize(("days", "foods", "partial_day"), [
    ([quick_day(DAY, expenditure=2000)], [food(DAY, kcal=1000), food(DAY, kcal=399)], DAY),
    ([quick_day(DAY, expenditure=2000)], [food(DAY, kcal=1000), food(DAY, kcal=400)], None),
    ([quick_day(DAY, target_kcal=2000)], [food(DAY, kcal=1399)], DAY),
    ([quick_day(DAY)], [food(DAY, kcal=1399)], None),
    ([], [food(DAY, kcal=1399)], None),
    ([quick_day("2026-01-02", 2000), quick_day(DAY, 900, expenditure=2000)], [], DAY),
    ([quick_day(DAY, expenditure=2000)], [food(DAY, kcal=None)], None),
    ([quick_day(DAY, 900, expenditure=2000)], [food(DAY, kcal=None)], DAY),
    ([quick_day(DAY, 1900, expenditure=2000)], [food(DAY, kcal=900)], DAY),  # the entries count, not the day's figure
    ([quick_day(DAY, expenditure=2000)], [food(DAY, kcal=900)], DAY),
    ([quick_day(DAY, 0, expenditure=2000)], [], DAY),
    ([quick_day(DAY, 900, expenditure=2000), quick_day(NEXT, expenditure=2000)], [], DAY),
    ([quick_day(DAY, 900, expenditure=2000), quick_day(NEXT, 1900, expenditure=2000)], [], None),
], ids=["under 70%", "exactly 70%", "only a target", "no expenditure", "no Quick Export", "only Quick Export",
        "entries without calories", "their day has calories", "entries before Quick Export", "one single day",
        "a real zero", "last row without food", "not the last day with food"])
def test_partial_day(days, foods, partial_day):
    assert read_export_file(export_file(days, foods)).partial_day == partial_day


@pytest.mark.parametrize(("made", "partial_day"), [
    ("2026-01-03T13:00:00", DAY), ("2026-01-04T13:00:00", None), (None, None)])
def test_a_planned_meal_does_not_hide_a_partly_logged_day(made, partial_day):
    """Food can be logged ahead. The day to check is the last one with food up to the day the file was made."""
    body = export_file([quick_day(DAY, 900, expenditure=2000)], [food(DAY, kcal=900), food(NEXT, kcal=400)], made=made)
    assert read_export_file(body).partial_day == partial_day


def test_findings():
    body = export_file([quick_day(DAY, 2000)], [food(DAY)], rename={"Steps": "Schritte"}, sheets={"New Sheet": [["x"]]})
    assert sorted(read_export_file(body).findings, key=str) == [
        Finding("missing_column", "Quick Export", "Steps"),
        Finding("unknown_column", "Quick Export", "Schritte"),
        Finding("unknown_sheet", "New Sheet", ""),
    ]


@pytest.mark.parametrize(("column", "complete"), [("Protein (g)", False), ("Fiber (g)", True)])
def test_a_food_log_without_a_needed_column_is_incomplete(column, complete):
    body = export_file(foods=[food(DAY)], rename={column: "Renamed"})
    assert read_export_file(body).food_log_complete is complete


def test_a_strength_only_export_has_no_days():
    export = read_export_file(export_file(sessions=[strength_set(DAY)]))
    assert (export.days, export.foods, export.last_day, export.partial_day) == ([], {}, None, None)
    assert (export.latest_date, export.findings) == (DAY, [])


def _zip_without_a_workbook() -> bytes:
    file = BytesIO()
    with ZipFile(file, "w") as parts:
        parts.writestr("notes.txt", "made up")
    return file.getvalue()


@pytest.mark.parametrize(("body", "text"), [
    (b"broken", "the file can't be opened"),
    (b"", "the file can't be opened"),
    (_zip_without_a_workbook(), "the file can't be opened"),
    (export_file(foods=[food(None)]), "no sheet has a date"),
    (export_file([quick_day(DAY, "x")]), 'Quick Export, row 2: "Calories (kcal)" is not a number'),
], ids=["no zip", "empty", "no workbook", "no date", "a text as calories"])
def test_unreadable(body, text):
    with pytest.raises(UnreadableFile) as error:
        read_export_file(body)
    assert str(error.value) == text


def test_running_out_of_memory_says_nothing_about_the_file(monkeypatch):
    def fail(body):
        raise MemoryError

    monkeypatch.setattr(macrofactor, "read_export", fail)
    with pytest.raises(MemoryError):
        read_export_file(b"")


def test_an_error_and_a_warning_never_quote_the_file(capsys, recwarn):
    with pytest.raises(UnreadableFile) as error:
        read_export_file(export_file([quick_day(DAY, "SECRET-VALUE")]))
    assert "SECRET-VALUE" not in str(error.value)

    body = _with_a_date_out_of_range()
    macrofactor.read_export(body)
    assert "99999999" in str(recwarn.pop().message)  # what openpyxl says about this file
    recwarn.clear()
    read_export_file(body)
    assert [str(warning.message) for warning in recwarn] == []
    assert capsys.readouterr() == ("", "")


def _with_a_date_out_of_range() -> bytes:
    """An export with a date cell, in a column the index doesn't use, whose serial number is no date."""
    body = export_file([quick_day(DAY, 2000, **{"Water (g)": datetime(2026, 1, 1)})])
    changed = BytesIO()
    with ZipFile(BytesIO(body)) as old, ZipFile(changed, "w") as new:
        for name in old.namelist():
            text = old.read(name)
            if name == "xl/worksheets/sheet1.xml":
                assert b"<v>46023</v>" in text
                text = text.replace(b"<v>46023</v>", b"<v>99999999</v>")
            new.writestr(name, text)
    return changed.getvalue()
