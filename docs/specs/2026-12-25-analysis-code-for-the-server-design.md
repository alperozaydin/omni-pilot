# Technical Specification: Preparing the Analysis Code for the Server

**Document Version:** 1.0
**Date:** 2026-12-25
**Status:** Approved
**Implements:** BAR-186 (part of BAR-185, cloud micronutrients)
**Related:** BAR-182 (packages and functions)

Terms are the ones in `CONTEXT.md`.

---

## 1. Intent

The MCP server will run the app's Micronutrient Analysis, so that Claude and `make analyze` give the same figures. Its package has neither `requests` nor `tinydb`, `openpyxl` or `yaml`. Today `analyzer.py` loads all four, because it takes four names from modules that need them. `recipe_macros` is in a module that loads `yaml`.

A later answer also names the top foods of any nutrient. The analyzer keeps amounts per food only for nutrients whose upper limit counts food.

**Goals**

- The analyzer, the matcher and the calculation of a recipe's macros load with the standard library alone.
- The analysis result has the daily amount per food for every nutrient.

**Non-goals:** AWS, cloud code, packages in `infra/`, new behaviour, a change to `recipe_tool.py`.

**What would make this a failure:** a figure in the terminal or HTML report changes, or `recipe_tool.py` can't import a name any more.

## 2. Approaches

1. **Move the shared names to one module without such imports** (picked). The dependency is gone, and the old modules still offer the names.
2. **Import the packages only when needed.** A smaller change, but the analyzer would still depend on those modules, and a missing package would only show up while answering a question.

## 3. Design

**New module `src/omni_pilot/analysis_inputs.py`**, standard library and `matcher.py` only. It gets, unchanged:

| From | Names |
| -- | -- |
| `enricher.py` | `EnrichmentResult`, `LowConfidenceMatch`, `RecipePart`, `CustomFoodMatch`, `RETINOL_KEY` |
| `parser.py` | `LastDayCheck` |
| `config.py` | `get_nutrient_target` |
| `custom_foods.py` | `recipe_macros` |

Each old module imports its names back (`from … import X as X`, as `parser.py` does already), so nothing else has to change. `analyzer.py` imports from the new module.

**New field `food_amounts` in `NutrientResult`:** a list of name and daily amount per logged food, largest first, then by name.

- The amount is the food's total over the counted days divided by their number, in the nutrient's unit. It isn't rounded, so that small amounts keep correct shares. Zero amounts are left out.
- A custom food is one food, not split into its ingredients.
- Fiber uses the logged figure where the analysis does.
- Supplements aren't in it: they are no food. `daily_avg` includes them, as before.
- For vitamin A it holds the amounts behind the target (RAE). The retinol amounts behind the upper limit stay in `high_sources`.

`high_sources` keeps its rules, its rounding and its values. Neither report shows `food_amounts`.

## 4. Checks

- **Imports:** a test loads the three modules in a fresh Python without any installed packages.
- **Old names:** a test checks that each old module still offers the same objects.
- **Amounts:** tests for a nutrient without an upper limit, a custom food, logged fiber, a combined nutrient, vitamin A, a supplement and several days.
- **Reports:** old and new code run on copies of the real exports and food files, offline and without S3 settings. The terminal and HTML reports have to be the same except for the timestamp. The pull request notes the result without personal data.
- **The old version:** the last commit before the change is noted on BAR-186. The switch ticket takes the old figures from it.
