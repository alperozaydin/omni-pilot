# The switch to cloud micronutrients

BAR-195, part of BAR-185 ("Launch order", "The comparison"). Approach and design approved on 26 Dec 2026, and checked again the same day against the finished pull requests of BAR-194.

It uses the command of BAR-193 (`2026-12-26-analyze-in-the-cloud-design.md`) and the removal prepared in BAR-194 (`2026-12-26-remove-the-old-analyze-design.md`, on its own branch until the switch day). Its pull requests are omni-pilot #56 and my-skills #12, both drafts. Terms are the ones in `CONTEXT.md`. This repo is public, so foods, figures and the names of exports stay out of this document. They stay in the folder of the switch day, and BAR-195 gets counts only.

## Why

The cloud part is built and deployed, but switched off. From the switch day on, the cloud looks up foods and Claude answers questions about nutrients. The old `analyze` is the only independent check of the new figures, and it is removed the same day. So its figures have to be compared first, and a mistake has to show while the way back is still short.

## Goals

- The switch is on, the old way is removed, and every difference between the old and the new figures has a proven reason.
- The comparison also covers foods that the cloud looked up itself.
- Until the first merge, one deploy and two restored files bring everything back.

**What would make this a failure:** a real error that is taken for a known reason, a lost approved match, an old version that writes to S3, or a half-done switch, where `main` and AWS don't fit.

## Not part of this

- New code in the app or the functions, except for the switch and its tests.
- Deleting the iPhone's folder, the local config files or the saved copies (BAR-196).
- A check of how well Gemini translates. The first new foods after the switch and the daily food review do that.

## What was found on 26 Dec 2026

The old version (`bdab75d`) ran offline over copies of all 55 exports, against a copy of the Health Index and the current code. Nothing was looked up, and the copies are deleted.

| Finding | What follows |
| -- | -- |
| 39 exports give the same figures. In the other 16, newer data for some days explains every difference completely | The two calculations agree today. What is new on the switch day are the lookups |
| 20 foods with a recipe lack an ingredient. None of them is in the newest export or in the one with the most food. The oldest export has 10 of them | With the ticket's two exports, the comparison would test none of these lookups. **The oldest export is the third one** |
| 5 foods in the newest export have no lookup text | The old version and the cloud would each ask Gemini, and could get different texts. That is no known reason, so these foods are settled before the day |
| 93 of 99 USDA matches are approved. 24 of them have no match version, 17 of these in the oldest export | The old version may pick these again, the cloud keeps them. This is a known reason, but it has to be shown for each food |
| Supplements and targets are the same locally and in S3, apart from the Averaging Periods | The old version ignores the periods, so both use the same targets |

**Corrected later the same evening:** the old `analyze` ran for the newest export, as planned under "Before the day". All 5 foods have a lookup text and a match since then, and no older match changed. But the run also fetched all 42 missing ingredients, because `analyze` looks at every recipe, not only at those of its export. So the cloud's first lookup would find nothing to do. This is how the lookups are still tested:

- **Run A starts from a copy of the database without these ingredients.** The old code then asks USDA for each ID alone. The files in S3 have what the current code fetched in groups, and the function uses the same code. Both have to be the same. The report compares with the complete saved files, or with run A's copy if the ingredients are taken out of S3 (next point).
- **What this leaves open** is the function itself: its request to USDA from AWS, with its own key, and the saving. For that, the ingredients would have to be taken out of the database in S3 before the switch, so that the first `make ingest-check` fetches them again. **The user decides this on the switch day.** Without it, the first new food after the switch tests it.

## Approaches

| Approach | Trade-off |
| -- | -- |
| **Change one thing at a time, with a throwaway script (chosen by the user)** | It proves that the known reasons explain a difference completely. The script has to be written and rehearsed first |
| Compare the printed tables and trace each difference by hand | No preparation, but 105 rows, and a real error can hide behind a known reason |

Ruled out: a permanent command for the comparison, because it would be used once.

## The comparison

### Three exports

