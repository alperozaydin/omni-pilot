"""How answers are put together: tables, the size limit and the age of the data."""
import pytest

from omni_pilot_cloud.server.answer import MAX_CHARACTERS, ReadableError, Section, Table, write


def test_table():
    rows = [("1", "under 120", None), ("2", None, None)]
    table = Table(("Zone", "bpm", "Power"), rows, "Zones", frozenset({"Power"}))
    assert write([Section("A", ["Head", table])], "2026-01-05") == (
        "Head\n\nZones\nZone | bpm\n1    | under 120\n2    | –\n\nWorkouts have arrived up to Mon 5 Jan 2026.")


def test_an_optional_column_stays_when_a_row_has_a_value():
    table = Table(("A", "B"), [("1", None), ("2", "x")], optional=frozenset({"B"}))
    assert "A | B\n1 | –\n2 | x" in write([Section("A", [table])], "2026-01-05")


def test_a_title_may_have_several_lines_and_no_line_ends_in_a_space():
    table = Table(("A", "Long column"), [("1", "")], "First\nSecond")
    text = write([Section("A", [table])], "2026-01-05")
    assert text.startswith("First\nSecond\nA | Long column\n1 |")
    assert all(line == line.rstrip() for line in text.split("\n"))


def test_a_readable_error_can_say_how_current_the_data_is():
    assert str(ReadableError("No.")) == "No."
    assert str(ReadableError("No.", data_until="2026-01-05")) == "No.\nWorkouts have arrived up to Mon 5 Jan 2026."


def test_a_readable_error_keeps_its_reason_and_is_no_ingest_error():
    from omni_pilot_cloud.errors import IngestError
    error = ReadableError("No.", reason="unknown_type")
    assert error.reason == "unknown_type" and ReadableError("No.").reason is None
    assert not isinstance(error, IngestError)


def test_whole_workouts_go_first():
    room = MAX_CHARACTERS - len(write([Section("A", ["a"]), Section("B", [""])], "2026-01-05"))
    fits = write([Section("A", ["a"]), Section("B", ["b" * room])], "2026-01-05")
    assert len(fits) == MAX_CHARACTERS and "more workout" not in fits
    cut = write([Section("A", ["a"]), Section("B", ["b" * (room + 1)]), Section("C", ["c"])], "2026-01-05")
    assert "bb" not in cut and "2 more workouts" in cut and "B, C" in cut
    assert len(cut) <= MAX_CHARACTERS


def test_one_workout_left_out_is_written_in_the_singular():
    text = write([Section("A", ["a"]), Section("B", ["b" * MAX_CHARACTERS])], "2026-01-05")
    assert "1 more workout doesn't fit in this answer. Ask for it by ID: B." in text


def test_then_the_ends_of_tables():
    table = Table(("Step", "Text"), [(str(n), "x" * 50) for n in range(2000)])
    text = write([Section("A", ["Head", table, "After"])], "2026-01-05")
    shown = text.count("x" * 50)
    assert len(text) <= MAX_CHARACTERS < len(text) + 60
    assert f"… {2000 - shown} more rows. get_workout_series" in text and "After" in text


def test_one_missing_row_is_written_in_the_singular():
    table = Table(("T",), [("x" * 100,)] * 300)

    def answer(padding):
        return write([Section("A", [table, "p" * padding])], "2026-01-05")

    # The padding makes the answer a few characters too long, so one row has to go.
    padding = next(n for n in range(MAX_CHARACTERS) if "more row" in answer(n))
    assert "… 1 more row. get_workout_series" in answer(padding)


def test_both_notes_appear_when_the_remaining_section_is_still_too_long():
    table = Table(("Step", "Text"), [(str(n), "x" * 50) for n in range(2000)])
    text = write([Section("A", [table]), Section("B", ["b"])], "2026-01-05")
    assert "… " in text and "more rows" in text
    big = write([Section("A", [table]), Section("B", [table])], "2026-01-05")
    assert "1 more workout doesn't fit" in big and "more rows" in big and len(big) <= MAX_CHARACTERS


def test_the_longest_table_is_cut_first():
    short = Table(("S",), [("s",)] * 5, "Short")
    long = Table(("L",), [("l" * 100,)] * 1000, "Long")
    text = write([Section("A", [short, long])], "2026-01-05")
    assert text.count("\ns") == 5 and "more rows" in text


@pytest.mark.parametrize("data_until", ["2026-01-05"])
def test_the_last_line_is_always_there(data_until):
    assert write([], data_until).endswith("Workouts have arrived up to Mon 5 Jan 2026.")
