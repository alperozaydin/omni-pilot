"""The MacroFactor reader and the names of exports, with made-up workbooks."""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
import zipfile
from datetime import date, datetime
from io import BytesIO
from pathlib import Path

import openpyxl
import pytest

from omni_pilot.macrofactor import MacroFactorError, export_key, is_partly_logged, read_export
from tests.helpers import (
    FOOD_LOG_HEADERS,
    MUSCLE_GROUPS,
    QUICK_EXPORT_HEADERS,
    WORKOUT_LOG_HEADERS,
    sheet,
    write_workbook,
)

FOOD = {
    "Date": "2026-01-05", "Time": "08:00", "Food Name": "Test Porridge", "Serving Size": "bowl",
    "Serving Qty": 2.0, "Serving Weight (g)": 150.0, "Calories (kcal)": 320.0, "Fat (g)": 6.0,
    "Carbs (g)": 54.0, "Protein (g)": 12.0, "Fiber (g)": 8.0, "Iron (mg)": 3.0,
}


FOOD_RECORD = {
    "date": "2026-01-05", "time": "08:00", "food_name": "Test Porridge", "serving_size": "bowl",
    "serving_qty": 2.0, "serving_weight_g": 150.0, "total_weight_g": 300.0, "calories_kcal": 320.0,
    "protein_g": 12.0, "fat_g": 6.0, "carbs_g": 54.0, "fiber_g": 8.0, "weight_is_placeholder": False,
}


@pytest.fixture
def read(tmp_path):
    """read({"Food Log": rows, …}) → the export read from a workbook with these sheets."""
    return lambda sheets: read_export(Path(write_workbook(tmp_path / "export.xlsx", sheets)).read_bytes())


def test_reads_a_food_row(read):
    export = read({"Food Log": sheet(FOOD_LOG_HEADERS, FOOD)})
    assert export.foods == [FOOD_RECORD]
    assert (export.missing_columns, export.unknown_columns, export.unknown_sheets) == ({}, {}, [])


def test_reads_a_day(read):
    row = {"Date": datetime(2026, 1, 5), "Expenditure": 2400.0, "Trend Weight (kg)": 70.5, "Weight (kg)": 70.0,
           "Calories (kcal)": 2200.0, "Protein (g)": 120.0, "Fat (g)": 70.0, "Carbs (g)": 260.0,
           "Target Calories (kcal)": 2300.0, "Target Protein (g)": 130.0, "Target Fat (g)": 75.0,
           "Target Carbs (g)": 270.0, "Steps": 9000.0}
    [day] = read({"Quick Export": sheet(QUICK_EXPORT_HEADERS, row)}).days
    assert day == {
        "date": "2026-01-05", "expenditure_kcal": 2400.0, "trend_weight_kg": 70.5, "weight_kg": 70.0,
        "calories_kcal": 2200.0, "protein_g": 120.0, "fat_g": 70.0, "carbs_g": 260.0,
        "target_calories_kcal": 2300.0, "target_protein_g": 130.0, "target_fat_g": 75.0,
        "target_carbs_g": 270.0, "steps": 9000.0,
    }


def test_empty_cells_stay_empty(read):
    export = read({"Food Log": sheet(FOOD_LOG_HEADERS, {"Date": "2026-01-05", "Serving Qty": 2.0}),
                   "Quick Export": sheet(QUICK_EXPORT_HEADERS, {"Date": datetime(2026, 1, 5)})})
    [food], [day] = export.foods, export.days
    assert {k: v for k, v in food.items() if v is not None} == {
        "date": "2026-01-05", "serving_qty": 2.0, "weight_is_placeholder": False}   # kept without a name
    assert {k: v for k, v in day.items() if v is not None} == {"date": "2026-01-05"}


def test_a_logged_zero_stays_zero(read):
    [food] = read({"Food Log": sheet(FOOD_LOG_HEADERS, {**FOOD, "Fiber (g)": 0.0})}).foods
    assert food["fiber_g"] == 0.0


def test_columns_can_move(read):
    assert read({"Food Log": sheet(FOOD_LOG_HEADERS[::-1], FOOD)}).foods == [FOOD_RECORD]


