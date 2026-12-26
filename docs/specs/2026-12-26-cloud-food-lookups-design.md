# New and changed foods are looked up in the cloud

BAR-191, part of BAR-185 ("What starts a run", "Food Enrichment", "Sharing the food files with people", "Settings and keys"). Approved on 26 Dec 2026.

Terms are the ones in `CONTEXT.md`.

## Why

Sharing an export from the phone should be enough. Today a new food gets its nutrients only when the user runs `analyze`, and the cloud only reads the food files. After this change, `ingest` translates and matches new foods itself, saves the results to `food_db.json` and `food_mappings.yaml`, and updates the Food Catalog. A changed recipe or lookup text takes effect by itself, for the whole history.

## Goals

- Calories, macros and strength data are saved before the first lookup, so an outage of USDA or Gemini never delays them.
- What a person approved or changed is never overwritten.
- Results that worked are saved, even when other lookups failed.
- No name of a food or a recipe, and no key, reaches a log.
- Everything is behind one switch, which stays off until the switch day.

**What would make this a failure:** an approved match changes, a person's push is lost, the function starts itself in a loop, one bad food blocks all others, or an outage makes uploads wait for many minutes.

## Not part of this

- Lookups in the Ingest Check, and emails about them (BAR-192).
- `make analyze` in the cloud (BAR-193).
- Any change to the food skills, `recipe_tool.py` or the rights of `omni-pilot-app`.

## Approaches

| Approach | Trade-off |
| -- | -- |
| **Change the app's own loop, without settings (chosen)** | There is one loop and one set of rules. The local `analyze` follows the new rules too |
| A loop of its own in the cloud, on the app's single steps | The old `analyze` stays exactly as it is, but the order "recipe, skip, match" exists twice |
| The app's loop, with a setting for each cloud rule | One loop, but about five settings that exist only for the old `analyze` |
| New matching code for the cloud | Ruled out by BAR-185: two matchers would drift apart |

The user decided this on 26 Dec 2026: the local `analyze` isn't used until all of BAR-185 is built, so protecting it is worth neither a second loop nor settings. It still has to run. The comparison on the switch day isn't affected, because the old figures come from a commit before BAR-185.

## What starts the lookups

The **lookup step** is one function of its own. The handler runs it at most once per event, after all files of the event are indexed as today.

| Event, with the switch on | Lookup step |
| -- | -- |
| A file in `exports/` | Yes, also when the export was already indexed. That is what makes AWS's retry work |
| `custom_foods.yaml` | Yes |
| `food_mappings.yaml`, written by a person | Yes |
| `food_mappings.yaml`, written by the function itself | No |
| Any other file, the Ingest Check, a rebuild | No |

- **How the function knows its own write:** it stores a mark in the object's metadata and reads it from the version the event names. ETags alone don't work: when a run saves its own version of `food_mappings.yaml` and then fails, the retry for the person's version would look finished.
- **The step isn't part of indexing a file.** The Ingest Check indexes up to 20 missing files one by one. With USDA down, 20 lookup steps would take longer than the function's 15 minutes.
- A file that couldn't be indexed starts no lookup step. This covers a broken `custom_foods.yaml`.

## The lookup step

1. Read all logged foods from the Health Index.
2. Read the food files in today's order: recipes, mappings, database. If one is broken, stop without a lookup. This doesn't fail the run of an export, because a retry wouldn't help.
3. Run the app's loop on a temporary copy of the database and the mappings.
4. Save the database, then the mappings (see "Saving").
5. Work out the Food Catalog again and save the index. If nothing changed, nothing is written.
6. If lookups failed, fail the run, so that AWS tries twice more.

**Which entries count:** every logged entry of the whole history. Only days whose export lacks a needed column are left out. Their macros would count as zero and lead to a wrong match, and the analysis doesn't use these days either.

**When a match is reopened:** a match is chosen by everything logged up to that moment, and then stays when later exports change the food's average macros. Only the rules below reopen it. So in rare cases, the order of the exports decides the match of a food nobody has approved yet. The user chose this on 26 Dec 2026 over matching again after every change.

