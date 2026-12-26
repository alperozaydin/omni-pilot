# Technical Specification: Asking Claude What I'm Low In

**Document Version:** 1.0
**Date:** 2026-12-25
**Status:** Approved
**Implements:** BAR-189 (part of BAR-185, cloud micronutrients)
**Related:** BAR-156 (Health Index), BAR-158 (tool and periods), BAR-190 (parameters), BAR-191 (lookups), BAR-193 (`make analyze`)

Terms are the ones in `CONTEXT.md`.

---

## 1. Intent

The user asks "What am I low in?" in any Claude chat and gets all 35 nutrients, each judged over its own Averaging Period, with what is missing from the figures. Today that takes a run of `analyze` on one export.

**Goals**

- The Health Index has the Food Catalog and the recipes, built from the three food files in S3.
- One module picks the days, runs the app's own analysis and combines the periods. `make analyze` will use it too.
- The new tool `get_micronutrients`, without parameters, behind a switch that is off until the switch day.

**Non-goals:** looking anything up, writing a food file, parameters and doubts about weak matches (BAR-190), emails about food files (BAR-192), a change to the old `analyze`.

**What would make this a failure:** a figure differs from the app's for the same days and foods, a food or day is missing without a word, a broken recipe file stops calories or strength data from arriving, the index is rebuilt every morning, or a food's name ends up in a log.

## 2. Approaches

1. **`ingest` works out one row per logged food and stores it** (picked). The server reads the index alone, and BAR-191 finds what to look up in the same place.
2. **The server reads the food files itself.** Ruled out by BAR-185: it gets no new rights and has no `yaml`.
3. **Store the files' content and work out each food's state per question.** BAR-191 would need the same logic again in `ingest`.

## 3. Design

### The food files

`food_db.json`, `food_mappings.yaml` and `custom_foods.yaml` are always read together, because a food's state depends on all three. They are read in the order recipes, mappings, database: every writer uploads the database first, so it is never older than the mappings.

| When | What happens |
| -- | -- |
| A new export is indexed | The Food Catalog is worked out again. A broken food file doesn't fail the run |
| `custom_foods.yaml` or `food_mappings.yaml` changes | The same, by two new triggers. A broken food file fails the run |
| `food_db.json` changes alone | No trigger. The Ingest Check picks it up |
| A rebuild | Once, after all exports |

- **A missing file** counts as empty.
- **A broken file** keeps the last valid Food Catalog as a whole, also when another food file changed. After a rebuild there is none.
- All three count as files the index has to hold, a broken one without an ETag, as for the config files. So a deleted file is noticed, and nothing is rebuilt every morning.
- **Errors** name the file and at most the number of the recipe, never a food, a recipe or a value: `custom_foods.yaml: recipe 3 isn't valid`.
- The email about a broken recipe file comes with BAR-192. Until then the log has it, and the generic problem "a file can't be added" must not be sent for a food file.

### The state of a food

The first rule that fits decides:

| Rule | State |
| -- | -- |
| A recipe lists the food, and all its ingredients are in the database | `recipe` |
| A recipe lists the food, and an ingredient is missing | `lookup_failed` |
| The lookup text is `skip` | `skipped` |
| The database has a match for the current lookup text | `usda` |
| The database has a "not found" for the current lookup text | `not_in_usda` |
| There is a lookup text | `lookup_failed` |
| Otherwise | `untranslated` |

The lookup text is the database's, else the one in `food_mappings.yaml`, else the food's own name (as the app does without a Gemini key). An old match version or an old "not found" stays as it is, because nothing is looked up here.

### The Health Index

| Table | Holds |
| -- | -- |
| `food_files` | Always one row per food file: `state` (`ok`, `missing`, `invalid`) and the reason when invalid |
| `food_catalog` | One row per logged food: its state, the recipe, or the USDA food with confidence, macro distance, nutrients and macros per 100 g |
| `recipe_ingredients` | Every recipe's ingredients in order: USDA ID, share, and the USDA food's name, nutrients and macros when they are in the database |

`SCHEMA_VERSION` goes up.

### Choosing the days

