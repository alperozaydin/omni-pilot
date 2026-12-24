"""curves: rows, pauses and the averages and amounts per row."""
import pytest

from omni_pilot_cloud.server.curves import (
    Sample,
    active_seconds,
    amounts,
    means,
    pauses,
    row_length,
    rows,
    samples,
)


@pytest.mark.parametrize(("seconds", "length"), [
    (1200, 10), (1201, 15), (2460, 30), (3600, 30), (3601, 60), (216000, 1800), (900000, 1800), (5, 10)])
def test_row_length(seconds, length):
    assert row_length(seconds) == length


def test_a_part_never_has_more_than_120_rows():
    for seconds in (1200.0000001, 3600.4, 7199.9, 216000.0):
        assert len(rows(0, seconds, row_length(seconds))) <= 120


def test_the_last_row_may_be_shorter():
    assert rows(5, 30, 10) == [(5, 15), (15, 25), (25, 30)]
    assert rows(0, 0, 10) == []


def test_pauses_are_joined_and_an_open_one_runs_to_the_end():
    events = [{"type": kind, "t": t} for kind, t in [
        ("pause", 2400), ("resume", 160), ("pause", 100), ("motionPaused", 150), ("lap", 5), ("motionResumed", 200)]]
    assert pauses(events, 2460) == [(100, 200), (2400, 2460)]
    assert active_seconds((90, 210), [(100, 200)]) == 20


def test_odd_events_are_ignored():
    events = [{"type": "pause", "t": "NaN"}, "x", {"type": "resume", "t": 5}, {"type": "pause"}]
    assert pauses(events, 100) == []


def test_an_amount_across_an_edge_is_divided_by_time():
    parts = [Sample(-5, 10, 40), Sample(25, 10, 100), Sample(70, 0, 7)]
    assert amounts(parts, [(0, 30), (30, 60), (60, 90), (90, 120)]) == [70, 50, 7, None]


def test_means():
    assert means([Sample(-1, 0, 900), Sample(0, 0, 100), Sample(29, 0, 120), Sample(30, 0, 200)],
                 [(0, 30), (30, 60), (60, 90)]) == [110, 200, None]


def test_columns_are_found_by_name_and_odd_rows_skipped():
    series = {"fields": ["value", "t"], "data": [[150, 5], ["NaN", 6], [150], "x", [None, 7], [151, 8]]}
    assert samples(series) == [Sample(5, 0, 150), Sample(8, 0, 151)]


def test_a_duration_column_is_read_and_a_negative_duration_skipped():
    series = {"fields": ["t", "duration", "value"], "data": [[0, 2.5, 10], [5, -1, 10], [6, "Infinity", 10]]}
    assert samples(series) == [Sample(0, 2.5, 10)]


@pytest.mark.parametrize("series", [{}, {"fields": ["t"], "data": [[1]]}, {"fields": ["t", "value"], "data": 5}])
def test_a_series_without_usable_columns_has_no_samples(series):
    assert samples(series) == []


def test_many_samples_and_rows_are_fast():
    parts = [Sample(second / 2, 0.5, 1) for second in range(20000)]
    spans = rows(0, 10000, 10)
    assert len(means(parts, spans)) == len(amounts(parts, spans)) == 1000


def test_an_amount_is_spread_over_its_active_time_only():
    rows_ = [(0, 30), (30, 60), (60, 90)]
    pause = [(20.5, 40.25)]
    # 100 over 0..60 has 40.25 s of active time; rows hold 20.5 and 19.75 s of it
    parts = [Sample(0, 60, 100)]
    first, second, third = amounts(parts, rows_, pause)
    assert first == pytest.approx(100 * 20.5 / 40.25)
    assert second == pytest.approx(100 * 19.75 / 40.25)
    assert third is None
    assert first + second == pytest.approx(100)


def test_a_sample_over_a_whole_pause_loses_nothing():
    got = amounts([Sample(0, 100, 80)], [(0, 40), (40, 70), (70, 100)], [(40, 70)])
    assert got == [pytest.approx(80 * 40 / 70), None, pytest.approx(80 * 30 / 70)]  # 70 active seconds


def test_samples_inside_a_pause_count_nowhere():
    parts = [Sample(45, 10, 99), Sample(50, 0, 99), Sample(10, 0, 5)]
    assert amounts(parts, [(0, 40), (40, 70)], [(40, 70)]) == [5, None]


def test_pauses_with_many_samples_are_fast():
    spans = [(second * 10 + 2.5, second * 10 + 7.5) for second in range(150)]
    parts = [Sample(second * 2.5, 2.5, 1) for second in range(4000)]
    assert len(amounts(parts, rows(0, 10000, 10), spans)) == 1000
