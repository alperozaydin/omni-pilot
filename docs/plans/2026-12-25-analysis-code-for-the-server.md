# Preparing the Analysis Code for the Server: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The analyzer, the matcher and a recipe's macro calculation load with the standard library alone, and the analysis result has the daily amount per food for every nutrient.

**Architecture:** The few names the analyzer takes from modules with third-party imports move to `analysis_inputs.py`, and the old modules import them back. The analyzer collects its per-food totals for all nutrients and returns them in a new field. Neither report shows it.

**Tech Stack:** Python, pytest, uv.

**Spec:** `docs/specs/2026-12-25-analysis-code-for-the-server-design.md`

## Global Constraints

- App only: no change in `src/omni_pilot_cloud/`, `infra/`, `.agents/skills/`, `pyproject.toml` or `requirements.txt`.
- `analysis_inputs.py`, `analyzer.py` and `matcher.py` import only the standard library and each other.
- Every moved name stays importable from its old module, as the same object.
- `high_sources`, all figures and both reports stay exactly as they are.
- The repo is public: only made-up data in code, tests, docs, commits and the pull request.
- No test calls USDA, Gemini or S3.
- `uv run ruff check src tests` reports nothing new. It has one finding before this change.
- Commit messages are one line. Never use bare `git stash`.

## Review Focus

1. **A food without a USDA value for a nutrient** (`None` or no key): it isn't in that nutrient's `food_amounts`, instead of standing there with 0 (Task 2).
2. **Skipped, failed, untranslated and not-in-USDA foods:** never in `food_amounts` (Task 2).
3. **A nutrient that comes only from a supplement:** `food_amounts` is empty (Task 2).
4. **Tiny amounts,** such as 0.004 mg of copper: kept and not rounded to zero (Task 2).
5. **An empty period:** `food_amounts` is empty for every nutrient, without an error (Task 2).

---

### Task 1: Move the shared names to `analysis_inputs.py`

**Files:**
- Create: `src/omni_pilot/analysis_inputs.py`, `tests/test_analysis_inputs.py`
- Modify: `src/omni_pilot/{analyzer,enricher,parser,config,custom_foods}.py`, `CLAUDE.md`

**Interfaces:**
- Produces: `omni_pilot.analysis_inputs` with `LowConfidenceMatch`, `RecipePart`, `CustomFoodMatch`, `EnrichmentResult`, `LastDayCheck`, `RETINOL_KEY`, `get_nutrient_target(nutrient_key: str, ref_ranges: dict) -> tuple[float | None, float | None, str]`, `recipe_macros(ingredients: list[tuple[float, UsdaMacros]]) -> UsdaMacros`

- [ ] **Step 1: Write the failing tests** in `tests/test_analysis_inputs.py`

```python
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
```

- [ ] **Step 2: Run them:** `uv run pytest tests/test_analysis_inputs.py -v`. Expected: collection fails, `cannot import name 'analysis_inputs'`.

- [ ] **Step 3: Create `analysis_inputs.py`** by moving the eight names with their docstrings and comments, unchanged. The module docstring says what it is for: what the analysis takes in, standard library only, because the MCP server's package has none of the app's dependencies. The only import from the app is `UsdaMacros` from `matcher.py`.

- [ ] **Step 4: Import the names back** in `enricher.py`, `parser.py`, `config.py` and `custom_foods.py`. Use the form `from omni_pilot.analysis_inputs import X as X` for a name the module doesn't use itself. `enricher.py` keeps importing `recipe_macros`. `analyzer.py` takes everything from `analysis_inputs` and `matcher`. Remove imports that are no longer used.

- [ ] **Step 5: Run all tests:** `uv run pytest -q`. Expected: all pass, with no change to an existing test.

- [ ] **Step 6: Run the skill's tool:** `PYTHONPATH=src uv run python .agents/skills/omni-pilot-custom-foods/scripts/recipe_tool.py --help`. Expected: its help text, no `ImportError`.

- [ ] **Step 7: Update `CLAUDE.md`:** add an `analysis_inputs.py` bullet under `analyzer.py` in Architecture (what it holds, standard library only and why, `test_the_analysis_loads_without_any_installed_package`), and correct the places that say `get_nutrient_target` is in `config.py` and `recipe_macros` in `custom_foods.py`.

- [ ] **Step 8: Commit:** `refactor: let the analysis load without installed packages`

---

### Task 2: Amounts per food for every nutrient

**Files:**
- Modify: `src/omni_pilot/analyzer.py`, `CLAUDE.md`
- Test: `tests/test_analyzer.py`

**Interfaces:**
- Produces: `class FoodAmount(TypedDict)` with `name: str` and `amount: float`; `NutrientResult["food_amounts"]: list[FoodAmount]`

