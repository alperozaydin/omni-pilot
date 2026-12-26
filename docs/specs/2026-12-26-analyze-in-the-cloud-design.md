# `make analyze` over the archived history

BAR-193, part of BAR-185 ("`make analyze`"). Approach and design approved on 26 Dec 2026.

It builds on `2026-12-26-single-nutrients-and-days-design.md` (BAR-190), `2026-12-26-cloud-food-lookups-design.md` (BAR-191) and `2026-12-26-lookups-in-the-ingest-check-design.md` (BAR-192), and changes nothing in them that isn't named here. Terms are the ones in `CONTEXT.md`. All figures and foods below are made up.

BAR-192 was merged on 26 Dec 2026. This design uses what it passes on about failed lookups.

## Why

Claude answers questions about nutrients, but keeps the details short. On the Mac, the user wants the full table with everything behind it, over the whole archived history and without finding an export first. The same command gives the new figures for the comparison on the switch day (BAR-195).

## Goals

- One command prints all 35 nutrients, for the Averaging Periods or for certain days.
- For the same index and days, it shows the same amounts, targets, shares and statuses as `get_micronutrients`.
- It shows every doubt, and what Claude leaves out.
- One missing food, a rejected key or a busy function doesn't make it useless.

**What would make this a failure:** a figure that differs from Claude's, a table that hides what is missing, a food's name in the function's log, or a changed old `analyze`.

## Not part of this

- Removing the old `analyze`, or giving its name to the new command (BAR-194).
- Turning the switch on (BAR-195).
- An HTML report, a saved file, or a choice of single nutrients.
- A repair of missed files, an email, or a change to `index/status.json`. These stay with the Ingest Check.
- A change to what `get_micronutrients` answers.

## Approaches

| Approach | Trade-off |
| -- | -- |
| **The function sends the figures as data, the Mac draws the table (chosen by the user)** | Colours, and layout changes need no deploy. When the form of the data changes, the function has to be deployed too |
| The function sends finished text | Less code, but every change of a word needs a deploy, and there is no colour |

Ruled out: calculating on the Mac (the ticket says that it only prints), and asking the MCP server, which can't look up foods.

## The command

```
make analyze-cloud
make analyze-cloud START=2026-12-01 END=2026-12-14
```

It is called `analyze-cloud` until BAR-194 turns it into `make analyze`. It uses the user's AWS login, like `make ingest-check`, and reads no local settings, food files or exports.

| Given | Days |
| -- | -- |
| Nothing | Each nutrient over its own Averaging Period, up to today in Berlin |
| `END` | The same, up to that day |
| `START`, with or without `END` | Exactly those days, without `END` up to today |

- The Mac checks the dates with the code that `get_micronutrients` uses, before it calls the function. The errors say `START` and `END`. An empty value counts as not given.
- It sends the first day, if there is one, and the last day.

### A busy function

- It says so once, and tries again every 5 seconds for up to 2 minutes. Then it gives up with today's message and exits with 1.
- Only Lambda's refusal because of too many requests is tried again: nothing has started then. After a timeout or a lost connection, the command is never sent a second time.
- `make rebuild-index` and `make ingest-check` still stop at once.

### Exit code

| Case | Exit code |
| -- | -- |
| A table was printed, also with failed lookups or uncounted foods | 0 |
| Wrong dates, switch off, no figures, function busy for 2 minutes, any crash | 1 |

## In the function

A new command, `analyze`, beside `check` and `rebuild`:

1. **Switch off:** refuse, before anything else.
2. **The lookup step** of BAR-191, once, with its limits. Whatever fails in it doesn't stop the command.
3. **The analysis** of `micronutrients.py`, from the index as it is after the lookups.
4. **Send the result back:** the figures, or why there are none, and in both cases what is known about failed lookups.

- **Refused** are a switch that is off, an index that is missing or outdated and couldn't be rebuilt by the lookup step, as it does today ("run `make rebuild-index`"), and everything for which `micronutrients.py` raises `NoFigures`: missing or invalid targets, no day that counts, no catalog.
- A refusal is an answer, not an error of the function: Lambda logs the text of an error, and these texts can name dates.
- A real crash fails the run, and its text follows the rules for logs, as in the other commands.
- **Its own log line** has the job, the outcome, a fixed word for the reason of a refusal, and counts. No date, no figure and no name. The lookup step writes its own line as today.
- The function needs no new rights and no new setting.

### One place for what is shown

The rules that turn a result into shown figures are in the MCP tool today: the decimal that fits the status, the share rounded down, "at least", "too few days", and the order of the sources above a limit. They move to a module that both functions have, and the tool uses them from there. `ingest` never imports anything from `server/`.

`ingest` gets the analyzer, `micronutrients.py` and that module in its package. So a change to the analysis changes both functions from now on, and both have to be deployed, or the two answers differ.

## What it prints

First, before the call: that new foods are looked up and that this can take several minutes. Then:

