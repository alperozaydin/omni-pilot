"""list_workouts: the period, the pages and the table."""
import re
from datetime import date, datetime, timedelta

import pytest

from omni_pilot_cloud.server.answer import MAX_ROWS, ReadableError
from omni_pilot_cloud.server.list_workouts import list_workouts
from omni_pilot_cloud.server.periods import period, today_in_berlin
from omni_pilot_cloud.server.workouts import in_period
from tests_cloud.helpers import (
    connect,
    dive,
    export_file,
    heart_rate_zones,
    lift,
    quick_day,
    sample_run,
    simple_document,
    strength_set,
    triathlon,
)

TODAY = date(2026, 1, 5)
LITTLE_COVERED = "* Heart rate zones cover less than 90% of this workout, so the real Zone 3+ Time may be longer."
_NOTE = re.compile(r"call again with start_date=(\S+), end_date=(\S+?)(?:, type=(.+?))?, cursor=(\S+)$", re.MULTILINE)


def many(count, ties=(), kind="running"):
    """`count` runs, 10 hours apart, newest W-00. Each ID in `ties` gets the start of the workout before it."""
    newest = datetime.fromisoformat("2026-01-05T07:00:00+01:00")
    documents, offset = [], 0
    for number in range(count):
        offset += 0 if number == 0 or number in ties else 1
        start = (newest - timedelta(hours=10 * offset)).isoformat()
        documents.append(simple_document(f"W-{number:02d}", start=start, activityType=kind, durationSeconds=600))
    return documents


def ids(answer):
    return re.findall(r"\| (W-\d+)$", answer, flags=re.MULTILINE)


def call(connection, **parameters):
    return list_workouts(connection, TODAY, **parameters)


def next_call(answer):
    start, end, kind, cursor = _NOTE.search(answer).groups()
    parameters = {"start_date": start, "end_date": end, "cursor": cursor}
    return parameters if kind is None else {**parameters, "type": kind}


@pytest.mark.parametrize(("start", "end", "expected"), [
    (None, None, ("2025-12-09", "2026-01-05")), ("2026-01-01", None, ("2026-01-01", "2026-01-05")),
    (None, "2025-12-28", ("2025-12-01", "2025-12-28")), ("2025-12-28", "2025-12-28", ("2025-12-28", "2025-12-28")),
    (None, "0001-01-05", ("0001-01-01", "0001-01-05")),
])
def test_periods(start, end, expected):
    assert tuple(day.isoformat() for day in period(start, end, TODAY)) == expected


@pytest.mark.parametrize(("now", "expected"), [
    ("2026-01-05T22:59:00+00:00", "2026-01-05"), ("2026-01-05T23:00:00+00:00", "2026-01-06"),
    ("2026-07-05T22:00:00+00:00", "2026-07-06"),
])
def test_today_is_the_day_in_berlin(now, expected):
    assert today_in_berlin(datetime.fromisoformat(now)).isoformat() == expected


@pytest.mark.parametrize(("parameters", "message"), [
    ({"start_date": "2026-01-06", "end_date": "2026-01-05"}, "start_date 2026-01-06.*end_date 2026-01-05"),
    ({"start_date": "2027-01-01"}, "^start_date 2027-01-01 is in the future. Use an earlier day.$"),
    ({"end_date": "yesterday"}, "end_date has to be a day"),
    ({"cursor": "2"}, "cursor"),
    ({"cursor": "2026-01-05T06:00:00Z/"}, "cursor"),
    ({"cursor": "2026-01-05/W-00"}, "cursor"),
    ({"type": "swimming"}, "No workout has the type swimming"),
])
def test_wrong_input_is_a_readable_error(tmp_path, parameters, message):
    with pytest.raises(ReadableError, match=message):
        call(connect(tmp_path, *many(3)), **parameters)


