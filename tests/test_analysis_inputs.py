"""The analysis has to load on the MCP server, whose package has none of the app's dependencies."""
import ast
import subprocess
import sys
from pathlib import Path

import pytest

from omni_pilot import analysis_inputs, config, custom_foods, enricher, parser, reporter

SRC = Path(__file__).parent.parent / "src"
ANALYSIS = ("analysis_inputs", "analyzer", "matcher")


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


@pytest.mark.parametrize("module", ANALYSIS)
def test_no_import_is_hidden_in_a_function(module):
    """Such an import would only fail while the server answers a question."""
    imported: set[str] = set()
    for node in ast.walk(ast.parse((SRC / "omni_pilot" / f"{module}.py").read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            imported |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add("." * node.level + (node.module or ""))
    ours = {f"omni_pilot.{name}" for name in ANALYSIS}
    assert {name for name in imported - ours if name.partition(".")[0] not in sys.stdlib_module_names} == set()


@pytest.mark.parametrize(("module", "name"), [
    (enricher, "EnrichmentResult"),
    (enricher, "LowConfidenceMatch"),
    (enricher, "RecipePart"),
    (enricher, "CustomFoodMatch"),
    (enricher, "UsdaFood"),
    (enricher, "custom_food_match"),
    (enricher, "RETINOL_KEY"),
    (parser, "LastDayCheck"),
    (config, "get_nutrient_target"),
    (custom_foods, "recipe_macros"),
    (reporter, "NUTRIENT_CATEGORIES"),
    (config, "UL_APPLIES_TO"),
])
def test_moved_names_stay_available_in_their_old_module(module, name):
    assert getattr(module, name) is getattr(analysis_inputs, name)
