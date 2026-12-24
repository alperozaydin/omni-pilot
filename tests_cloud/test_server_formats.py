"""Numbers, times, dates and type names as the answers write them."""
import pytest

from omni_pilot_cloud.server.formats import (
    clock,
    day,
    decimal,
    effort,
    kg,
    km,
    load,
    month,
    one_line,
    pace,
    signed,
    time_of_day,
    type_name,
    whole,
    with_target,
)


@pytest.mark.parametrize(("text", "expected"), [
    (clock(240), "4:00"), (clock(59.6), "1:00"), (clock(3599.6), "1:00:00"), (clock(3723), "1:02:03"),
    (clock(0), "0:00"),
    (whole(149.6), "150"), (km(7000), "7.00 km"), (km(250), "0.25 km"), (day("2026-01-05"), "Mon 5 Jan 2026"),
    (pace(2400, 7000), "5:43 /km"), (pace(359.7, 1000), "6:00 /km"), (pace(600, 500, swim=True), "2:00 /100 m"),
    (pace(600, 0), None), (pace(None, 1000), None), (clock(None), None),
    (type_name("traditionalStrengthTraining"), "Traditional strength training"), (type_name(None), "Unknown type"),
    (time_of_day("2026-01-05T07:05:59.9+01:00"), "07:05"),
    (effort(7), "7"), (effort(5.5), "5.5"), (effort(6.96), "7"), (effort(6, is_estimate=True), "6 (est.)"),
    (effort(0), "0"), (effort(None), None),
    (decimal(42), "42.0"), (decimal(41.25), "41.3"), (decimal(None), None),
    (kg(80.4), "80.4 kg"), (kg(80), "80.0 kg"), (kg(80.25), "80.3 kg"), (kg(None), None),
    (month("2026-01-05"), "Jan 2026"),
    (with_target(2049.5, 2200.4), "2050 (2200)"), (with_target(2050, None), "2050"), (with_target(0, 2200), "0 (2200)"),
    (with_target(None, 2200), None),
])
def test_formats(text, expected):
    assert text == expected


def test_a_missing_value_is_none_and_a_real_zero_is_shown():
    assert whole(None) is None and km(None) is None and day(None) is None
    assert whole(0) == "0" and km(0) == "0.00 km"


def test_halves_round_up():
    assert whole(0.5) == "1" and clock(0.5) == "0:01"


def test_day_names_are_english_whatever_the_locale():
    assert day("2026-03-01") == "Sun 1 Mar 2026"
    assert day("2025-12-09") == "Tue 9 Dec 2025"


@pytest.mark.parametrize(("text", "expected"), [
    ("Test Soup", "Test Soup"), ("Test\nSoup | hot", "Test Soup hot"), (" a \r\n\t b\u2028c||d ", "a b c d"),
    ("x" * 100, "x" * 100), ("x" * 101, "x" * 99 + "…"), ("|", ""),
])
def test_one_line(text, expected):
    assert one_line(text) == expected


def test_type_names():
    assert type_name("running") == "Running"
    assert type_name("") == "Unknown type"
    assert len(type_name("x" * 200)) == 60


@pytest.mark.parametrize(("value", "text"), [
    (20, "20"), (22.5, "22.5"), (1.255, "1.26"), (100, "100"), (0, "0"), (22.499, "22.5"), (1234567.25, "1234567.25")])
def test_load(value, text):
    assert load(value) == text


@pytest.mark.parametrize(("value", "text"), [(2.5, "+2.5"), (-2, "−2"), (0, "+0"), (-0.255, "−0.26")])
def test_signed(value, text):
    assert signed(value, load) == text