def test_pages_have_every_workout_once(tmp_path):
    documents = many(62, ties={50})
    first = call(connect(tmp_path, *documents), type="running")
    lines = first.split("\n")
    assert lines[0] == "62 workouts from Tue 9 Dec 2025 to Mon 5 Jan 2026, newest first. This page: 1 to 50."
    assert len(ids(first)) == MAX_ROWS
    assert "12 more. For the rest, call again with start_date=2025-12-09, end_date=2026-01-05, type=Running, cursor=" \
        in first
    assert first.endswith("Data has arrived up to: workouts Mon 5 Jan 2026, no nutrition data yet, "
                          "no strength sessions yet.")

    (tmp_path / "later").mkdir()
    second = call(connect(tmp_path / "later", *documents), **next_call(first))
    assert second.split("\n")[0] == (
        "62 workouts from Tue 9 Dec 2025 to Mon 5 Jan 2026, newest first. This page: 51 to 62.")
    assert "more." not in second
    assert sorted(ids(first) + ids(second)) == sorted(document["workout"]["id"] for document in documents)


def test_a_workout_that_arrives_in_between_shifts_nothing(tmp_path):
    documents = many(62)
    first = call(connect(tmp_path, *documents))
    newer = simple_document("NEW-1", start="2026-01-05T08:00:00+01:00", activityType="running")
    (tmp_path / "later").mkdir()
    second = call(connect(tmp_path / "later", *documents, newer), **next_call(first))
    assert ids(second) == [f"W-{number:02d}" for number in range(50, 62)]
    assert "This page: 52 to 63." in second


def test_fifty_fit_on_one_page(tmp_path):
    answer = call(connect(tmp_path, *many(50)))
    assert len(ids(answer)) == 50
    assert "more" not in answer and "cursor" not in answer
    (tmp_path / "more").mkdir()
    answer = call(connect(tmp_path / "more", *many(51)))
    assert len(ids(answer)) == 50
    assert "\n1 more. For the rest, call again with" in answer


def test_a_cursor_after_the_last_workout_is_a_readable_error(tmp_path):
    connection = connect(tmp_path, *many(3))
    last = in_period(connection, "2025-12-09", "2026-01-05", None)[-1]
    with pytest.raises(ReadableError, match="No workout of this period comes after the cursor"):
        call(connection, cursor=f"{last.start_utc}/{last.workout_id}")


def test_a_workout_dated_tomorrow_is_in_the_default_period(tmp_path):
    answer = call(connect(tmp_path, simple_document("W-00", start="2026-01-06T07:00:00+13:00")))
    assert ids(answer) == ["W-00"]
    assert "1 workout from Wed 10 Dec 2025 to Tue 6 Jan 2026, newest first. This page: 1 to 1." in answer


def test_the_date_is_the_local_day(tmp_path):
    connection = connect(tmp_path, simple_document("W-00", start="2026-01-02T23:30:00-05:00"))
    assert ids(call(connection, start_date="2026-01-02", end_date="2026-01-02")) == ["W-00"]
    with pytest.raises(ReadableError, match="No workout from Sat 3 Jan 2026 to Sat 3 Jan 2026"):
        call(connection, start_date="2026-01-03", end_date="2026-01-03")


def test_no_workouts_in_the_period(tmp_path):
    connection = connect(tmp_path, *many(3), simple_document("CLIMB", start="2025-12-01T07:00:00+01:00",
                                                              activityType="climbing"))
    with pytest.raises(ReadableError) as error:
        call(connection, type="climbing")
    assert str(error.value) == ("No workout of the type Climbing from Tue 9 Dec 2025 to Mon 5 Jan 2026.\n"
                                "Data has arrived up to: workouts Mon 5 Jan 2026, no nutrition data yet, "
                                "no strength sessions yet.")


def test_the_longest_page_fits(tmp_path):
    long_type = "t" * 300
    documents = [
        {**simple_document(f"{number:03d}-" + "x" * 195, start=f"2026-01-05T{number % 24:02d}:00:00+01:00",
                           activityType=long_type, durationSeconds=3600), "zones": heart_rate_zones(20, 0, 0)}
        for number in range(60)
    ]
    answer = call(connect(tmp_path, *documents))
    assert len(answer) <= 40_000 and LITTLE_COVERED in answer
    assert len(re.findall(r"^\S+ \d+ \w+ 2026 \|", answer, flags=re.MULTILINE)) == 50
    assert "10 more." in answer