```
35 nutrients from food and supplements, per day, up to Sat 26 Dec 2026

── Vitamins ──
Nutrient     Per day           Target   Share  Status            Period   Supplement  USDA data
Vitamin A    912 mcg           850 mcg  107%   ok                28 days  –           96%
Vitamin D    at least 6.1 mcg  20 mcg   30%    far below target  28 days  –           71%
…
Sodium: 2600 mg a day is above the limit of 2300 mg. Most from: bread 29%, feta 14%, ramen 11%.
Fiber: 38% from MacroFactor's logged values, the rest from USDA.

7 days: Sat 19 Dec 2026 to Fri 25 Dec 2026
  Left out: Sat 26 Dec 2026 (partly logged)
  …
28 days: Sat 28 Nov 2026 to Fri 25 Dec 2026
  Left out: Sat 26 Dec 2026 (partly logged)
  Not counted: mochi (not in USDA), 1.2% of the food by weight
  Uncertain: 4% of the calories
    feta     weak match: Cheese, feta (off 31%)
    ramen    estimated weight: 100 g → 420 g
    muesli   recipe fits poorly (off 28%)

Recipes used
  muesli: oats 60%, raisins 25%, almonds 15%
    muesli ⚠ off 28%, bircher off 6%
Skipped: water, creatine
```

**The table**

- All 35 nutrients, by category in the app's order. Within a category they are not sorted by status.
- The status words, "too few days" and "no data" are the ones Claude uses. Colours follow the old report: green, yellow, red, orange for above the limit, and dim without a status.
- **Period** has the same text as in Claude's answer, such as `5 of 7 days`. With named days, the column shows the limit instead, also as in Claude's answer.
- **USDA data** is shown for every nutrient, not only where it is incomplete.
- A line for each nutrient above its limit, with the figure, the limit, what it covers and the 3 largest sources.
- When `supplements.yaml` is missing or invalid, a line says that supplements aren't counted.
- "At least" and "too few days" are explained once under the table when they appear.

**Per period**

- Its days, the days left out with the reason, the foods that weren't counted with the reason and their share, and the uncertain foods.
- All of them are named, without the limits for Claude's answers and also below 10% of the calories. A share between 0 and 1% reads "under 1%".
- An uncertain food has its detail: the USDA food and how far its macros are off, the logged and the estimated grams or "weight not estimated", or how far the recipe is off.

**Once**

- **Recipes:** each with its ingredients, their shares, and the foods it was used for with their macro check. They come from the longest period, because it contains the days of the shorter ones.
- **Skipped foods,** also from the longest period, as in the old report. A wrong "skip" would otherwise hide a food without a word.
- **The share of fiber that MacroFactor logged,** from the period that fiber is judged over. No line when it is zero.

**Failed lookups**

After the table, or after the reason why there is none, one line per cause:

| Cause | Line |
| -- | -- |
| Key rejected or missing | "USDA rejects the API key, so new foods aren't looked up. Run `make set-api-keys`." The same for Gemini, and for a missing key |
| Broken food file | "custom_foods.yaml can't be used: recipe 3 isn't valid. Changes to foods don't count until it is corrected." |
| A recipe with a USDA ID that no longer exists | The recipe, by its name |
| USDA's rate limit, no answer, or the time limit | That the rest is tried again at the next run |
| Any other failed lookup | How many failed |
| The step crashed | The error as it is in the log |

They are about all logged foods, not only those of the shown days. The foods missing from the shown days are named with their period.

**In the terminal**

- Names from files are printed as they are, never read as formatting, and without line breaks.
- When the output isn't a terminal, such as on the switch day when an agent reads it, the table keeps its full width and nothing is cut. In a narrow terminal, texts wrap and figures aren't cut.

## Tests

**Through the function,** with the fake bucket and the fake for USDA and Gemini:

- For the same index, the command and `get_micronutrients` show the same amount, "at least", target, share, status and period for every nutrient: without dates, with named days, with too few days, with a partly logged day alone, and with figures that lie close to a target or a limit.
- A new food is looked up and counted in the same run.
- USDA down, a rejected key, a missing key, a broken recipe file, a crash of the lookups: the figures still come, with the cause.
- Nothing could be resolved, targets missing or invalid, no index: refused with the reason, and with the cause when lookups failed.
- Switch off: refused, with no request, no key read and no file written.
- No food, recipe, date or figure in the log, also after a refusal and a crash.
- No change to `index/status.json`, and no email.

**On the Mac,** with a faked Lambda client and made-up results:

- Busy once, busy for 2 minutes, a timeout, a lost connection. The other two commands still stop at once. No test really waits.
- Wrong dates call nothing.
- The table for both kinds of periods, every status, each doubt also below 10%, recipes, fiber, each cause of failed lookups, a food name with brackets, and output that isn't a terminal.
- The exit codes.

**Unchanged:** the tests of the old `analyze` and of `get_micronutrients` pass without a change to what they expect. The test of the packages gets the new modules of `ingest`.

## With the user

After the pull request is ready:

1. The table is tried on the Mac with a copy of the real index, without the lookups. The copy lies in a temporary folder and is deleted afterwards. Nothing from it goes into the repo or the ticket.
2. The user approves the diff, and both functions are deployed with the switch off.
3. `make analyze-cloud` says that the switch is off.

The first run with real lookups belongs to the switch day.

## Documentation

- **README and the `Makefile` help:** the command, its dates, and that it works only once the switch is on.
- **CLAUDE.md:** the command, the new modules, the function's new job, that both functions have the analysis now, and the rules about waiting, refusals and the shared figures.
- **CONTEXT.md:** no change.

## Left to the builder

These are my calls or open details, and can change without another decision:

- The names of the new modules, and the form of the data between the function and the Mac.
- The final wording and column widths, within "What it prints".
- What Ctrl-C prints. The function goes on in any case, and what it finds is saved.
