"""The rules for shown figures. The tests of get_micronutrients have the amounts, shares and statuses."""
from __future__ import annotations

import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from omni_pilot_cloud.micronutrients import analyze_periods
from omni_pilot_cloud.shown_figures import not_counted
from tests_cloud.helpers import connect, export_file, food, food_files

ROOT = Path(__file__).parents[1]


def test_foods_that_were_not_counted(tmp_path):
    files = food_files({
        "Test Bread": {"nutrients": {"iron_mg": 1}}, "Test Shake": {"text": "shake", "not_found": True},
        "Test Bun": {"text": "bun"}, "Water": {"text": "skip"}})  # the cookie has no text yet
    grams = {"Test Bread": 50, "Test Shake": 25, "Test Cookie": 15, "Test Bun": 10, "Water": 300}
    log = [food("2026-01-05", name, grams=weight) for name, weight in grams.items()]
    found = analyze_periods(connect(tmp_path, export_file(foods=log), food=files), date(2026, 1, 5))
    assert not_counted(found.periods[0].result["coverage"]) == (
        [("Test Bun", "lookup failed"), ("Test Cookie", "not translated"), ("Test Shake", "not in USDA")],
        pytest.approx(50))


def test_it_needs_neither_an_installed_package_nor_the_server():
    """Both functions have it, and the server's package has no yaml."""
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import omni_pilot_cloud.shown_figures; "
            "assert 'omni_pilot_cloud.server' not in sys.modules")
    run = subprocess.run([sys.executable, "-I", "-S", "-c", code, str(ROOT / "src")], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