def test_the_table_of_a_run(tmp_path):
    run = sample_run()
    answer = call(connect(tmp_path, run, simple_document("CLIMB", start="2026-01-04T10:00:00+01:00",
                                                         activityType="climbing")))
    assert answer == """\
2 workouts from Tue 9 Dec 2025 to Mon 5 Jan 2026, newest first. This page: 1 to 2.
Date           | Start | Type              | Duration | Avg HR | Zone 3+ | Effort | Distance | ID
Mon 5 Jan 2026 | 07:00 | Running (2 steps) | 40:00    | 150    | 21:30   | 7      | 7.00 km  | TEST-1
Sun 4 Jan 2026 | 10:00 | Climbing          | –        | –      | –       | –      | –        | CLIMB

Data has arrived up to: workouts Mon 5 Jan 2026, no nutrition data yet, no strength sessions yet."""


def test_effort_estimates_are_marked(tmp_path):
    document = simple_document("W-00", effort={"estimated": 5.5})
    document["zones"] = heart_rate_zones(100, 100, 100)
    assert "5.5 (est.)" in call(connect(tmp_path, document))


def test_a_zone_3_time_that_zones_cover_only_in_part_is_marked(tmp_path):
    enough = dive("ENOUGH", 2430, 0, 0, start="2026-01-04T07:00:00+01:00")
    assert call(connect(tmp_path, dive(), enough)) == f"""\
2 workouts from Tue 9 Dec 2025 to Mon 5 Jan 2026, newest first. This page: 1 to 2.
Date           | Start | Type              | Duration | Avg HR | Zone 3+ | Effort | Distance | ID
Mon 5 Jan 2026 | 07:00 | Underwater diving | 45:00    | 95     | 0:00*   | –      | –        | DIVE
Sun 4 Jan 2026 | 07:00 | Underwater diving | 45:00    | 95     | 0:00    | –      | –        | ENOUGH

{LITTLE_COVERED}

Data has arrived up to: workouts Mon 5 Jan 2026, no nutrition data yet, no strength sessions yet."""


@pytest.mark.parametrize("document", [
    dive("W-00", 2430), dive("W-00", 20, 0, 0, durationSeconds=None), dive("W-00", 0, 0, 0), dive("W-00", 20, 0, None),
], ids=["90 percent", "active time unknown", "zones without time", "a high zone without a figure"])
def test_no_mark_without_a_figure_that_is_too_low(tmp_path, document):
    assert "*" not in call(connect(tmp_path, document))


def test_the_mark_is_explained_only_on_the_page_that_has_it(tmp_path):
    documents = [*many(50), dive("W-50", start="2025-12-10T07:00:00+01:00")]
    connection = connect(tmp_path, *documents)
    first = call(connection)
    assert "*" not in first
    second = call(connection, **next_call(first))
    assert "| 0:00*" in second and second.count(LITTLE_COVERED) == 1


def test_a_multisport_workout_has_no_distance(tmp_path):
    answer = call(connect(tmp_path, triathlon()))
    assert "| Swim bike run (4 steps) | 1:22:00  | 152    | –       | –      | –        | TRI\n" in answer


def rows(answer):
    """The rows of the table as {column: cell}, by ID."""
    lines = answer.split("\n\n")[0].split("\n")[1:]
    names, *found = ([cell.strip() for cell in line.split(" | ")] for line in lines)
    return {row[-1]: dict(zip(names, row, strict=True)) for row in found}


def lift_on(day, **options):
    return lift(f"LIFT-{day}", f"2026-01-{day:02d}T09:00:00+01:00", **options)


def session(day, duration=3000, name="Lower A", **options):
    return strength_set(f"2026-01-{day:02d}", duration=duration, workout=f"Test Program ({name})", **options)


def test_strength_entries_show_their_sessions_and_notes(tmp_path):
    exports = [
        export_file(sessions=[session(1), session(2, 1800), session(2, 1200, "Upper | A"), session(4)]),
        export_file([quick_day("2026-01-05")], sessions=[strength_set("2026-01-04")]),
    ]
    connection = connect(tmp_path, *(lift_on(day) for day in (1, 2, 3, 5, 6)), lift_on(4, seconds=1000), *exports)
    found = {name: (row["Type"], row["Note"]) for name, row in rows(
        list_workouts(connection, date(2026, 1, 6))).items()}
    plain = "Traditional strength training"
    assert found == {
        "LIFT-6": (plain, "no export yet"), "LIFT-5": (plain, "no strength data yet"), "LIFT-4": (plain, "not linked"),
        "LIFT-3": (plain, "not logged in MacroFactor"), "LIFT-2": ("Strength training: Lower A + Upper A", "–"),
        "LIFT-1": ("Strength training: Lower A", "–")}