def test_a_renamed_column_is_reported_twice_and_the_rest_is_read(read):
    headers = ["Energy (kcal)" if h == "Calories (kcal)" else h for h in FOOD_LOG_HEADERS]
    row = {("Energy (kcal)" if k == "Calories (kcal)" else k): v for k, v in FOOD.items()}
    export = read({"Food Log": sheet(headers, row)})
    assert export.missing_columns == {"Food Log": ["Calories (kcal)"]}
    assert export.unknown_columns == {"Food Log": ["Energy (kcal)"]}
    assert export.foods == [{**FOOD_RECORD, "calories_kcal": None}]


def test_a_missing_nutrient_column_is_reported_although_it_is_not_read(read):
    headers = [h for h in QUICK_EXPORT_HEADERS if h != "Zinc (mg)"]
    assert read({"Quick Export": sheet(headers)}).missing_columns == {"Quick Export": ["Zinc (mg)"]}


def test_missing_and_blank_sheets_mean_no_data(read):
    export = read({"Food Log": []})
    assert (export.foods, export.days, export.missing_columns) == ([], [], {})


def test_values_below_an_empty_header_row_are_reported_not_passed_off_as_no_data(read):
    export = read({
        "Food Log": [[None], *sheet(FOOD_LOG_HEADERS, FOOD)],
        "Active Program": [[None], ["Program: Test Plan"]],
    })
    assert (export.foods, export.program) == ([], None)
    assert export.missing_columns == {
        "Food Log": FOOD_LOG_HEADERS, "Active Program": ["Program", "Cycles", "Deload", "Color", "Icon"],
    }


def test_an_unknown_sheet_is_reported(read):
    assert read({"Food Log": sheet(FOOD_LOG_HEADERS), "Sleep": [["Date"]]}).unknown_sheets == ["Sleep"]


def test_rows_without_any_value_are_skipped(read):
    rows = sheet(FOOD_LOG_HEADERS, {}, FOOD, {"Food Name": "  "})
    assert read({"Food Log": rows}).foods == [FOOD_RECORD]


def test_placeholder_weight_is_marked(read):
    row = {**FOOD, "Serving Qty": 1.0, "Serving Weight (g)": 100.0, "Carbs (g)": 90.0, "Fat (g)": 30.0}
    assert read({"Food Log": sheet(FOOD_LOG_HEADERS, row)}).foods[0]["weight_is_placeholder"] is True


def test_text_in_a_number_cell_is_an_error_without_the_value(read):
    with pytest.raises(MacroFactorError) as exc:
        read({"Food Log": sheet(FOOD_LOG_HEADERS, FOOD, {**FOOD, "Calories (kcal)": "about 731"})})
    assert str(exc.value) == 'Food Log, row 3: "Calories (kcal)" is not a number'
    assert exc.value.__cause__ is None and exc.value.__suppress_context__


@pytest.mark.parametrize("text", ["NaN", "inf"])
def test_text_that_python_takes_for_a_number_is_an_error_too(read, text):
    with pytest.raises(MacroFactorError, match='Food Log, row 2: "Serving Qty" is not a number'):
        read({"Food Log": sheet(FOOD_LOG_HEADERS, {**FOOD, "Serving Qty": text})})


def test_empty_header_cells_and_short_rows(read):
    export = read({"Food Log": [[*FOOD_LOG_HEADERS, None, "  "], ["2026-01-05", "08:00", "Test Porridge"]]})
    assert export.unknown_columns == {}
    assert export.foods[0]["food_name"] == "Test Porridge" and export.foods[0]["calories_kcal"] is None


@pytest.mark.parametrize("cell", ["2026-01-05", "2026-01-05 00:00:00", datetime(2026, 1, 5, 8), date(2026, 1, 5)])
def test_every_kind_of_date_cell_gives_the_iso_date(read, cell):
    export = read({"Food Log": sheet(FOOD_LOG_HEADERS, {**FOOD, "Date": cell}),
                   "Quick Export": sheet(QUICK_EXPORT_HEADERS, {"Date": cell})})
    assert export.foods[0]["date"] == export.days[0]["date"] == "2026-01-05"


def test_text_that_is_no_date_is_an_error(read):
    with pytest.raises(MacroFactorError, match='Quick Export, row 2: "Date" is not a date'):
        read({"Quick Export": sheet(QUICK_EXPORT_HEADERS, {"Date": "yesterday"})})


