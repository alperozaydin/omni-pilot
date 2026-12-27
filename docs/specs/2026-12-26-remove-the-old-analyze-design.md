# Removing the old `analyze`, the HTML report and a-Shell

BAR-194, part of BAR-185 ("What is removed and what stays", "Launch order"). Approach and design approved on 26 Dec 2026.

It builds on `2026-12-26-analyze-in-the-cloud-design.md` (BAR-193) and prepares the switch day (BAR-195). Terms are the ones in `CONTEXT.md`.

The lists below were checked again after BAR-193 was merged (`a542124`).

## Why

After the switch, the cloud looks up foods and works out the figures. The old `analyze` would then be a second way that needs its own code, settings and copies of the data. On the iPhone it could also replace matches the user approved. Until the figures are compared, though, it is the only way back. So the removal is finished and tested in advance, and merged on the switch day.

## Goals

- `make analyze` is the command of BAR-193. Nothing that only the old one needed is left.
- `make pull`, `make push`, `make update-mapping`, `recipe_tool.py` and both food skills work as before.
- All texts describe the state after the switch.
- On the switch day, nothing has to be written any more, only merged, installed, deployed and checked.

**What would make this a failure:** a merge before the switch day, a figure that changes through the clean-up, a food skill that loses a fix, or a text that sends the user to something that is gone.

## Not part of this

- Merging, deploying and turning the switch on (BAR-195).
- Deleting the iPhone's folder, the local `supplements.yaml` or old reports (BAR-196).
- New steps or commands in the food skills.
- A new way to store files: the app's own S3 client stays.
- Changes to old specs and plans, or to the git history.

## Approaches

Some code that only the old `analyze` uses is in files that are also packed into the AWS functions.

| Approach | Trade-off |
| -- | -- |
| **Remove it too, and deploy again after the merge (chosen by the user)** | Nothing is left behind. The switch day gets a second deploy and a check that no figure changed |
| Leave it in those files for a later ticket | AWS keeps running exactly the code that was compared, but unused code stays |

Ruled out: removing it before the switch, because the old `analyze` needs it until then.

## Two pull requests

| Repo | Content |
| -- | -- |
| `my-skills` | The new texts of both food skills, and two fixes that are missing there (see "The food skills") |
| `omni-pilot` | Everything else, with both skills installed from the branch of the first |

Both stay open, and their descriptions begin with "Don't merge before the switch day (BAR-195)". The one in `omni-pilot` is a draft, so that it can't be merged by accident.

The switch itself is a change of its own in BAR-195: `MICRONUTRIENTS_SWITCHED_ON` and the tests that expect its value. This branch doesn't touch them, but its texts already say that the switch is on.

## What goes

**Files:** `src/omni_pilot/reporter.py`, `src/omni_pilot/net.py`, `scripts/backfill_retinol.py`, `shortcuts/`, `requirements.txt`, `config/reference_ranges.yaml`, and their tests.

- `backfill_retinol.py` was for one use and needs `net.py`. The cloud fills in missing retinol now. *My call, it isn't in the ticket.*
- After the merge, `git pull` also deletes the Mac's `config/reference_ranges.yaml`, because git tracks it. BAR-195 checks before the switch that S3 has the same targets. A copy left in `config/` is ignored by git.
- `reports/` stays in `.gitignore`. Otherwise the old reports would show up as new files in a public repo.

**Commands:** `make sync-iphone`, the `analyze` of `omni_pilot.cli` with all its options, and the target `analyze-cloud`, which becomes `analyze`.

**Code that nothing uses then,** found by following all calls on `main`:

| File | Goes | In the package of |
| -- | -- | -- |
| `cli.py` | `cmd_analyze` and the four functions only it calls, the defaults for targets and supplements | – |
| `config.py` | `load_reference_ranges`, `ReferenceRangesError`, `load_supplements` | `ingest` |
| `parser.py` | `has_food_log`, `parse_daily_expenditure`, `check_last_day`, `extract_unique_foods`, the warning about "Quick Add" rows and the code that silences it | `ingest` |
| `macrofactor.py` | `read_daily_expenditure` | `ingest` |
| `enricher.py` | `count_outdated_matches`, `backfill_retinol` with its report and constants | `ingest` |
| `analyzer.py`, `analysis_inputs.py` | `left_out_day` with `LastDayCheck`, the six counts of entries (`total_food_entries`, `mapped_entries`, …), `low_confidence_weight_pct`, `low_confidence_kcal_pct` | both |