- [ ] **Step 1: Write the failing tests** as a new class in `tests/test_analyzer.py`

```python
class TestFoodAmounts:
    REF_RANGES = {
        "demographic": {"sex": "male", "age": 40, "body_weight_kg": 80},
        "nutrients": {
            "vitamin_a_mcg": {
                "name": "Vitamin A", "unit": "mcg", "type": "rda", "rda": 850, "ul": 3000, "ul_applies_to": "retinol",
            },
            "vitamin_k_mcg": {"name": "Vitamin K", "unit": "mcg", "type": "ai", "ai": 70},
            "copper_mg": {"name": "Copper", "unit": "mg", "type": "ai", "ai": 1.0},
            "fiber_g": {"name": "Fiber", "unit": "g", "type": "ai", "ai": 30},
            "omega3_epa_dha_mg": {"name": "EPA + DHA", "unit": "mg", "type": "ai", "ai": 250},
        },
    }

    def _amounts(self, entries, profiles=None, supplements=None, **kinds) -> dict[str, list[tuple[str, float]]]:
        result = analyze(entries, enrichment(profiles, **kinds), self.REF_RANGES, supplements)
        return {
            key: [(food["name"], food["amount"]) for food in nutrient["food_amounts"]]
            for key, nutrient in result["nutrients"].items()
        }

    def test_a_nutrient_without_a_limit_has_daily_amounts_largest_first(self):
        entries = [
            food_entry("Brot", 100.0, "2026-10-01"),
            food_entry("Spinat", 100.0, "2026-10-01"),
            food_entry("Brot", 300.0, "2026-10-02"),
        ]
        amounts = self._amounts(entries, {"Brot": {"vitamin_k_mcg": 10.0}, "Spinat": {"vitamin_k_mcg": 400.0}})
        assert amounts["vitamin_k_mcg"] == [("Spinat", pytest.approx(200.0)), ("Brot", pytest.approx(20.0))]

    def test_equal_amounts_are_ordered_by_name(self):
        profiles = {"Salat": {"vitamin_k_mcg": 50.0}, "Kohl": {"vitamin_k_mcg": 50.0}}
        amounts = self._amounts([food_entry("Salat"), food_entry("Kohl")], profiles)
        assert [name for name, _ in amounts["vitamin_k_mcg"]] == ["Kohl", "Salat"]

    def test_a_custom_food_is_one_food(self):
        custom = {"Salat Caprese": {"recipe": "caprese", "macro_distance": 0.1, "parts": [
            {"share": 0.75, "fdc_id": 1, "usda_name": "Tomatoes", "per_100g": {"vitamin_k_mcg": 8.0}},
            {"share": 0.25, "fdc_id": 2, "usda_name": "Mozzarella", "per_100g": {"vitamin_k_mcg": 4.0}},
        ]}}
        amounts = self._amounts([food_entry("Salat Caprese", 400.0)], custom=custom)
        assert amounts["vitamin_k_mcg"] == [("Salat Caprese", pytest.approx(28.0))]

    def test_fiber_uses_the_logged_figure(self):
        entries = [{**food_entry("Brot", 200.0), "fiber_g": 9.0}, food_entry("Apfel", 200.0)]
        amounts = self._amounts(entries, {"Brot": {"fiber_g": 7.0}, "Apfel": {"fiber_g": 2.0}})
        assert amounts["fiber_g"] == [("Brot", pytest.approx(9.0)), ("Apfel", pytest.approx(4.0))]

    def test_a_combined_nutrient_is_summed_in_its_own_unit(self):
        amounts = self._amounts([food_entry("Lachs")], {"Lachs": {"omega3_epa_mg": 0.5, "omega3_dha_mg": 1.0}})
        assert amounts["omega3_epa_dha_mg"] == [("Lachs", pytest.approx(1500.0))]

    def test_vitamin_a_has_the_amounts_behind_its_target_and_retinol_stays_in_high_sources(self):
        entries = [food_entry("Rinderleber"), food_entry("Karotten")]
        profiles = {
            "Rinderleber": {"vitamin_a_mcg": 5000.0, "retinol_mcg": 4900.0},
            "Karotten": {"vitamin_a_mcg": 800.0, "retinol_mcg": 0.0},
        }
        result = analyze(entries, enrichment(profiles), self.REF_RANGES)
        vitamin_a = result["nutrients"]["vitamin_a_mcg"]
        assert vitamin_a["food_amounts"] == [
            {"name": "Rinderleber", "amount": pytest.approx(5000.0)},
            {"name": "Karotten", "amount": pytest.approx(800.0)},
        ]
        assert vitamin_a["high_sources"] == [{"name": "Rinderleber", "amount": pytest.approx(4900.0)}]

    def test_a_supplement_is_no_food(self):
        profiles = {"Brot": {"vitamin_k_mcg": 10.0, "copper_mg": 0.0}}
        amounts = self._amounts([food_entry("Brot")], profiles, {"vitamin_k_mcg": 100.0, "copper_mg": 2.0})
        assert amounts["vitamin_k_mcg"] == [("Brot", pytest.approx(10.0))]
        assert amounts["copper_mg"] == []

    def test_tiny_amounts_are_not_rounded_away(self):
        amounts = self._amounts([food_entry("Butter", 10.0)], {"Butter": {"copper_mg": 0.04}})
        assert amounts["copper_mg"] == [("Butter", pytest.approx(0.004))]

    def test_foods_without_a_figure_are_left_out(self):
        entries = [food_entry(name) for name in ("Brot", "Käse", "Wasser", "Fehlt", "Fehler", "Neu")]
        amounts = self._amounts(
            entries, {"Brot": {"vitamin_k_mcg": 10.0}, "Käse": {"vitamin_k_mcg": None}},
            skipped={"Wasser"}, not_in_usda={"Fehlt"}, lookup_failed={"Fehler"}, untranslated={"Neu"},
        )
        assert amounts["vitamin_k_mcg"] == [("Brot", pytest.approx(10.0))]
        assert amounts["copper_mg"] == []

    def test_an_empty_period_has_no_amounts(self):
        assert set(self._amounts([]).keys()) == set(self.REF_RANGES["nutrients"])
        assert all(foods == [] for foods in self._amounts([]).values())
```