| Export | Why |
| -- | -- |
| The newest | The user's foods of today |
| The one with the most entries in its Food Log | As many foods as possible |
| The oldest | Foods that the cloud looks up on the switch day |

The oldest has missing ingredients in the copy that run A starts from. The three are chosen again when a new export arrives.

### Four runs per export

| Run | Code | Food files | Food Log |
| -- | -- | -- | -- |
| A | old | saved before the switch, without the 42 ingredients | the export |
| B | old | after the cloud's lookup | the export |
| C | old | after the cloud's lookup | the Health Index, for the days that D counts |
| D | new | after the cloud's lookup | the Health Index, from the export's first to its last day with food |

- **A runs before the switch** and asks USDA for what is missing, as the old version always did. It saves only to its own copies.
- **B, C and D run after the first full lookup** and send no request.
- **D has two parts:** the current code on a copy of the index, and the answer of the function in AWS for the same days. Both have to be the same. So the full figures are compared, and it is proven that the function gives them.
- For every nutrient, these are compared as the analysis returns them, before any rounding for display: the amount, the figure for the upper limit, the status and the share of USDA data.

| Step | What may differ | How it is proven |
| -- | -- | -- |
| **A to B** | Another USDA match | Each food behind it is named. Either the cloud kept an approved match that the old version picked again, or the match isn't approved and the cloud judged it by the full history |
| **B to C** | Newer data | Each day behind it is named: a later export has other entries for it, or has the last day in full that the old version leaves out as partly logged |
| **C to D** | Nothing | All 35 nutrients are the same |

After that, only the display differs: the new status words, and "too few days" where the export has fewer days than the nutrient's Averaging Period.

**These have no known reason, so the switch goes back:**

- any difference from C to D, or between the two parts of D
- a recipe ingredient with other values in A than in the cloud, because both ask USDA for the same ID
- a food or a day behind a difference that fits no row above, such as a day that the old version counts and the cloud leaves out

### The old version can't write to S3

- It is an export of `bdab75d` in the folder of the switch day, not a checkout in the repo.
- Its settings file has only the USDA key. The four `OMNI_PILOT_S3_*` variables are removed from its environment, and it gets no Gemini key.
- The script refuses every connection except the one to USDA in run A.
- No run starts when a food in one of the three exports has neither a lookup text nor a recipe. Without a Gemini key, the old version would search USDA for the food's own name.

### The script

- It lies in the folder of the switch day and is never committed. It prints per export what differs in each step, with the foods and days behind it.
- **It is rehearsed before the day** on copies, with the switch off. The cloud looks up nothing then, so the food files that the old `analyze` left in S3 stand in for the cloud's: B and C use them, and the copy of the index has its Food Catalog from them. C to D has to be zero for all three exports.
- **It has to notice a mistake too:** in the rehearsal, one changed ingredient, one changed match, one changed day and one changed value in the index's Food Catalog each have to show up in the right step.

## Before the day

As of 26 Dec 2026:

| Condition | State |
| -- | -- |
| The scheduled Ingest Check has worked | Done, 26 Dec at 8:00 |
| Both functions are deployed with the switch off, the index is current | Done |
| Both API keys are stored, the `Deny` is tested | Done (BAR-191) |
| Supplements and targets are the same locally and in S3 | Done, checked again on the day |
| The daily food review has worked since the go-live | Done, 26 Dec at 9:03, nothing new to review |
| The old `analyze` has worked since the go-live | Done, 26 Dec at 23:31 |
| Both pull requests of BAR-194 are ready | Done. Both merge cleanly with their `main` as of today |
| The switch's own pull request is ready | Done |
| The script is rehearsed | Done, everything is explained, and all four planted mistakes were found. All 42 ingredients, asked for one by one with the old code, are the same as in S3 |

- **Recently logged food is no condition** (decided with the user). The comparison uses past days. But 29 of the 35 nutrients look back at most 14 days, so without recent food an overview up to today shows them with few days or as "no data", which is right. Questions and commands that need full figures therefore end on the last fully logged day.
- **The switch's pull request** changes `MICRONUTRIENTS_SWITCHED_ON` to `True` and the two tests that expect `False`, which are then called `test_the_switch_is_on`. It changes no text, also not in `CLAUDE.md`: #56 already describes the switch as on and no longer names these tests. It is a draft and says that it isn't merged before the switch day.