- **The rule for the rest:** code goes when only the old `analyze`, its report or the backfill script used it, and only tests would call it afterwards. That includes old names that modules import back only for that code. Anything unused for another reason stays.
- **What `recipe_tool.py` imports stays under its current names,** including the four default paths in `cli.py`.
- No table of the Health Index changes, so `SCHEMA_VERSION` stays and no rebuild is needed.

**Dependencies:** `jinja2` goes. `rich` moves to the group `cloud`, because only the table of BAR-193 uses it then. The rule that all dependencies are pure Python goes.

**Settings:** `output`, `gemini_api_key` and `gemini_model` leave `settings.example.yaml`. The line with the USDA key stays exactly as it is, because the daily food review copies this file and its environment replaces the placeholder. Old entries in the user's own `settings.yaml` are ignored.

## What changes

**`make analyze`** runs the command of BAR-193, with `START=` and `END=`. With `FILE=` it stops before it calls anything:

```
FILE is no longer used: make analyze covers everything in S3.
To add an export, share it from the phone, or run:
  PYTHONPATH=src uv run python -m omni_pilot.cli push --export <file>
```

Otherwise the old habit would print figures for other days than the file's, without a word. *My call.*

**`make update-mapping`** says at the end:

| Case | Text |
| -- | -- |
| Pushed to S3 | "The cloud looks it up now, which can take a few minutes. `make pull` then brings the new match." |
| Pushed, with `skip` | "The cloud leaves it out now, which can take a few minutes." |
| Pushed, but `custom_foods.yaml` is invalid | "This has no effect in the cloud until custom_foods.yaml is corrected." (added in the review: the cloud uses no food file while one is broken) |
| S3 isn't configured | "Only the local files have changed." |

A food in a recipe keeps today's note that the lookup text has no effect, without a line from this table.

**Comments** that explain something by a-Shell, the iPhone or the old `analyze` get the reason that still holds, or go:

- `s3.py`: it needs no AWS SDK, so the food skills run with the app's few packages, also in a cloud session.
- The rule that the app never imports the cloud package, with its test: the food skills run without the packages and the AWS login of the cloud part. The two tests about the iPhone copy and `requirements.txt` go.
- The timeouts in `translator.py` keep their values and their reasons, without the iPhone.
- `custom_foods.example.yaml`: a wrong ID shows up in `recipe_tool.py check`.
- `supplements.example.yaml`: no local copy any more.

## The food skills

**The installed copies are ahead of `my-skills`.** Two fixes of 24 Dec 2026 (`601b36a`, `d7fb1d5`) were made only in this repo: skipping an export with a renamed column, and telling the user about it. Installing from `my-skills` as it is would undo both. So the branch there starts with the installed state of both skills, as a commit of its own.

**New texts.** Steps and commands stay the same.

| Where | Today | Then |
| -- | -- | -- |
| Custom foods: when to use it, and where the foods come from | "Low-confidence matches" and "⚠ macros off N%" in the report | The uncertain foods and recipes marked ⚠ in `make analyze`, uncertain foods in Claude's answer, or foods "not in USDA". The old words stay in the skill's description too, because the user may still say them |
| Lookup text changed | Matched again on the next `analyze` | The cloud matches it right after the push |
| Recipe changed | Push before `analyze`, which would overwrite it | Push, because only then it counts. `make pull` still overwrites what wasn't pushed |
| `recipe_tool.py`: "the next analyze run will", "run analyze first" | – | The cloud looks them up with the next export or in the check at 8:00, then `make pull` |
| Daily review: a refused push | "the user's `analyze` or a manual skill run" | Someone changed the recipes or the same food meanwhile |