def test_importing_the_reader_does_not_load_requests():
    code = "import sys, omni_pilot.macrofactor; sys.exit('requests' in sys.modules)"
    src = Path(__file__).parent.parent / "src"
    assert subprocess.run([sys.executable, "-c", code], env={**os.environ, "PYTHONPATH": str(src)}).returncode == 0


def set_row(exercise, workout="Test Plan (Day A)", duration=3000.0, date="2026-01-05", **cells):
    return {"Date": date, "Workout Duration": duration, "Workout": workout, "Exercise": exercise,
            "Set Type": "Standard Set", "Weight (kg)": 40.0, "Reps": 8.0, "RIR": 2.0, **cells}


def test_reads_a_session_with_interleaved_supersets(read):
    rows = [set_row("Test Row ∈ SS1", **{"Set Type": "Warm-Up Set", "RIR": None}),
            set_row("Test Press ∈ SS1"), set_row("Test Row ∈ SS1", **{"Weight (kg)": 0.0}),
            set_row("Test Plank", **{"Weight (kg)": None, "Duration": "00:45"})]
    [session] = read({"Workout Log": sheet(WORKOUT_LOG_HEADERS, *rows)}).sessions
    assert (session["date"], session["workout"], session["duration_s"]) == ("2026-01-05", "Test Plan (Day A)", 3000.0)
    assert session["sets"][0] == {
        "exercise": "Test Row", "exercise_raw": "Test Row ∈ SS1", "superset": "SS1", "set_type": "Warm-Up Set",
        "weight_kg": 40.0, "reps": 8.0, "rir": None, "base_weight_kg": None, "duration": None,
        "distance_short_m": None, "distance_long_km": None,
    }
    assert [(s["exercise"], s["superset"], s["weight_kg"], s["duration"]) for s in session["sets"][1:]] == [
        ("Test Press", "SS1", 40.0, None), ("Test Row", "SS1", 0.0, None), ("Test Plank", None, None, "00:45")]


@pytest.mark.parametrize("second", [{"workout": "Test Plan (Day B)"}, {"duration": 1200.0}, {"date": "2026-01-06"}])
def test_sessions_differ_by_date_name_or_duration_and_keep_the_file_order(read, second):
    rows = [set_row("Z Squat"), set_row("A Curl", **second), set_row("Z Lunge")]
    sessions = read({"Workout Log": sheet(WORKOUT_LOG_HEADERS, *rows)}).sessions
    assert [[s["exercise"] for s in session["sets"]] for session in sessions] == [["Z Squat", "Z Lunge"], ["A Curl"]]


def test_a_missing_strength_column_is_reported_and_the_rest_is_read(read):
    headers = ["Tempo" if h == "Exercise" else h for h in WORKOUT_LOG_HEADERS]
    row = {k: v for k, v in set_row("x").items() if k != "Exercise"}
    export = read({"Workout Log": sheet(headers, row)})
    assert export.missing_columns == {"Workout Log": ["Exercise"]}
    assert export.unknown_columns == {"Workout Log": ["Tempo"]}
    [strength_set] = export.sessions[0]["sets"]
    assert strength_set["exercise"] is None and strength_set["exercise_raw"] is None and strength_set["reps"] == 8.0


def test_joins_both_muscle_group_sheets(read):
    day = datetime(2026, 1, 5)
    export = read({
        "Muscle Groups - Sets": sheet(["Date", *(f"{g} (sets)" for g in MUSCLE_GROUPS)],
                                      {"Date": day, "Chest (sets)": 4.0, "Lats (sets)": 1.5}),
        "Muscle Groups - Volume": sheet(["Date", *(f"{g} (kg)" for g in MUSCLE_GROUPS)],
                                        {"Date": day, "Chest (kg)": 900.0}),
    })
    assert len(export.muscle_groups) == 22 and export.missing_columns == {}
    assert [m for m in export.muscle_groups if m["sets"] is not None] == [
        {"date": "2026-01-05", "muscle_group": "Chest", "sets": 4.0, "volume_kg": 900.0},
        {"date": "2026-01-05", "muscle_group": "Lats", "sets": 1.5, "volume_kg": None},
    ]


