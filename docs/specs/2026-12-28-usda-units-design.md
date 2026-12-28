# Units of USDA's nutrient values

Issues: BAR-45, BAR-46. Status: approved on 2026-12-28.

## Why

The food database holds EPA and DHA in grams under keys that end in `_mg`, and only a special case in `analyzer.py` corrects it. Everything else that reads `per_100g` gets figures that are 1000 times too small. And `extract_micros_from_usda` never looks at the unit USDA sends with a value, so a changed unit would give wrong figures without any error.

## Goals

- Every stored nutrient value is in the unit its key ends with.
- A value in a unit we can't convert is never stored and never counted.
- The figures of `get_micronutrients` and `make analyze` stay the same.

Not a goal: a conversion of IU, which differs per vitamin, or a new match for any food.

## What USDA sends

Checked on 2026-12-28 with 83 foods (SR Legacy and Foundation, from the search and from the abridged form): `unitName` was always there, as `G`, `MG` or `UG`, and always the same for a nutrient. Only EPA and DHA (`G`) differ from the unit of their key.

## Design

1. **Units.** The unit of a key is its ending (`_g`, `_mg`, `_mcg`). `extract_micros_from_usda` converts from USDA's `unitName` to it. The four macros are read in grams by the same rule. The special case in `analyzer.py` goes.
2. **Keys.** EPA and DHA are stored as `epa_mg` and `dha_mg`. `omega3_epa_mg` and `omega3_dha_mg` exist only in old entries and always mean grams. The reference nutrient `omega3_epa_dha_mg` keeps its name.
3. **Stored foods.** Before its lookups, `enrich_all_foods` converts every entry of both tables that has an old key. It asks USDA nothing and changes nothing else in the entry: match, review marks, dates and versions stay. In the cloud the lookup step then saves the database and updates the Food Catalog as after any other change. Its log line doesn't count converted entries as matched. An old entry that comes back later (from an old copy or a restored version) is converted by the next step in the same way.
4. **Unknown units.** When a nutrient we read has a value but no unit, or one other than g, mg or µg, the answer can't be read, like one with a text in place of a number. Nothing is stored, the lookup counts as failed and is tried again, and after three mornings the Ingest Check sends its email. Nutrients we don't read may have any unit (energy has `KCAL`).

`MATCH_VERSION` and `SCHEMA_VERSION` stay: no food needs a new match, and the tables don't change.

## Approaches

- **New key names (chosen).** What an entry holds can be told from the entry itself, so nothing is converted twice. Old code finds no value for EPA and DHA in a new entry and shows a gap.
- **The same names with a marker for the unit.** The names stay, but every reader has to check the marker, and old code would show figures that are 1000 times too high.
- **A higher `MATCH_VERSION`.** Reaches neither approved matches nor recipe ingredients, and searches every other food again.

For unknown units, dropping only the one value was the alternative. The gap would then be permanent and unnoticed, because logging is off in the cloud. The price of failing is that one odd food blocks the whole search result it is in.

## Rollout

Deploy both functions, then run `make ingest-check` at once: it converts the database and updates the catalog. Until it has finished, EPA + DHA has gaps. A local copy is right after the next `make pull`.