**The day before,** in this order:

1. The user shares a new MacroFactor export, also when it has no new food. It is the check that BAR-191 left open: it gets indexed, nothing is looked up, and no food file changes. The result is noted there.
2. The checkout on the Mac is brought up to `main`, and `make pull` gets the food files and all exports.
3. The old `analyze` runs once for the newest export. That is the open run since the go-live, and it gives the new foods their lookup texts and matches. Done on 26 Dec, see the correction above.
4. The food review at 9:00 the next morning judges these matches. What it leaves for the user can stay as it is.

If one of the three exports still has a food without a lookup text, the user sets it with `make update-mapping`.

## The switch day

One sitting after the 9:00 review and before the next check at 8:00. Until the end, nobody shares a MacroFactor export, changes foods, supplements or targets, or deploys anything else. New workouts don't matter.

**1. Save**

- Check that the review has finished, and that the conditions above are met.
- `make pull`, then copy `food_db.json`, `food_mappings.yaml` and `custom_foods.yaml` to `~/omni-pilot-switch/saved/`. This folder is outside of every repo and of iCloud. The copies have to have the same SHA-256 as the files in S3.
- From here on, the old `analyze` isn't used any more, neither on the Mac nor on the iPhone.
- Run A for the three exports.

**2. Switch on**

- Bring the switch's branch up to `main` and run `make test-cloud`.
- Show `make infra-diff`. It may show only the variable `MICRONUTRIENTS`, in both functions. Code that differs means that something wasn't deployed, and is cleared up first.
- After the user's go-ahead, deploy both functions from this branch.
- `make ingest-check` does the first full lookup. It runs again if lookups failed. If they still fail because USDA or Gemini is down, the switch goes off as under "If something goes wrong", and another day is chosen. That is no unexplained difference.

**3. Check the food files**

- Every approved match and its lookup text are the same as in the saved copy.
- Every recipe ingredient that was there before is the same, and `custom_foods.yaml` hasn't changed.
- No logged food is left without a lookup or a translation. A food that USDA doesn't have, or a recipe with a USDA ID that no longer exists, doesn't stop the day: run A has to miss the same ones.

**4. Compare**

- Copy the new food files and the index, and run B, C and D.
- Ask Claude for the overview up to the last fully logged day once, here with the connector on the Mac. It has to show the same figures as `make analyze-cloud` for the same days. The tool is new for the client, so the connector may have to be reconnected.
- Note in BAR-195: the number of differences per export and reason, and the run time and memory of both functions from their logs, for the check, for `make analyze-cloud` and for a question.

**5. Remove the old way,** in the order of BAR-194 ("What the switch day gets from this")

1. Save the output of `make analyze-cloud`: with `END=` the last fully logged day instead of yesterday, so that both period lengths have figures, and for the days of one compared export. Repeat it first if a run looked up foods.
2. Merge the switch, then my-skills #12. Drafts are marked as ready first.
3. Install both skills from `my-skills` on the branch of #56, with the command and the checks in BAR-195. Bring the branch up to `main`, run all tests, and merge it.
   - **This gives a conflict in `infra/app.py`,** because #56 changes the comment right above the switch. The comment comes from #56, the `True` from `main`. With the `False` of #56, the second deploy would turn everything off again. `test_the_switch_is_on` fails then.
4. Show `make infra-diff`, and deploy both functions after the user's go-ahead. It may show only new code for the two functions. If it shows `MICRONUTRIENTS`, the conflict was solved wrongly.
5. Run the two commands again, now as `make analyze`. The output has to be the same, line by line.

**6. Finish**