For each period length in the Reference Ranges (7 and 28 in the user's file, but any whole number is allowed):

- Go back from today in Berlin until enough days count, at most twice as many calendar days as wanted, and not before the first day with data.
- A day counts when it is fully logged and its foods can be used. The others are named with the first reason that fits: `no data`, `no food logged`, `partly logged`, `only its total is known` (calories only in `Quick Export`), `its export lacks a column`, `none of its foods could be counted`.
- Left-out days are named only between the first counted day and today, or over the whole stretch when there were too few.

### The analysis

- One run of `matcher.estimate_weights` and `analyzer.analyze` per period length, on exactly its days. Each nutrient and each doubt comes from its own run.
- Empty numbers count as 0, except fiber, which stays empty.
- A recipe's macro check is worked out over the days asked about, by the function the app uses.
- A logged food without a row in the Food Catalog counts as lookup failed.
- Supplements that are missing or invalid count as none, and the answer says so.

No figures, but an error, when: `reference_ranges.yaml` is missing or invalid, there is no Food Catalog because a food file is broken, there is no nutrition data at all, or no period has a day that counts. When only some periods have none, their nutrients are shown without figures and with the status `no data`.

### The answer

```
35 nutrients from food and supplements, per day, up to Mon 5 Jan 2026.
Each is averaged over its own number of fully logged days.
Nutrient  | Per day        | Target   | Share | Status           | Period        | Supplement
Sodium    | 2900 mg        | 1500 mg  | 193%  | above limit      | 7 days        |
Vitamin D | at least 6 mcg | 20 mcg   | 30%   | far below target | 19 of 28 days | 5 mcg
…

Sodium: 2900 mg a day is above the limit of 2300 mg. Most from: bread 31%, feta 18%, olives 9%.
"At least" means that USDA has no value for some of the foods eaten, so the true amount can only be higher.

7 days: Mon 29 Dec 2025 to Sun 4 Jan 2026.
Left out: Mon 5 Jan 2026 (no data).

28 days: only 19 fully logged days in the last 56 days: Wed 17 Dec 2025 to Sun 4 Jan 2026.
Not counted: lentil salad (lookup failed), 1.2% of the food by weight.

Data has arrived up to: …
```

- **Order:** above limit, far below, below, ok, no data; then by share, lowest first; then as in the ranges.
- **Amounts** have one decimal, as they are judged, and none when it is zero. Targets and limits have up to two decimals.
- **Share** is worked out from the amount as shown and rounded down, so 99.6% never reads "100%, below target". There is none for a target of 0.
- **Status words:** ok, below target, far below target, above limit. They are in the shared module.
- **Period** is `7 days`, or `3 of 7 days` when there were fewer.
- **Limits:** `Magnesium: 400 mg a day from supplements is above the limit of 250 mg, which covers only supplements.` and `Vitamin A: 3200 mcg of retinol a day is above the limit of 3000 mcg, which covers only retinol. Most from: …`. Up to 3 sources, the supplement being one.
- **Foods that weren't counted:** at most 30 names per period, the rest is counted.
- **Without supplements:** `supplements.yaml is missing in S3, so supplements aren't counted.` or `supplements.yaml can't be used, so …`.
- **Open problems** about nutrition and micronutrients are named as in the other tools. One about a config file that is valid in the index by now is left out, because it no longer affects the answer.

### The switch

`MICRONUTRIENTS_SWITCHED_ON = False` in `infra/app.py` becomes the environment variable `MICRONUTRIENTS` (`on` or `off`) of the server function. When off, the tool isn't registered, and the server's instructions are the ones of today. When on, the instructions get an exception to "Answers hold figures without a verdict on them".

The tool's description says: show every row when the user asks for the overview; this is the right call for "Do I get enough …?", also with "today"; the status is about intake and shows no deficiency; past days count with today's supplements.

### Rights and packages

- The `ingest` role may read the three food files. It still writes none of them.
- `ingest` gains `custom_foods.py` and `food_db_merge.py`, `server` gains `analyzer.py`, `analysis_inputs.py` and `matcher.py`. No new package and no new right for the server.

## 4. Checks

- **Whole chain:** the food files and exports arrive in any order, and a rebuild gives the same rows; a recipe or lookup text changes the answer; `food_db.json` alone is picked up by the check; two checks in a row rebuild and write nothing, also with a broken file; no request leaves the function and no food file is written.
- **Same figures as the app:** for made-up foods of every state, the app's own pipeline with a filled cache and the new module give equal results.
- **Direct tests** for choosing the days and for the state of a food.
- **The answer:** every status, every kind of limit, each doubt, too few days, no days, broken files.
- **The nine other tools** give the same answers, with the switch on and off.
- **Logs** hold no name of a food or a recipe.

## 5. Going live

With the user: show `make infra-diff`, deploy both functions with the switch off, run `make rebuild-index`, try the tool on a copy of the real index on the Mac, and note the time on BAR-189 without personal data. Recipes with an ingredient that was never fetched count as "lookup failed" until BAR-191.
