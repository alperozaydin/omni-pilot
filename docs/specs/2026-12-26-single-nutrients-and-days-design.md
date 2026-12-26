# Technical Specification: Single Nutrients and Certain Days

**Document Version:** 1.0
**Date:** 2026-12-26
**Status:** Approved
**Implements:** BAR-190 (part of BAR-185, cloud micronutrients)
**Related:** BAR-158 (tool and periods), BAR-189 (the tool without parameters), BAR-193 (`make analyze`)

Terms are the ones in `CONTEXT.md`. It builds on `2026-12-25-micronutrients-tool-design.md`; what isn't mentioned here stays as it is there.

---

## 1. Intent

The user asks "Do I get enough vitamin B12, and from what?" or "How much vitamin A did I eat yesterday?" and gets a short answer, without a verdict drawn from too few days.

**Goals:** three optional parameters for `get_micronutrients` (`nutrients`, `start_date`, `end_date`), the foods behind a nutrient, and doubts about matches and weights when they matter.

**Non-goals:** a category filter, a view over time, a second tool, a change to the app's analyzer or the Health Index, turning the switch on.

**What would make this a failure:** a status from too few days, a day or food missing without a word, a supplement that inflates a food's share, or a changed answer of another tool.

## 2. Approaches

1. **Extend `micronutrients.py`** (picked). `make analyze` (BAR-193) gets the same days and doubts. The tool only turns them into text.
2. **A second tool for sources or single days.** Ruled out by BAR-158, and a client would have to choose between two similar tools.
3. **Work out the doubts in the app's `analyze`.** It would change code that the old `analyze` uses until the switch day.

## 3. Design

### Parameters

| Given | Days |
| -- | -- |
| No date | As today: every nutrient over its own Averaging Period, up to today in Berlin |
| Only `end_date` | The same, up to that day |
| `start_date`, with or without `end_date` | Exactly those days, without `end_date` up to today |

- An `end_date` after today counts as today. A `start_date` after today, a start after the end and a date in another form give the errors of the other tools.
- `nutrients` is a list of names. Only the periods of those nutrients are worked out and described.
- **Names** are compared without regard to case, spaces and punctuation, as for exercises. The full name counts first (`Vitamin B12 (Cobalamin)`). Otherwise the part before the brackets or in them does (`Vitamin B12`, `Cobalamin`), and `Omega-3` gives both nutrients called that. An unknown name gives an error with all names.

### Certain days

- All asked days are one period and one run of the analysis.
- A nutrient has a status only if at least as many days count as its Averaging Period has. Otherwise the status reads `too few days`.
- A partly logged day is left out and named, as today. When it is the only day asked for, it is shown and marked, provided that its foods can be counted.
- Days before the first data aren't listed one by one: `No data before Mon 10 Aug 2026.`
- When no day counts, the error names each day's reason and the nearest days, before and after, that can be counted. This goes for the default periods too. When a partly logged day is among several asked for, the error says that it can be asked for alone.

```
2 nutrients from food and supplements, per day, on Sun 4 Jan 2026.
Nutrient    | Per day                         | Target  | Share | Status       | Limit                   | Supplement
Vitamin D   | at least 6 mcg (USDA data: 41%) | 20 mcg  | 30%   | too few days | 100 mcg                 | 5 mcg
Vitamin A   | 620 mcg                         | 850 mcg | 72%   | too few days | 3000 mcg (retinol only) |

Vitamin D: most from salmon 17%.
Vitamin A: most from carrots 48%, eggs 21%, feta 9%.
"Too few days": a status needs 28 fully logged days. Fewer don't show whether intake is enough.
"At least" means …
```

- For several days the title reads `average of 9 fully logged days from … to …`.
- The column Limit replaces Period: `none` without a limit, and `(retinol only)` or `(supplements only)` when it covers only that.
- Order: as today by status, then `too few days`, then `no data`; within each by share, lowest first.

### The foods of a nutrient

- Only with `nutrients`: the 3 foods with the largest amounts. A custom food is one food.
- The shares are of the whole daily amount, supplement included. A share that rounds to 0 reads `under 1%`. The supplement isn't one of the 3; it has its own column.
- `Vitamin D: none from food.` when no food has any. When USDA lacks a value for some of the food, it reads `Vitamin D: no known amount from food.`, because a missing value isn't zero.
- A nutrient above a limit that covers all of its intake names its sources once, in this line. One above a limit for retinol keeps the sources of the retinol too.

### Doubts

- `Uncertain: 14% of the calories, most from lasagne (estimated weight), curry (recipe fits poorly), wrap (weak match).` One line per period, from 10% of the calories of the counted foods, with the 3 foods that have the most such calories.
- An entry is uncertain when its food has a weak match, its weight is MacroFactor's placeholder, or its recipe's macros are further off than the app's own threshold (`GOOD_DISTANCE`, for a fitted weight `GOOD_FIT_DISTANCE`). It counts once.
- `micronutrients.py` gives the share whatever it is, because `make analyze` shows it below 10% too. The tool applies the threshold.
- On the local exports up to 16 Dec 2026, the line would have appeared for 6 of 71 28-day periods, 29 of 92 7-day periods and 36 of 98 single days.
- A nutrient below target with incomplete data shows the share of the food, by weight, that has a value: `(USDA data: 41%)`. Over named days, every nutrient without a status shows it and reads "at least", also one at or above its target: there is no verdict, so the amount is the whole answer. The sentence about "at least" also names foods that weren't counted as a reason.

### The description

It says when to pass dates ("How much … did I eat today?") and when not ("Do I get enough …?", also with "today"), and that a comparison takes two calls.

## 4. Checks

- **Through the MCP server:** every parameter alone and combined, names in every accepted form, wrong names and dates, one day too few and exactly enough, a partly logged day alone and in a longer period, doubts just below and at 10%.
- **Figures:** a period named by dates has the figures of the default period with the same days.
- **Size:** at most 40,000 characters for all nutrients by name over a long history.
- **The nine other tools** and the answer with the switch off stay the same.

## 5. Going live

With the user: show `make infra-diff`, deploy the server with the switch off, and try the parameters on a copy of the real index on the Mac. The index doesn't change, so no rebuild.
