# The morning check looks up missing foods and reports what stays broken

BAR-192, part of BAR-185 ("Ingest Check"). Approved on 26 Dec 2026.

It builds on two designs and changes nothing in them that isn't named here: `2026-12-25-ingest-check-design.md` (BAR-150) and `2026-12-26-cloud-food-lookups-design.md` (BAR-191). Terms are the ones in `CONTEXT.md`.

## Why

New foods are looked up when an export arrives, and AWS tries a failed run twice more within minutes. After that, nobody tries again until the next export, and nobody is told. With this change, the 8:00 Ingest Check looks up every food that is still missing. Most failures solve themselves that way, and the user hears only about the rest.

## Goals

- Every morning, everything that is still missing is tried again.
- An email only about what the user has to fix, or what still fails after three mornings.
- The email and the answers of `get_micronutrients` agree on which foods are missing.
- Everything is behind the switch `MICRONUTRIENTS_SWITCHED_ON`, which stays off.

**What would make this a failure:** an email every day about the same thing, an alarm because USDA was down, a food's name in an email, a log or the status file, or lookups that stopped for good without anybody noticing.

## Not part of this

- An email about foods that USDA doesn't have, or about weak matches. The 9:00 food review handles both, and it doesn't wait for the check.
- Testing the keys on mornings when no food needs them (decided by the user, see below).
- `make analyze` in the cloud (BAR-193).
- New rights or resources in AWS. The function has all it needs since BAR-191.

## Approaches

**What makes a food "still failing"**

| Approach | Trade-off |
| -- | -- |
| **The Food Catalog says so after the lookups (chosen)** | It is the list the answers use, so email and answers agree, and the index also has the days. A food that is counted but lacks retinol is never reported |
| The lookup step hands over everything that failed | Misses nothing, but reports foods that the answers count normally, and the days have to be found separately |
| Notes in `food_db.json` | Ruled out: the cloud would change the file on every bad morning and get in the way of `make push` |

**When a rejected key is noticed**

| Approach | Trade-off |
| -- | -- |
| **When a food needs it (chosen)** | No extra requests. With no new food, a key that stopped working goes unnoticed, and the first new food isn't counted for about a day |
| Test both keys every morning | Known before it matters, but two more requests a day and more code that can fail |

## A run

1. **Repair**, as today.
2. **The lookup step** of BAR-191, once, with its limits (5 minutes, 2 of them for Gemini). It covers by itself what the ticket lists: "not in USDA" answers older than 30 days, outdated matches, and direct changes to `food_db.json`, which the repair has indexed just before.
3. **Find the problems**, from the index as it is after the lookups.
4. **Store the status, send at most one email**, as today.

- Nothing that happens in step 2 fails the check, not even a crash. The "finished" line is written all the same, or the alarm for a missing check would go off.
- Step 2 is left out when the switch is off, and when the repair couldn't build the index.
- The lookup step writes its own log line as today. The check's line stays as it is, with the new kinds among the open problems.
- `make ingest-check` does the same and may now take several minutes.

## The problems

| Problem | Open when | Email |
| -- | -- | -- |
| **Rejected key**, one per service | A food needed USDA or Gemini, and the service refused the key, or the key is missing or unusable in SSM | First morning, then weekly |
| **Broken food file**, one per file | `custom_foods.yaml`, `food_mappings.yaml` or `food_db.json` is invalid or couldn't be indexed, or a recipe uses a USDA ID that no longer exists | First morning, then weekly |
| **Failing foods**, one for all | At least one food has failed on 3 mornings in a row | Then, and weekly |
| **The lookups don't run** | The lookup step crashed on 3 mornings in a row, such as when SSM or S3 refuses it | Then, and weekly |

- The ticket has only `custom_foods.yaml` in its table. The other two files stop all lookups just the same. The crash is new too: it must not fail the check, so nobody would notice it otherwise.
- **"No longer exists"** needs USDA's 404 for that ID alone. All recipes count, also those of foods that were never logged. It is the same problem as an invalid `custom_foods.yaml`, so that correcting one mistake and finding the next is no new problem.
- With the switch off, none of these is reported, not even a broken food file. One that was open is dropped.

### Failing foods

A food is failing when the Food Catalog has it as `lookup_failed` or `untranslated` after the lookups. One that was logged only on days whose export lacks a needed column isn't: it is never looked up, no answer counts these days, and the missing column has its own email. Some of these have a cause that is reported already, so they don't count here:

| Cause | Foods left out |
| -- | -- |
| USDA key rejected or missing | all `lookup_failed` |
| Gemini key rejected or missing | all `untranslated` |
| A recipe has a USDA ID that no longer exists | the foods of that recipe |
| A food file is broken, or the lookup step crashed or was left out | all |

**Counting mornings**

- `index/status.json` keeps for every failing food a hash of its name, the number of mornings, and the last day that counted.
- A day in Berlin counts once, however often the check runs. A day on which no check ran neither counts nor starts the count again.
- A food that isn't failing any more is removed, so it starts again at zero.
- A food that is left out keeps its number: that morning says nothing about it. The foods of a recipe with a missing USDA ID start again at zero instead, because USDA did answer. If they kept their number, a USDA that is down now and then would add up to 3.
- The crash is counted in the same way. A run without a crash starts it again at zero.
- Without a readable status, everything starts at zero.

The problem names the number of foods with 3 mornings or more. It stays the same problem when that number changes, so another food causes no email of its own.

### A problem closes only when a run shows that it is solved

If USDA can't be reached one morning, nobody knows whether a missing ID or a rejected key is corrected. Closing the problem and finding it again the next day would send a second "new" email.