def test_one_muscle_group_sheet_alone_is_enough(read):
    rows = sheet(["Date", *(f"{g} (kg)" for g in MUSCLE_GROUPS)], {"Date": datetime(2026, 1, 5), "Neck (kg)": 5.0})
    export = read({"Muscle Groups - Volume": rows})
    assert {"date": "2026-01-05", "muscle_group": "Neck", "sets": None, "volume_kg": 5.0} in export.muscle_groups
    assert export.missing_columns == {}


LABELS = ["Program: Test Plan: Base", "Cycles: 2", "Deload: None", "Color: Blue", "Icon: Star"]


def cycle(n, sets=2):
    return [f"Cycle {n}", "Exercise", "Skipped", "Notes",
            *(f"Set {i} {part}" for i in range(1, sets + 1) for part in ("Type", "Rep Range", "RIR", "Rest"))]


def test_reads_the_nested_program(read):
    export = read({"Active Program": [
        LABELS, ["Block 1"], cycle(1),
        ["Day A @ Gym", "Test Squat ∈ SS1", "No", "slow",
         "Standard Set", "5 - 8", 2.0, None, "Failure Set", "9+", "0 - 1"],
        [None, "Test Row ∈ SS1", "Yes", None, "Standard Set", "8 - 12", 1.0],
        ["Rest"],
        cycle(2), ["Rest"],
    ]})
    program = export.program
    assert (program["name"], program["cycle_count"], program["deload"]) == ("Test Plan: Base", "2", "None")
    [block] = program["blocks"]
    assert block["name"] == "Block 1" and [c["name"] for c in block["cycles"]] == ["Cycle 1", "Cycle 2"]
    day, rest = block["cycles"][0]["days"]
    assert rest == {"name": "Rest", "exercises": []}
    assert day["name"] == "Day A @ Gym"
    assert day["exercises"] == [
        {"exercise": "Test Squat", "exercise_raw": "Test Squat ∈ SS1", "superset": "SS1", "skipped": "No",
         "notes": "slow",
         "sets": [{"set_type": "Standard Set", "rep_range": "5 - 8", "rir": 2.0, "rest": None},
                  {"set_type": "Failure Set", "rep_range": "9+", "rir": "0 - 1", "rest": None}]},
        {"exercise": "Test Row", "exercise_raw": "Test Row ∈ SS1", "superset": "SS1", "skipped": "Yes",
         "notes": None,
         "sets": [{"set_type": "Standard Set", "rep_range": "8 - 12", "rir": 1.0, "rest": None}]},
    ]
    assert (export.missing_columns, export.unknown_columns) == ({}, {})


def test_a_program_with_five_sets_has_no_unknown_columns(read):
    row = ["Day A", "Test Squat", "No", None, *(["Standard Set", "5 - 8", 2.0, None] * 5)]
    export = read({"Active Program": [LABELS, ["Block 1"], cycle(1, sets=5), row]})
    assert len(export.program["blocks"][0]["cycles"][0]["days"][0]["exercises"][0]["sets"]) == 5
    assert export.unknown_columns == {}


def test_empty_labels_mean_no_active_program(read):
    export = read({"Active Program": [["Program:", "Cycles:", "Deload:", "Color:", "Icon:"]]})
    assert export.program is None and export.missing_columns == {}


def test_changed_program_columns_are_reported_once(read):
    changed = [{"Notes": "Comment", "Set 2 RIR": "Set 2 Effort"}.get(h, h) for h in cycle(1)]
    export = read({"Active Program": [["Program: Test Plan", "Cycles: 2", "Deload: None", "Color: Blue"],
                                      ["Block 1"], changed, ["Rest"], ["Cycle 2", *changed[1:]], ["Rest"]]})
    assert export.missing_columns == {"Active Program": ["Icon", "Notes", "Set 2 RIR"]}
    assert export.unknown_columns == {"Active Program": ["Comment", "Set 2 Effort"]}


def test_an_unexpected_program_layout_does_not_stop_the_other_sheets(read):
    export = read({"Active Program": [LABELS, ["Day A", "Test Squat"], cycle(1), [None, "Test Row", "No"]],
                   "Food Log": sheet(FOOD_LOG_HEADERS, FOOD)})
    assert export.foods == [FOOD_RECORD]
    [block] = export.program["blocks"]
    assert block["name"] is None
    assert [e["exercise"] for e in block["cycles"][0]["days"][0]["exercises"]] == ["Test Row"]


