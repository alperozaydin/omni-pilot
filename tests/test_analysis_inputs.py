"""The analysis has to load on the MCP server, whose package has none of the app's dependencies."""
import ast
import subprocess
import sys
from pathlib import Path

import pytest

from omni_pilot import analysis_inputs, custom_foods, enricher
from omni_pilot.analysis_inputs import get_nutrient_target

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
    (custom_foods, "recipe_macros"),
])
def test_moved_names_stay_available_in_their_old_module(module, name):
    assert getattr(module, name) is getattr(analysis_inputs, name)


class TestGetNutrientTarget:
    def test_rda_nutrient(self):
        ref_ranges = {
            "demographic": {"body_weight_kg": 75},
            "nutrients": {
                "vitamin_a_mcg": {
                    "type": "rda", "rda": 900, "ul": 3000,
                },
            },
        }
        target, ul, target_type = get_nutrient_target("vitamin_a_mcg", ref_ranges)
        assert target == 900
        assert ul == 3000
        assert target_type == "rda"

    def test_ai_nutrient(self):
        ref_ranges = {
            "demographic": {"body_weight_kg": 75},
            "nutrients": {
                "potassium_mg": {
                    "type": "ai", "ai": 3400, "ul": None,
                },
            },
        }
        target, ul, target_type = get_nutrient_target("potassium_mg", ref_ranges)
        assert target == 3400
        assert ul is None
        assert target_type == "ai"

    def test_who_per_kg_nutrient(self):
        ref_ranges = {
            "demographic": {"body_weight_kg": 75},
            "nutrients": {
                "histidine_g": {
                    "type": "who_per_kg", "safe_mg_per_kg": 12, "ul": None,
                },
            },
        }
        target, ul, target_type = get_nutrient_target("histidine_g", ref_ranges)
        # 12 mg/kg * 75 kg = 900 mg = 0.9 g
        assert target == pytest.approx(0.9)
        assert target_type == "who_per_kg"

    def test_who_per_kg_missing_body_weight(self):
        ref_ranges = {
            "demographic": {"body_weight_kg": None},
            "nutrients": {
                "histidine_g": {
                    "type": "who_per_kg", "safe_mg_per_kg": 12, "ul": None,
                },
            },
        }
        target, ul, target_type = get_nutrient_target("histidine_g", ref_ranges)
        assert target is None