## Rules of the app's loop

| Rule | Today | New |
| -- | -- | -- |
| Approved match (`reviewed_fdc_id` is the match's USDA ID, lookup text unchanged) | Picked again after a new match version, or when a placeholder weight becomes a real one | Never picked again. Missing retinol is still filled in |
| Unapproved match | Picked again in the same two cases | The same |
| "Not in USDA" | Asked again after 30 days | The same |
| Food without a lookup text, no Gemini key | Searched by its own name | Untranslated, never searched |
| Gemini request | All foods at once | At most 25 foods. After an unusable answer, the group is asked again in halves, down to single foods, so that one bad name can't block the others |
| Missing recipe ingredients | One request each | Up to 20 IDs per request, for all recipes |
| Rate limit (429) | Wait 5 seconds, try once more | Stop. USDA's limit is per hour, so waiting 5 seconds doesn't help |
| Damaged match or ingredient | Stops the run | Counts as missing and is looked up again |
| Not in USDA before, found now | The old record goes, with its defer marks | The marks are kept. They no longer count, but without them the next `make push` would take this for a person's edit and refuse |

- Foods with a recipe are never translated or matched.
- A food without a lookup text in both files, but with an approved match, gets the text back from the match, unless it was found by the food's own name. Either way, the match stays and the food isn't translated.
- When USDA refuses a group of ingredients (4xx other than a limit or a refused key), or one food in the answer can't be used, the affected IDs are asked for alone. Otherwise one bad ID would block up to 19 others.
- An ingredient that the answer for 20 IDs leaves out is asked for alone. A 404 then means that the ID doesn't exist. That is an answer and no failed lookup, but the recipe's foods stay "lookup failed" in the Food Catalog.
- The loop prints nothing any more. What `analyze` shows about it is printed by the command.
- `recipe_tool.py` keeps every name it imports from the app.

## Failures and stopping

A failed lookup is a food, or a group of ingredients, for which a request to USDA failed. A food whose match was found by only one of its two searches, or whose retinol couldn't be filled in, counts as failed too.

| What happens | Effect |
| -- | -- |
| 3 failed lookups in a row (timeout, no connection, 5xx) | No further USDA request in this run |
| 429, or USDA refuses the key (401, 403) | No further USDA request, at once |
| USDA refuses one request for another reason (other 4xx) | This lookup failed. It doesn't count towards the 3, or three bad lookup texts would block all other foods for good |
| A Gemini request fails after its 3 tries | No further Gemini request. Foods that have a lookup text are still matched |
| Gemini gives an answer that can't be used, such as a wrong number of texts | The group is split in halves and asked again. Only a single food without a usable answer stays untranslated |
| The step has run for 5 minutes | No further request to USDA or Gemini |
| The step has run for 2 minutes | No further request to Gemini, so that USDA still has its turn |
| A key is missing in SSM | Like a refused key, but only if something had to be looked up |

A lookup that worked resets the count of 3. Foods answered from the database don't change it. Once stopped, a run stays stopped, also when a conflict makes the loop run again. Everything that wasn't reached counts as failed, so the run fails and is tried again. The time limits are for all attempts of a step together. Without them, a USDA that is slow or fails now and then could keep a run going until AWS ends it after 15 minutes, with nothing saved.

## Saving

- The function writes only `food_db.json` and `food_mappings.yaml`, always conditionally, and only when their content changed. The mappings are written from the lookup texts of the saved database, in the app's format.
- **When something else wrote one of the files meanwhile:** read all food files again, merge the own results into S3's database (`merge_food_db`, `winner="theirs"`), and run the loop again on the result. Finished lookups are in it, so only what is new gets looked up. After 4 conflicts the run fails.
- **A food that a person changed meanwhile** keeps the person's version, and the loop looks at it again in the same run.
- A missing database or mappings file is created, but only if it is still missing.

## The switch

`MICRONUTRIENTS_SWITCHED_ON` in `infra/app.py` now covers both functions, and `ingest` gets the same variable `MICRONUTRIENTS`. When it is off, there is no lookup step: no key is read, no request is sent and no food file is written. The rights below are there either way.

## Keys and access

- **`make set-api-keys`** asks for the USDA key and the Gemini key with hidden input. An empty answer keeps the stored key. It stores them as `SecureString` in `/omni-pilot/secrets/usda_api_key` and `/omni-pilot/secrets/gemini_api_key`. It never prints a key, nor the text of an AWS error, which can repeat the value: only the error's code. When the input can't be hidden, it refuses.
- **The keys are read at the start of every lookup step,** so a new key works at once.
- **The Gemini model** is the function's variable `GEMINI_MODEL`, `gemini-3.1-flash-lite` to begin with.
- **The `ingest` role** may additionally read exactly these two parameters and write exactly the two food files. The server and `omni-pilot-app` get nothing new.
- **README** gets the `Deny` for the `claude` IAM user as in BAR-155, with placeholders for the account.

## Logs

- One line per lookup step, with counts only: translated, matched, not in USDA, ingredients, retinol filled in, failed, IDs that don't exist, foods left to a person's change, and why it stopped.
- Lambda's entry point switches off Python's logging for the whole process, because the app and `urllib3` log lookup texts and URLs. The function's own lines are printed and stay.
- A failed run says only how many lookups failed. Errors of `requests` hold the URL with the lookup text, so only their kind is logged, as today.

## Packages

`ingest` gains `requests`, `tenacity` and `tinydb`, and the app's `translator`, `enricher`, `parser` and `config`. It doesn't get the analyzer yet. The server's package doesn't change.

## Tests

Through the whole chain, with one fake for USDA and Gemini at the HTTP level. It records requests and can fail, refuse a key, answer 429, leave out an ID and not know one.

- Cases 1 to 7, 13 and 14 of BAR-185, with the retry as AWS sends it: the same event again.
- The function's own write of `food_mappings.yaml`, also after a failed run: no request, but the person's event is still tried again.
- A person's push between reading and writing, for each kind of edit, and 4 conflicts in a row.
- A run with nothing to do writes nothing, also after a rebuild.
- Several files in one event cause one lookup step.
- Three bad lookup texts don't block the foods after them.
- A day whose export lacks a column changes no match.
- `make push` works after the cloud found a food that had a defer mark.

Directly: the changed rules in the tests of the app's loop, `make set-api-keys` with a fake SSM, and the rights, variables and packages of the stacks. The tests that nothing is looked up and no food file is written stay, for the switch turned off.

## With the user

In this order. AWS changes only after the user has approved the diff.

1. Add the `Deny`, store the keys with `make set-api-keys`, then check that reading a key and listing by path fail as `claude`, at every level. The Gemini key has to belong to a project with billing.
2. Translate 20 known foods with the new model and compare them with their current lookup texts. Compare one request for 20 IDs with single ones. Note both results on BAR-191 without personal data.
3. Deploy with the switch off. A new export is indexed as before.

## Different from the ticket

| BAR-191 says | This design |
| -- | -- |
| The order in which exports arrive makes no difference | Every lookup uses everything logged so far (see "When a match is reopened") |
| A person's change counts as indexed only after its lookups worked | It is indexed at once, and the retry looks up again whatever is indexed. The result is the same, and a failed lookup doesn't leave the recipes out of date |
| The run stops after 3 failed lookups in a row | A lookup that fails only because of its own text doesn't count |
| When a person changed the same food, look at it again next time | In the same run |

## Changed during the build

The user agreed to these four changes on 26 Dec 2026. The text above has them already.

| Approved first | Now |
| -- | -- |
| No time limit, "about 6 minutes" in the worst case | 5 minutes for a step, 2 of them for translating |
| After an unusable Gemini answer, the whole group stays untranslated | The group is split until the bad food is found |
| A refused group of ingredients fails as a whole | Its IDs are asked for alone |
| An approved match without a lookup text is kept only under the food's own name | It is kept under any lookup text, and gives that text back |

## Left to the builder

- How the loop passes on why a lookup failed, and where the count of 3 is kept.
- Names of modules and functions, and the exact fields of the log line.