- **Rejected key:** stays open when foods still need the service and it answered no request that would show whether the key works. It closes when the service accepted the key, or when nothing needs it any more.
- **USDA ID:** stays open when the request for an ID that a recipe still needs, and that isn't stored yet, failed or wasn't sent.
- **Failing foods:** stays as it was on a morning when the lookups crashed. When a rejected key, a broken file or a missing ID takes over as the cause, those foods are no longer named here, and the problem closes if none is left.
- **All four kinds** stay as they were when the index couldn't be built, like the other problems that come from the index.

## Texts

Counts only. A USDA ID isn't given either, because it tells which food it is. A recipe is named by its place in the file, as in today's errors.

| Problem | Email | What to do |
| -- | -- | -- |
| Rejected key | "USDA rejects the API key, so new foods can't be looked up." / "The Gemini key is missing, so new foods can't be translated." | Run `make set-api-keys` in the omni-pilot repo |
| Invalid file | "custom_foods.yaml can't be used: recipe 3 isn't valid." | Recipes: `make pull`, correct the file, `make push`. The other two: ask Claude Code in the omni-pilot repo |
| USDA ID | "Recipe 3 in custom_foods.yaml uses a USDA food that no longer exists." | Ask Claude Code in the omni-pilot repo to find another one |
| Failing foods | "2 foods still can't be looked up or translated after 3 mornings or more." | Nothing, if USDA or Gemini has an outage. Otherwise ask Claude Code in the omni-pilot repo to give them a lookup text or a recipe |
| Crash | "The food lookups haven't worked for 3 mornings: …" with our own error text or the kind of the error, as in the log | Ask Claude Code in the omni-pilot repo to look at it |

## In answers

`get_micronutrients` names such a problem in today's line about open problems. No other tool does.

| Problem | Affected days |
| -- | -- |
| Rejected key | Those with a food that waits for this service |
| Invalid file | All, because a correction to it doesn't count anywhere yet |
| USDA ID | Those with a food of this recipe. None when it was never logged |
| Failing foods | Those with one of these foods |
| Crash | Those with any food that is `lookup_failed` or `untranslated` |

- The answer already names each food that isn't counted. The line adds why, such as "USDA rejects the API key, so new foods aren't counted".
- **What is solved since the check isn't named.** An export at noon can bring the missing lookups, while the status is from 8:00. So the server leaves out an invalid file that the index has as valid by now. It leaves out the others, a missing USDA ID included, when no food on the asked days is `lookup_failed` or `untranslated` any more.

## Recognising a rejected key

- USDA: the lookup step knows it already (401, 403).
- Gemini: today every failed request looks the same. The translating code has to pass on that the key was refused, and must not try such a request again. One real request with a made-up key to each service showed on 26 Dec 2026 how they refuse it, and the fake answers the same way:

| Service | Status | Body |
| -- | -- | -- |
| USDA | 403 | `{"error": {"code": "API_KEY_INVALID", "message": …}}` |
| Gemini | 400, status `INVALID_ARGUMENT` | `error.details` has an entry with `"reason": "API_KEY_INVALID"` |

- A 401 or 403 from Gemini counts as a refused key too, as it does for USDA.
- Any other answer below 500 except a 429 shows that the key works, also when the request itself is refused.
- No body and no key reaches a log.

## The status file

- New: the counts of mornings. A file without them is read as one with none.
- The server ignores the counts. Both functions are deployed together all the same, because the server gets the rule about solved problems.
- A hash of a food's name can be tested against a list of names. That is accepted: the file is private and lies beside `food_db.json`, which has the names.

## Tests

Through the whole chain, with the fake for USDA and Gemini, given days and an earlier status:

- One test per row of the problems table, with the email, the answer and the week after.
- The second and the third morning; two checks on one day; a day without a check; a food that recovers and fails again; another food that fails while the problem is open.
- Each cause that leaves foods out, and that their number goes on from where it was.
- A missing USDA ID and a rejected key, each followed by a morning with USDA down: no second email.
- USDA down, a refused key, a 429 and a crash: the check finishes, with its line in the log.
- An old "not in USDA" answer, an outdated match and a direct change to `food_db.json` are looked up. A food that USDA doesn't have and a weak match cause no problem.
- A lookup that works after the check: the answer no longer names the problem.
- No name of a food or recipe and no USDA ID in the email, the log or the status file.
- With the switch off: no request, no key read, no food file written, none of the four problems.

Directly: the texts and affected days in the tests of `problems.py`, and reading an old, a new and a broken status.

## With the user

1. **Done on 26 Dec 2026, before the build:** one request with a made-up key to USDA and one to Gemini (see "Recognising a rejected key").
2. **After the user has approved the diff:** deploy both functions, with the switch off. The next scheduled check finishes as before.

The first check with the switch on belongs to the switch day (BAR-195).

## Documentation

- **README:** the new emails and what to do, and that `make ingest-check` can take several minutes.
- **CLAUDE.md:** the check runs the lookup step now, the new problems, the counts and their rules.
- **CONTEXT.md:** the Ingest Check also looks up missing foods.

## Changed during the build

| Approved first | Now | Why |
| -- | -- | -- |
| Every such food in the Food Catalog can be failing | Not one that was logged only on days whose export lacks a needed column | It is never looked up, so it would cause a weekly email with the wrong advice |
| The foods of a recipe with a missing USDA ID keep their number of mornings | They start again at zero | Found in the review: with the recipe uncorrected, a flaky USDA would have sent several "new" emails |

## Left to the builder

- How the lookup step passes on the causes, and the form of the counts in the status.
- The final wording, within "Texts".
- The order of the new problems in the email. The worst come first, as today.