- On the iPhone, the user asks Claude for the overview. All 35 rows are shown, some of them possibly as "no data".
- The user deletes the Shortcut and stops sharing its link.
- `make analyze`, `make pull`, `make push` and `recipe_tool.py check` work from `main`.
- BAR-196 gets its due date: two weeks after food is logged again, because only new foods show that the lookups work every day. It is never later than 30 days after the switch.
- Everything in `~/omni-pilot-switch/` except `saved/` is deleted, also the saved outputs and the settings file with the USDA key.
- BAR-194 is set to Done.

**The next morning,** the check at 8:00 has finished and the review at 9:00 has worked with its new texts. Then BAR-195 is done.

## If something goes wrong

| When | What happens |
| -- | -- |
| Before the deploy | Stop. Nothing has changed |
| After the deploy, before the first merge | **Back to the old way,** see below |
| The output differs after the second deploy | Deploy the commit before the merge of #56 again. The switch stays on, because its figures were already compared |
| The old way is needed after the merge, on the same day | Revert the merge of #56 and the one of the switch, then go back to the old way. The revert also brings back the old skill texts and `config/reference_ranges.yaml`, which the merge deletes on the Mac |
| Later | The switch can go off with one deploy at any time. The saved files aren't restored any more, because that would undo the reviews since then. Single foods are corrected with the custom-foods skill |

**Back to the old way:**

1. Deploy both functions with the switch off, from `main`. This comes first, because a restored `food_mappings.yaml` would otherwise start new lookups.
2. Wait until no run is active. Then `make pull`, copy the saved `food_db.json` and `food_mappings.yaml` over the local files, and `make push`. It uploads the database first.
3. Check that both files in S3 have the SHA-256 of the saved copies, and that `make ingest-check` finds no new problem.
4. Run the old `analyze` once for the newest export.
5. Note the unexplained difference in BAR-195, without foods or figures. The pull requests stay open, and the folder stays until the cause is found.

## Who does what

| Who | What |
| -- | -- |
| The user | Shares the export, logs in to AWS, agrees to each deploy and to the merges, asks on the iPhone, deletes the Shortcut |
| Claude | Everything else, and shows the result of each part before the next one starts |

## Different from the ticket

The ticket's description stays as it is. This design goes further in these points:

- Three exports instead of two.
- Four runs per export instead of one comparison.
- The new foods get their lookup texts before the day, not on it.
- The saved output ends on the last fully logged day, not yesterday.
- The two weeks until the cleanup start when food is logged again.
- `custom_foods.yaml` is saved too, because the old version needs it.
- Claude is asked once before the merge, not only on the iPhone after it.

## Left to the builder

These are my calls or open details, and can change without another decision:

- How the script is built and what its output looks like.
- How it gets the function's answer as data, and the copy of the index.
- The name of the folder, as long as it is outside of every repo and of iCloud.

## Results

**Switch day, 27 Dec 2026.** Everything went in the order of this design, and nothing had to go back.

| Export | A to B | B to C | C to D |
| -- | -- | -- | -- |
| The newest | 0 nutrients differ | 0 | 0 |
| The one with the most food | 0 | 34, by 1 day: the last one, in full in a later export | 0 |
| The oldest | 32, by 17 foods whose approved match the cloud kept | 0 | 0 |

- **The function's own answer** was the same as the calculation on a copy of the index, for all three.
- **The first lookup:** the user agreed to take the 42 ingredients out of the database in S3 first. The function fetched them again with the same values, and 3 more for recipes that the food review had added that morning. No approved match, lookup text or recipe changed.
- **Claude's answer** through the connector had the same 35 rows as the command on the Mac. A chat that was open before the deploy doesn't have the new tool.
- **After the second deploy,** both saved outputs were the same, line by line.
- **Run time and memory:** the check with 45 lookups took 16 seconds, `make analyze` with nothing to look up 8 seconds, both with 152 of 512 MB. The overview took 0.6 seconds and 185 MB.
- **The first diff showed new code** although nothing had changed. Only package lists differed, because they have checksums of helper scripts that contain the path of the build folder. So "two builds give identical files" holds for the same folder only.
- **The next morning,** the check and the food review worked. Neither had a new food.

**Still open:** the cloud hasn't translated and matched a completely new food by itself yet. BAR-210 has this and everything else that only daily use can show.