def key_of(tmp_path, sheets):
    body = Path(write_workbook(tmp_path / "export.xlsx", sheets)).read_bytes()
    return export_key(body, read_export(body)), hashlib.sha256(body).hexdigest()[:8]


def foods_on(*dates):
    return sheet(FOOD_LOG_HEADERS, *({**FOOD, "Date": d} for d in dates))


DAYS = sheet(QUICK_EXPORT_HEADERS, {"Date": datetime(2026, 1, 1)}, {"Date": datetime(2026, 1, 9)})


SETS = sheet(WORKOUT_LOG_HEADERS, set_row("Test Row", date="2026-01-12"))


def test_named_by_the_food_dates_when_there_are_any(tmp_path):
    foods = foods_on("2026-01-06", "2026-01-04", "2026-01-05")
    key, digest = key_of(tmp_path, {"Food Log": foods, "Quick Export": DAYS, "Workout Log": SETS})
    assert key == f"exports/2026-01-04_2026-01-06_{digest}.xlsx"


@pytest.mark.parametrize("sheets, dates", [
    ({"Food Log": foods_on(), "Quick Export": DAYS, "Workout Log": SETS}, "2026-01-01_2026-01-12"),
    ({"Quick Export": DAYS}, "2026-01-01_2026-01-09"),
    ({"Workout Log": SETS}, "2026-01-12_2026-01-12"),
])
def test_named_by_the_other_sheets_without_food(tmp_path, sheets, dates):
    key, digest = key_of(tmp_path, sheets)
    assert key == f"exports/{dates}_{digest}.xlsx"


def test_no_name_without_a_date(tmp_path):
    assert key_of(tmp_path, {"Food Log": foods_on(), "Active Program": [["Program: Test Plan"]]})[0] is None


def _made(created: datetime) -> bytes:
    wb = openpyxl.Workbook()
    wb.properties.created = created
    file = BytesIO()
    wb.save(file)
    return file.getvalue()


def _with_core(file: bytes, change) -> bytes:
    """The same file with another docProps/core.xml: `change` gets its text and returns the new one, or None."""
    changed = BytesIO()
    with zipfile.ZipFile(BytesIO(file)) as old, zipfile.ZipFile(changed, "w") as new:
        for name in old.namelist():
            body = old.read(name)
            if name == "docProps/core.xml":
                text = change(body.decode())
                assert text != body.decode()
                if text is None:
                    continue
                body = text.encode()
            new.writestr(name, body)
    return changed.getvalue()


def test_made_at_is_the_files_own_time():
    assert read_export(_made(datetime(2026, 1, 5, 12))).made_at == "2026-01-05T12:00:00.000000"


@pytest.mark.parametrize(("text", "made_at"), [
    ("2026-01-05T12:00:00", "2026-01-05T12:00:00.000000"),
    ("2026-01-05T12:00:00.123456", "2026-01-05T12:00:00.123456"),
    ("2026-01-05T12:00:00+02:00", "2026-01-05T12:00:00.000000"),  # as it reads, not converted
])
def test_made_at_always_has_the_same_form(text, made_at):
    file = _made(datetime(2026, 1, 5, 12))
    file = _with_core(file, lambda core: re.sub(r"(<dcterms:created[^>]*>).*?<", rf"\g<1>{text}<", core))
    assert read_export(file).made_at == made_at


@pytest.mark.parametrize("change", [
    lambda core: None,
    lambda core: re.sub(r"<dcterms:created.*?</dcterms:created>", "", core),
    lambda core: re.sub(r"(<dcterms:created[^>]*>).*?<", r"\1<", core),
], ids=["no part", "no element", "empty"])
def test_made_at_is_none_when_the_file_has_no_time(change):
    """openpyxl would give the current time, another one at every read."""
    file = _with_core(_made(datetime(2026, 1, 5, 12)), change)
    assert [read_export(file).made_at for _ in range(2)] == [None, None]


@pytest.mark.parametrize(("logged", "expenditure", "partial"), [
    (1399.0, 2000.0, True), (1400.0, 2000.0, False), (0.0, 2000.0, True), (100.0, None, False),
])
def test_is_partly_logged(logged, expenditure, partial):
    assert is_partly_logged(logged, expenditure) is partial
