"""How answers are put together: tables, the size limit and the age of the data."""
import pytest

from omni_pilot_cloud.server.answer import MAX_CHARACTERS, Notes, ReadableError, Section, Table, write
from omni_pilot_cloud.server.data_age import DataAge, data_age, data_age_line
from tests_cloud.helpers import connect, export_file, quick_day, simple_document, strength_set

AGE = DataAge("2026-01-05", None, "2026-01-03")
LAST_LINE = "Data has arrived up to: workouts Mon 5 Jan 2026, strength sessions Sat 3 Jan 2026, no nutrition data yet."


def test_table():
    rows = [("1", "under 120", None), ("2", None, None)]
    table = Table(("Zone", "bpm", "Power"), rows, "Zones", frozenset({"Power"}))
    assert write([Section("A", ["Head", table])], AGE) == (
        f"Head\n\nZones\nZone | bpm\n1    | under 120\n2    | –\n\n{LAST_LINE}")


def test_an_optional_column_stays_when_a_row_has_a_value():
    table = Table(("A", "B"), [("1", None), ("2", "x")], optional=frozenset({"B"}))
    assert "A | B\n1 | –\n2 | x" in write([Section("A", [table])], AGE)


def test_a_title_may_have_several_lines_and_no_line_ends_in_a_space():
    table = Table(("A", "Long column"), [("1", "")], "First\nSecond")
    text = write([Section("A", [table])], AGE)
    assert text.startswith("First\nSecond\nA | Long column\n1 |")
    assert all(line == line.rstrip() for line in text.split("\n"))


def test_a_readable_error_can_say_how_current_the_data_is():
    assert str(ReadableError("No.")) == "No."
    assert str(ReadableError("No.", age=AGE)) == f"No.\n{LAST_LINE}"


def test_a_readable_error_keeps_its_reason_and_is_no_ingest_error():
    from omni_pilot_cloud.errors import IngestError
    error = ReadableError("No.", reason="unknown_type")
    assert error.reason == "unknown_type" and ReadableError("No.").reason is None
    assert not isinstance(error, IngestError)


def test_whole_workouts_go_first():
    room = MAX_CHARACTERS - len(write([Section("A", ["a"]), Section("B", [""])], AGE))
    fits = write([Section("A", ["a"]), Section("B", ["b" * room])], AGE)
    assert len(fits) == MAX_CHARACTERS and "more workout" not in fits
    cut = write([Section("A", ["a"]), Section("B", ["b" * (room + 1)]), Section("C", ["c"])], AGE)
    assert "bb" not in cut and "2 more workouts" in cut and "B, C" in cut
    assert len(cut) <= MAX_CHARACTERS


def test_one_workout_left_out_is_written_in_the_singular():
    text = write([Section("A", ["a"]), Section("B", ["b" * MAX_CHARACTERS])], AGE)
    assert "1 more workout doesn't fit in this answer. Ask for it by ID: B." in text


def test_then_the_ends_of_tables():
    table = Table(("Step", "Text"), [(str(n), "x" * 50) for n in range(2000)])
    text = write([Section("A", ["Head", table, "After"])], AGE)
    shown = text.count("x" * 50)
    assert len(text) <= MAX_CHARACTERS < len(text) + 60
    assert f"… {2000 - shown} more rows. get_workout_series" in text and "After" in text


def test_one_missing_row_is_written_in_the_singular():
    table = Table(("T",), [("x" * 100,)] * 300)

    def answer(padding):
        return write([Section("A", [table, "p" * padding])], AGE)

    # The padding makes the answer a few characters too long, so one row has to go.
    padding = next(n for n in range(MAX_CHARACTERS) if "more row" in answer(n))
    assert "… 1 more row. get_workout_series" in answer(padding)


def test_both_notes_appear_when_the_remaining_section_is_still_too_long():
    table = Table(("Step", "Text"), [(str(n), "x" * 50) for n in range(2000)])
    text = write([Section("A", [table]), Section("B", ["b"])], AGE)
    assert "… " in text and "more rows" in text
    big = write([Section("A", [table]), Section("B", [table])], AGE)
    assert "1 more workout doesn't fit" in big and "more rows" in big and len(big) <= MAX_CHARACTERS


def test_the_longest_table_is_cut_first():
    short = Table(("S",), [("s",)] * 5, "Short")
    long = Table(("L",), [("l" * 100,)] * 1000, "Long")
    text = write([Section("A", [short, long])], AGE)
    assert text.count("\ns") == 5 and "more rows" in text


WORKOUTS, NUTRITION, STRENGTH = "2026-01-05", "2026-01-04", "2026-01-03"


@pytest.mark.parametrize(("age", "line"), [
    (DataAge(WORKOUTS, NUTRITION, STRENGTH),
     "workouts Mon 5 Jan 2026, nutrition Sun 4 Jan 2026, strength sessions Sat 3 Jan 2026."),
    (DataAge(WORKOUTS, NUTRITION, None),
     "workouts Mon 5 Jan 2026, nutrition Sun 4 Jan 2026, no strength sessions yet."),
    (DataAge(WORKOUTS, None, STRENGTH),
     "workouts Mon 5 Jan 2026, strength sessions Sat 3 Jan 2026, no nutrition data yet."),
    (DataAge(None, NUTRITION, STRENGTH),
     "nutrition Sun 4 Jan 2026, strength sessions Sat 3 Jan 2026, no workouts yet."),
    (DataAge(WORKOUTS, None, None), "workouts Mon 5 Jan 2026, no nutrition data yet, no strength sessions yet."),
    (DataAge(None, NUTRITION, None), "nutrition Sun 4 Jan 2026, no workouts yet, no strength sessions yet."),
    (DataAge(None, None, STRENGTH), "strength sessions Sat 3 Jan 2026, no workouts yet, no nutrition data yet."),
    (DataAge(None, None, None), None),
])
def test_the_last_line_names_every_kind(age, line):
    line = "No data has arrived yet." if line is None else f"Data has arrived up to: {line}"
    assert data_age_line(age) == line
    assert write([], age) == line
    assert write([Section("A", ["Text"])], age) == f"Text\n\n{line}"


def test_how_current_the_data_is(tmp_path):
    """The workout that started last can have an earlier local day. The nutrition day is the last one any export has."""
    late = simple_document("LATE", start="2026-01-04T23:00:00-10:00")
    early = simple_document("EARLY", start="2026-01-05T01:00:00+01:00")
    export = export_file([quick_day("2026-01-03", 2000), quick_day("2026-01-06")],
                         sessions=[strength_set("2026-01-02"), strength_set("2026-01-01")])
    assert data_age(connect(tmp_path, late, early, export)) == DataAge("2026-01-04", "2026-01-06", "2026-01-02")
    assert data_age(connect(tmp_path)) == DataAge(None, None, None)


def test_the_notes_of_another_tool():
    notes = Notes(sections=lambda names: f"Left out: {', '.join(names)}.", rows=lambda count: f"{count} rows cut.")
    table = Table(("Step", "Text"), [(str(n), "x" * 50) for n in range(2000)])
    text = write([Section("A", [table]), Section("B", [table])], AGE, notes)
    assert len(text) <= MAX_CHARACTERS
    assert "Left out: B." in text and " rows cut.\n" in text
    assert "workout_series" not in text and "by ID" not in text
