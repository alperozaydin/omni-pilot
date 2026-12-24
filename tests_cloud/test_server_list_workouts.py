"""list_workouts: the period, the pages and the table."""
import re
from datetime import date, datetime, timedelta

import pytest

from omni_pilot_cloud.server.answer import MAX_ROWS, ReadableError
from omni_pilot_cloud.server.list_workouts import list_workouts
from omni_pilot_cloud.server.periods import period, today_in_berlin
from omni_pilot_cloud.server.workouts import in_period
from tests_cloud.helpers import connect, dive, heart_rate_zones, sample_run, simple_document, triathlon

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
