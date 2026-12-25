"""The analysis has to load on the MCP server, whose package has none of the app's dependencies."""
import subprocess
import sys
from pathlib import Path

import pytest

from omni_pilot import analysis_inputs, config, custom_foods, enricher, parser

SRC = Path(__file__).parent.parent / "src"


def _import_without_packages(modules: str) -> subprocess.CompletedProcess:
    """Import modules in a fresh Python that has only the standard library and our own code."""
    code = f"import sys; sys.path.insert(0, sys.argv[1]); import {modules}"
    return subprocess.run([sys.executable, "-I", "-S", "-c", code, str(SRC)], capture_output=True, text=True)


def test_the_analysis_loads_without_any_installed_package():
    run = _import_without_packages("omni_pilot.analysis_inputs, omni_pilot.analyzer, omni_pilot.matcher")
    assert run.returncode == 0, run.stderr


def test_the_check_notices_an_installed_package():
    run = _import_without_packages("omni_pilot.config")
    assert "No module named 'yaml'" in run.stderr


@pytest.mark.parametrize(("module", "name"), [
    (enricher, "EnrichmentResult"),
    (enricher, "LowConfidenceMatch"),
    (enricher, "RecipePart"),
    (enricher, "CustomFoodMatch"),
    (enricher, "RETINOL_KEY"),
    (parser, "LastDayCheck"),
    (config, "get_nutrient_target"),
    (custom_foods, "recipe_macros"),
])
def test_moved_names_stay_available_in_their_old_module(module, name):
    assert getattr(module, name) is getattr(analysis_inputs, name)