- The cloud may change `food_db.json` right after a push. A later `make push` merges that, so the skills need no extra pull between their steps.
- The daily review still never runs `make analyze`. It has no AWS login for it.

## Documentation

- **README:** the introduction, features, diagram, setup and daily use describe this way: share an export, ask Claude, or run `make analyze` on the Mac. The a-Shell chapter and the link to the Shortcut go. "Sharing data" loses what `analyze` did, and keeps pull, push, merge and undo. Everything that says "switched off for now" or "once the switch is on" says how it is, and links to the renamed heading are corrected. It still says how to turn the switch off.
- **Makefile help:** the new `analyze`, without `analyze-cloud` and `sync-iphone`.
- **CLAUDE.md:** the overview, the commands, the setup of the config files, the description of the modules, the data flow, and the rules about the old `analyze`, its report, IPv4 and a-Shell. A rule that also holds for the cloud stays and names the code that follows it now. The two corrections the ticket asks for (the sources of the Health Index, what `get_micronutrients` may show) are already there and only have to survive.
- **CONTEXT.md:** no change.

## Tests

**No behaviour may lose its test by accident.** Tests of the old command also cover code that the cloud still runs. For each removed test that checks more than the old command or its report, a remaining test has to cover the same, or it is rewritten without the command. The pull request lists these cases. At least:

- **`test_custom_foods_integration.py`:** ingredients are fetched once and together, a food with a recipe is never translated, and a changed recipe needs no new request.
- **`test_the_same_figures_as_the_app`** stays. It compares the figures from the Food Catalog with those from the app's own lookup code, which the cloud runs. It gets its days and targets without the removed functions.
- **The targets file:** the tests that read `config/reference_ranges.yaml` use the example. The test that the old file is valid goes.
- **The analyzer's tests** change only where they name a removed field.

**New or changed:**

- `make analyze` with `FILE=` stops with the text and starts nothing. With `START=` and `END=` it passes both on.
- The texts of `update-mapping` for the four cases, and for a food in a recipe.
- The messages of `recipe_tool.py`.

**All of these pass on the branch:** `make test`, `make test-cloud`, `make lint`. A search for `a-Shell`, `sync-iphone`, `requirements.txt`, `jinja`, `latest.html`, `analyze-cloud`, `prefer_ipv4` and `next analyze` finds nothing outside `docs/`.

**Tried by hand before the ticket is done:**

- Both skills with the new texts on a copy of the data in a temporary folder: a check-up, and the commands of a daily review without its push. The copy has no S3 settings, neither in its file nor as variables, so nothing can reach S3. It is deleted afterwards, and nothing from it goes into a repo or a ticket.
- `make analyze` from the branch says that the switch is off.
- `make infra-diff` shows only new code for the two functions: no new right, setting or trigger.

## What the switch day gets from this

BAR-195 stays as it was up to the comparison. "If every difference is explained" has this order, which is in the ticket too:

1. **Record the figures** with the new command, before anything is merged: once with `END=` yesterday, which covers both period lengths, and once for the days of a compared export. If a run looked up foods, repeat it first. The output goes to a temporary folder.
2. **Merge the switch,** then the pull request in `my-skills`.
3. **Install both skills from `my-skills`** on the branch in `omni-pilot`, which removes the reference to the branch from `skills-lock.json`. Bring the branch up to date, run all tests, and merge it.
4. **Show `make infra-diff` and deploy both functions** after the user's go-ahead.
5. **Run the two commands of step 1 again.** The output has to be the same, line by line. No export or food may change in between.
6. Go on with BAR-195: the question on the iPhone, the Shortcut, and the commands from `main`.

**If step 5 shows a difference:** deploy the commit before the merge again. The switch stays on, because its figures were already compared. The cause is found before the next try.

**If the old way is needed after the merge:** revert the merge in `omni-pilot`, and follow "If not" in BAR-195 (switch off, food files restored). The old `analyze` is then back on the Mac.

## Left to the builder

These are my calls or open details, and can change without another decision:

- The final wording of messages and texts, within the tables above.
- Whether helpers that lose one of two callers are simplified, as long as no figure changes.
- How the README is arranged.