@pytest.mark.parametrize("durations", [(3000, 2990), (None,)], ids=["ambiguous", "no duration"])
def test_every_reason_of_an_unlinked_session_is_one_note(tmp_path, durations):
    export = export_file(sessions=[session(5, duration) for duration in durations])
    assert rows(call(connect(tmp_path, lift_on(5), export)))["LIFT-5"]["Note"] == "not linked"


def test_a_page_without_strength_has_no_note_column(tmp_path):
    export = export_file(sessions=[session(5)])
    assert "Note" not in call(connect(tmp_path, sample_run()))
    assert "Note" not in call(connect(tmp_path, sample_run(), lift_on(5), export))
    with_a_note = call(connect(tmp_path, lift_on(4), sample_run(), export))
    assert list(rows(with_a_note)["LIFT-4"])[-2:] == ["Note", "ID"]


def pair(day="2026-01-05", first="A", second="B"):
    """20 minutes at 120 bpm and 40 minutes at 135 bpm, for one session of an hour."""
    return (
        lift(first, f"{day}T09:00:00+01:00", 1200, statistics={"heartRate": {"average": 120}}, effort={"rated": 6}),
        {**lift(second, f"{day}T09:30:00+01:00", 2400, statistics={"heartRate": {"average": 135}}),
         "zones": heart_rate_zones(100, 100, 100)},
    )


def test_two_workouts_of_one_session_are_one_row(tmp_path):
    answer = call(connect(tmp_path, *pair(), export_file(sessions=[session(5, 3600)])))
    assert answer.startswith("1 workout from ") and "This page: 1 to 1." in answer
    assert rows(answer) == {"A": {
        "Date": "Mon 5 Jan 2026", "Start": "09:00", "Type": "Strength training: Lower A", "Duration": "1:00:00",
        "Avg HR": "130", "Zone 3+": "16:40*", "Effort": "6 / 7", "Distance": "–", "ID": "A"}}
    assert LITTLE_COVERED in answer


def test_pages_have_every_entry_once(tmp_path):
    """50 runs and an entry of two workouts, which lie on both sides of the 50th place."""
    runs = many(51)
    [between] = [run for run in runs if run["workout"]["id"] == "W-49"]
    runs.remove(between)
    oldest = next(run for run in runs if run["workout"]["id"] == "W-50")
    middle = datetime.fromisoformat(oldest["workout"]["start"])
    day = middle.date().isoformat()
    both = pair(day)
    connection = connect(tmp_path, *runs, *both, export_file(sessions=[
        strength_set(day, duration=3600)]))
    first = call(connection)
    second = call(connection, **next_call(first))
    assert first.startswith("51 workouts from ") and "This page: 1 to 50." in first and "\n1 more." in first
    assert "This page: 51 to 51." in second
    listed = [*rows(first), *rows(second)]
    assert sorted(listed) == sorted(["A", *(run["workout"]["id"] for run in runs)])


def test_an_entry_is_in_the_place_of_its_first_workout(tmp_path):
    """The run started between the two workouts of the entry."""
    run = sample_run()
    run["workout"].update(start="2026-01-05T09:25:00+01:00", end="2026-01-05T09:28:00+01:00")
    answer = call(connect(tmp_path, *pair(), run, export_file(sessions=[session(5, 3600)])))
    assert list(rows(answer)) == ["TEST-1", "A"]


def test_a_type_of_only_one_of_the_two_shows_the_whole_entry(tmp_path):
    first, second = pair()
    second["workout"]["activityType"] = "functionalStrengthTraining"
    connection = connect(tmp_path, first, second, export_file(sessions=[session(5, 3600)]))
    assert rows(call(connection, type="functional strength training")) == rows(call(connection))


def test_a_session_without_a_workout_is_not_listed(tmp_path):
    answer = call(connect(tmp_path, lift_on(5), export_file(sessions=[session(5), session(3)])))
    assert answer.startswith("1 workout from ") and list(rows(answer)) == ["LIFT-5"] and "3 Jan" not in answer