- [ ] **Step 2: Run them:** `uv run pytest tests/test_analyzer.py::TestFoodAmounts -v`. Expected: `KeyError: 'food_amounts'`.

- [ ] **Step 3: Implement in `analyzer.py`:**
  - `FoodAmount`, and `food_amounts: list[FoodAmount]` in `NutrientResult`, with a comment: food only, unrounded, for vitamin A the amounts behind the target.
  - Remove `food_ul_keys` and both checks of it, so `food_totals` covers every nutrient.
  - `_food_amounts(food_totals: dict[str, float], num_days: int) -> list[FoodAmount]`: total divided by days, not rounded, only amounts above zero, sorted by `(-amount, name)`.
  - Leave `_high_sources` and its rounding as they are. Add the field to `analyze`'s docstring.

- [ ] **Step 4: Run all tests:** `uv run pytest -q`. Expected: all pass, with no change to an existing test.

- [ ] **Step 5: Update `CLAUDE.md`:** in the `analyzer.py` part, after `high_sources`, say what `food_amounts` holds and that no report shows it.

- [ ] **Step 6: Commit:** `feat: keep the amount per food for every nutrient`

---

### Task 3: Compare with the old version and hand over

**Files:** none in the repo. The script and all copies stay in a temporary folder outside of it, because they hold personal data.

- [ ] **Step 1: Set up the copies.** Use `git archive bdab75d` for the old code and `git archive HEAD` for the new. Give each its own copy of `food_db.json`, `food_mappings.yaml`, `custom_foods.yaml`, `supplements.yaml` and `reference_ranges.yaml` from the main checkout, which is only read. Write a new `settings.yaml` for both, with a made-up USDA key, without `s3`, without a Gemini key, and with `show_ok_nutrients` and `show_amino_acids` on.

- [ ] **Step 2: Run both over every export in the main checkout's `data/`,** in the same order, with `analyze FILE --html`. Unset all `OMNI_PILOT_S3_*` variables and set `HTTPS_PROXY=http://127.0.0.1:9`, so that nothing can reach the network. Record exit code, terminal output and HTML file per export.

- [ ] **Step 3: Compare.** Expected: exit code, terminal output (after replacing each version's folder name) and HTML are the same for every export, and at least one export gives a report. Also check that the new code's results are not empty: `food_amounts` plus the supplement add up to `daily_avg` (to 0.01) for every nutrient of the newest export. Investigate any difference before going on.

- [ ] **Step 4: Delete the copies.** Keep only the counts: exports compared, reports compared, differences.

- [ ] **Step 5: Note the old version on BAR-186** as a comment: `bdab75d` is the last commit before the change. First check with `git log bdab75d..origin/main -- src/omni_pilot` that nothing else changed the app since. If something did, merge `main`, take its newest commit instead and repeat this task's comparison.

- [ ] **Step 6: Final checks:** `uv run pytest -q`, and `make test-cloud`, because the cloud package imports the app. Then use superpowers:finishing-a-development-branch. A pull request describes the comparison with counts only. After the merge, BAR-186 goes to Done with the link.
