# Technical Specification: Ask Claude About Nutrition and Fitness Trends

**Document Version:** 1.0
**Date:** 2026-12-24
**Status:** Approved
**Implements:** BAR-148 (part of BAR-144, the remote health MCP server)
**Related:** BAR-130 (real files), BAR-135 (Health Index), BAR-136 (tools), BAR-145 (MacroFactor reader), BAR-146 (ingest), BAR-147 (MCP server)

Terms are the ones in `CONTEXT.md`. All examples here are made up.

---

## 1. Intent

The user shares a MacroFactor export and can then ask "How were my calories and protein this week?", "What did I eat on Tuesday?" or "How is my VO₂max developing?".

Every export overlaps the ones before it, and a newer one can lack values an older one had. So the exports are merged, and the figures come from all of them together.

**Goals**

- Every distinct export is kept, also when two are shared right after each other.
- No value gets lost because a newer export has an empty cell.
- The same exports give the same Health Index, in any order and after a rebuild.
- A gap is named as what it is: no data, no food logged, or partly logged. Never zero.
- The app (`analyze`, the daily food review, the custom-foods skill) works as before, also when an export from the phone has a renamed column.

**Non-goals:** Strength Sessions, muscle groups, the active program and Workout Links (BAR-149), emails and open problems (BAR-150), the phone's switch to the new bucket and the full history (BAR-151), micronutrients (Map 2).

**What would make this a failure:** a value that disappears after a newer export, an average pulled down by an incomplete day without a hint, old data presented as today's, or food names and body figures in a log or in the public repo.

## 2. Approaches

1. **Merge each export as it arrives** (picked by the user). The index holds only the merged result and notes for each value which export it came from. A share is a small, quick update however many exports there are, and the index stays small (the real food rows take about 0.2 MB). It needs the most bookkeeping, so tests have to prove that every order and a rebuild give the same rows. This is also what BAR-135 describes.
2. **Keep the rows of every export and merge when asked.** Adding a file is trivial. But the food rows already take six times the space and grow by several MB a year, and the server downloads the index after every pause.
3. **Read all exports again on every share.** The simplest code, but each share takes longer than the last, and Watch Workouts that arrive meanwhile have to wait.

## 3. What Runs When

| New object under | Job |
| -- | -- |
| `macrofactor/` | Archive the export (§4) |
| `exports/` | Index the export (§5). The Archiver, `analyze` and `push --export` all write here |
| `workouts/`, `manual/`, `archive/workouts/` | As today |

- `make rebuild-index` builds the index from all Watch Workouts and all exports, with the same code as single files. Its result counts both.
- The exports already in `exports/` get into the index with the first rebuild, because S3 only reports new objects.
- Two new S3 triggers. The roles don't change: `ingest` may already read and write what it needs, and the new tools read only the index.

## 4. Archiver: MacroFactor Exports

1. Read the exact version named in the event, so two quick shares are both kept.
2. Name the file with the app's own rule (`macrofactor.export_key`): `exports/<first>_<last>_<hash8>.xlsx`.
3. Write the unchanged bytes only if the name is absent. If it's there, the same file is already archived. Nothing else happens then, and the Indexer isn't started again.

**Unreadable:** a file goes unchanged to `archive/unreadable/<SHA-256>.xlsx` when it can't be opened, has no date in any sheet, or has a cell the reader refuses (text where a number or date belongs). The last kind must not go to `exports/`, because the app's skills read every file there and would stop. As with Watch Workouts, this isn't a failed run, and the original key is stored as metadata.

## 5. Indexer: Merging

### 5.1 Which export is newer

An export's rank is, in this order: the latest date in any of its sheets, the time the file was made, S3's upload time, the key.

- All real exports carry the time they were made. It is the phone's local time and has no zone in the file: no real export is older than the last meal logged that day.
- **A file without that time has none.** `openpyxl` fills in the current time instead, which would give the same file another rank each time it is read. Only for such files does the upload time decide: with the same latest date, the later upload counts as newer. The order in which files are processed never matters.

### 5.2 Daily Nutrition Logs

One row per date that any export has in `Quick Export` or with food in its Food Log: expenditure, trend weight, scale weight, calories, protein, fat, carbs, the four targets and steps.

| A day is | When |
| -- | -- |
| with food | it has calories in `Quick Export`, a real 0 included, or entries in the Food Log |
| no food logged | it has a row, but neither of these. MacroFactor leaves the cells empty then, never 0 (checked on the real files) |
| no data | no export has the date |

- **Field by field:** the value of the highest rank that isn't empty. An empty cell never replaces a value.
- **Calories and macros from the Food Log:** the sums of the day's entries are used for all four figures when `Quick Export` has no calories, or when the Food Log has over 5% more. The second case counts only if the day's Food Log comes from an export at least as new as the calories. Otherwise an old Food Log could override a day that was corrected since.
- The source is stored: `quick_export`, `food_log_gap` or `food_log_lag`. Targets have no such fallback.
- What was merged and what was worked out from it are stored apart, so that a later file can change either.

### 5.3 Food Log

- **Per whole day:** the entries of the highest rank that has any for that day.
- Rows without a food name are left out, as in the app.
- An export whose Food Log lacks a column the app needs (`parser._NEEDED_COLUMNS`) replaces no day that a complete export has. It still fills days nobody else has.
- **Known limit:** when all entries of a day are deleted in MacroFactor, the old ones stay, because an emptied day can't be told from a lost one.

### 5.4 Partly logged days

Each export is checked by itself with the app's rule: its last day with food is partly logged when the calories logged for it are under 70% of that export's expenditure for the day (target calories without one). The logged calories are the Food Log's sum, or those of `Quick Export` when the export has no entries for the day.

A day has the mark that the export behind its calories gave it (§5.2). So the mark goes when a newer export brings complete calories, and a day in the middle of the history stays marked when no later export covered it. The app doesn't check an export that has only one day, because nothing would be left to analyse. Here it is checked. The 70% exists once in the code, shared with the app.

**Food logged ahead** (added after the final review): a day after the one the file was made on is only planned, so it counts as partly logged whatever its calories, and the 70% rule looks at the last day with food up to the day the file was made. Otherwise tomorrow's breakfast would hide that today is half logged. A file that doesn't say when it was made keeps the rule above. In the tools, the default period still includes such a day, and `so far` stays with the week or month that contains today.

### 5.5 Steps of an unfinished day

In nearly half of the real exports, the steps of the last day were far below their final figure, because the export was made during that day. A day's steps are marked as unfinished when the export they come from was made on that same day. Without a time in the file, they are marked when it is that export's last day.

### 5.6 Findings and errors

- Missing columns, unknown columns and unknown sheets of each export are stored in the index for the later Ingest Check, for all six sheets. Everything else in the file is indexed.
- A strength-only export has no nutrition data and changes nothing except the list of indexed files.
- A file in `exports/` that can't be read fails its run, like a Watch Workout today. In a rebuild it is left out and named.
- Exports are never overwritten. If a key does come back with other content, the index is rebuilt.
- `SCHEMA_VERSION` goes up. After the deploy, the server says that the index has to be rebuilt until `make rebuild-index` has run.

### 5.7 The app's skills and a changed column

A share from the phone reaches `exports/` without `analyze` seeing it first. If MacroFactor renames a column the app needs, that file would stop the daily food review, the custom-foods skill and `update-mapping`, because they read every export and `parse_food_log` refuses this one.

These three skip such a file from now on, name it with the missing column in their output, and go on with the other exports. `analyze` still stops for a file it is asked to analyse. The file stays in `exports/`, so it is complete again as soon as the reader knows the new name.

## 6. Changes to Every Answer

The rules of the server design (`2026-12-23-workout-mcp-server-design.md`, §6) stay. New:

- **The last line names each kind of data by itself**, in all six tools and their "nothing found" errors: `Data has arrived up to: workouts Mon 5 Jan 2026, nutrition Sun 4 Jan 2026.` The nutrition day is the last one any export covers. A kind without data is named: `no nutrition data yet`.
- Nutrition questions work without any Watch Workout in the index, and the other way round.
- **Calories:** calories eaten, their target and MacroFactor's expenditure are shown. Calories burned in a workout still never are.
- The server's instructions also describe nutrition and trends, and the two states of a day without food figures.
- Nutrition, meals and trends run from the oldest to the newest day. `list_workouts` stays newest first.

## 7. The Three Tools

All are read-only. All parameters are optional. Periods include both ends, and "today" is Berlin's.

### 7.1 `get_nutrition(start_date, end_date, group_by)`

`group_by`: `day` (default), `week` or `month`.

```
Nutrition from Tue 30 Dec 2025 to Mon 5 Jan 2026, by day. Targets in brackets.
Date            | Calories    | Protein   | Fat     | Carbs     | Expenditure | Weight  | Trend weight | Steps | Note
Tue 30 Dec 2025 | 2050 (2200) | 128 (140) | 70 (75) | 227 (241) | 2410        | 80.4 kg | 80.6 kg      | 8120  |
Wed 31 Dec 2025 | 2310 (2200) | 141 (140) | 82 (75) | 252 (241) | 2408        | –       | 80.6 kg      | 10450 |
Thu 1 Jan 2026  | –           | –         | –       | –         | 2405        | –       | 80.5 kg      | 6200  | no food logged
…
Sun 4 Jan 2026  | 900 (2200)  | 55 (140)  | 30 (75) | 102 (241) | 2402        | 80.1 kg | 80.4 kg      | 2100  | partly logged, steps so far
Mon 5 Jan 2026  | –           | –         | –       | –         | –           | –       | –            | –     | no data
Average         | 2180 (2200) | 135 (140) | 76 (75) | 239 (241) | 2406        | 80.3 kg | 80.5 kg      | 8260  |

Not in the averages of calories, macros and targets: Thu 1 Jan 2026 (no food logged), Sun 4 Jan 2026 (partly logged). Steps leave out Sun 4 Jan 2026.
No data: Mon 5 Jan 2026.
Data has arrived up to: workouts Mon 5 Jan 2026, nutrition Sun 4 Jan 2026.
```

With `week` or `month`, each row is an average per day, and a column says how many days with full food logs are behind it:

```
Week of                 | Days   | Calories    | Protein   | …
Mon 29 Dec 2025         | 5 of 7 | 2180 (2200) | 135 (140) | …
Mon 5 Jan 2026 (so far) | 0 of 1 | –           | –         | …
```

- **Without dates:** by day the last 7 days, by week this week and the 3 before it, by month this month and the 5 before it. Only an end: the same length up to it. Only a start: up to today.
- **Whole weeks and months:** with `week` or `month`, the period is widened to whole ones, up to today at most. A week's row then has the same figures whatever period was asked for. The first line gives the dates used.
- **Weeks** run Monday to Sunday. The one that contains today is marked `so far`, and so is the current month.
- **Which days count:**

| Figure | Days in the average |
| -- | -- |
| Calories, protein, fat, carbs, targets | Days with food, without partly logged ones |
| Expenditure, weight, trend weight | Every day that has the figure |
| Steps | Every day that has them, without unfinished ones |

- **Days left out are named**, neighbouring days with the same reason as one range.
- **At most 50 rows.** The newest stay, and a line says how many earlier ones are missing and which dates to ask for. The averages still cover the whole period, and the line says so.
- A period without any data is a readable error that names the nearest days with data.

### 7.2 `list_meals(start_date, end_date)`

```
Sun 4 Jan 2026, partly logged
Time  | Food          | Amount | Calories | Protein | Fat | Carbs
08:10 | Test Porridge | 250 g  | 310      | 12      | 6   | 50
12:45 | Test Lasagne  | –      | 590      | 43      | 24  | 52
Total |               |        | 900      | 55      | 30  | 102

– as an amount: MacroFactor doesn't store the weight of meals logged from a photo.
Data has arrived up to: workouts Mon 5 Jan 2026, nutrition Sun 4 Jan 2026.
```

- **Without dates:** the latest day with food. **Only one of the two dates:** that one day, since "What did I eat on Tuesday?" is the usual question.
- At most 7 days. More is a readable error.
- **All entries are shown** (picked by the user). Only the 40,000 characters limit the answer, not the 50 entries: a normal week has more than 50 entries, and even a full one takes only about a quarter of the characters. If it is ever too long, whole days go, and the answer names them.
- **Photo meals:** MacroFactor stores 100 g for them whatever their size (`macrofactor.is_placeholder_weight`). The amount is shown as a gap, not as 100 g.
- A day without food is named as `no food logged` or `no data`. If a day has calories but no export has its entries, the answer says that.
- The total is the sum of the entries. It can differ a little from `get_nutrition`, which prefers MacroFactor's own daily figure.
- Fiber, vitamins and minerals are not shown.

### 7.3 `get_fitness_trend(metrics, start_date, end_date, group_by)`

`metrics`: `vo2max`, `resting_heart_rate`, `trend_weight`. Without it, all three. `group_by`: `week` (default) or `month`.

```
Fitness trend from Mon 14 Jul 2025 to Mon 5 Jan 2026, averages by week
Week of                 | VO₂max | Resting HR | Trend weight
Mon 14 Jul 2025         | 41.2   | 58         | 82.0 kg
Mon 21 Jul 2025         | –      | –          | 81.9 kg
…
Mon 5 Jan 2026 (so far) | 42.0   | 57         | –

VO₂max in ml/kg/min, resting heart rate in bpm. Both exist only on days with a Watch Workout.
Weeks without a figure: VO₂max 9 of 26, resting heart rate 9 of 26, trend weight 1 of 26.
Data has arrived up to: workouts Mon 5 Jan 2026, nutrition Sun 4 Jan 2026.
```

- **Without dates:** the last 6 months, which is 26 weeks or 6 months with the current one. Weeks and months are whole ones, as in §7.1.
- **VO₂max and resting heart rate:** the watch file holds the latest values before the workout started, not those of the day it was exported (checked in BAR-130), so an old workout exported late still has its own. Per day, the value from the last Watch Workout that has one. Then the average of the week's or month's days.
- **Trend weight:** from MacroFactor, the average of the days that have one.
- A week without a figure has a row with gaps, and a line counts these weeks for each metric: Claude left them out of its own table in the live check, and with them a week that had a figure. The server's instructions also ask for every row that has one. At most 50 rows, as in §7.1.
- A metric without any value in the period is named. If none has one, that is a readable error.

## 8. Logs

The rules of both earlier designs stay. New for MacroFactor files:

- A log line names an export by its key, because the key has only dates and a hash. A key of any other form is logged as its hash.
- Missing columns are logged by name, since those names are ours. Unknown columns and sheets are only counted, since their names come from the file.
- Food names, amounts, calories and body figures are never logged.

## 9. Build

- The `ingest` package now also holds the app's MacroFactor reader, and only the modules of `omni_pilot` it needs. The `server` package holds none.
- The build's checks of modules and packages cover `omni_pilot` too.
- `requirements.txt` doesn't change, and the app never imports the cloud package.
- **Memory of `ingest`:** starts at 512 MB and is chosen by the measured rebuild.

## 10. Tests

All data is made up. No test talks to AWS.

- **Reader:** the time a file was made, also when it has none (two reads give the same result).
- **Archiver:** two quick shares, the same file twice, a file `analyze` already uploaded, every kind of unreadable file, strength-only.
- **Merging:** every order of several exports gives the same rows, and so does a rebuild. Empty cells, both Food Log fallbacks (exactly 5% more and just over), a stale Food Log, equal dates with different times, no time in the file, a missing column, a strength-only export.
- **Marks:** exactly 70% and just under, a marked day in the middle of the history, a marked day completed by a later export (also one without a Food Log), an export with only `Quick Export` calories, unfinished steps, an export made just after midnight.
- **Tools:** each default, whole weeks and months, `so far` on a Sunday and a Monday, every kind of day without figures, which days count, 50 and 51 rows, 7 and 8 days of meals, photo meals, a real zero, each readable error, an index with only one kind of data.
- **Never in an answer:** calories burned, vitamins and minerals, coordinates.
- **Never in a log:** food names, figures, unknown column names.
- **Integration:** two quick shares, a newer export with empty cells and a strength-only export, from the upload to the answer over HTTP.
- **Existing behaviour:** the app's tests pass unchanged, except the one that has `update-mapping` stop for a renamed column. New ones: the three users of all exports skip a file with a renamed column and name it, and `analyze` still refuses it.

### Live check

Only after the user has approved the diff and the deploy:

1. Deploy `ingest` and `server`, then run `make rebuild-index` right away.
2. Note the rebuild's run time and memory use in BAR-148, and choose the memory of `ingest` by them.
3. Copy one real export that isn't in `exports/` yet to `macrofactor/macrofactor.xlsx`, because the phone uploads to the old bucket until BAR-151. Check that it arrives in `exports/` and in the index.
4. Ask about the last days, one day's meals and a trend in Claude. Compare the days with MacroFactor.
5. Read the logs of both functions for anything that shouldn't be there.

**Results (2026-12-24):**

- **Rebuild:** right after the deploy, every workout and export was indexed. It took 22.9 s and at most 117 of 512 MB, so `ingest` stays at 512 MB.
- **A new export:** copied to `macrofactor/macrofactor.xlsx`, it was in `exports/` with the same bytes and in the index within a few seconds.
- **The merge:** the daily rows and the number of entries per day in the live index equal those of a separately written merge of all real exports.
- **Logs:** one line per job, with the export's key and nothing else from the file. The server's lines hold no figure or date.
- **The new tools:** run on a copy of the live index, they name days without food and leave them out of the averages. Asked through Claude, `get_nutrition` and `get_fitness_trend` answered, and the user found the figures right. `list_meals` hasn't been asked through Claude yet.

## 11. Documentation

- **README:** the new questions, and what happens to an export from the phone.
- **CLAUDE.md:** the merge rules, the new tools, tables and triggers, the build, and how the skills treat a file with a renamed column.

## 12. Calls Made in This Document

Not decided by BAR-144, BAR-148 or the user so far. Each can be changed without touching the rest.

1. A file with a cell the reader refuses goes to `archive/unreadable/` (§4).
2. The 5% rule needs a Food Log at least as new as the calories (§5.2).
3. An export with an incomplete Food Log replaces no complete day (§5.3).
4. The 70% rule looks at each export's last day, not only at the newest day (§5.4). Told to the user, no objection.
5. Unfinished steps are marked and left out of averages (§5.5). Told to the user, no objection.
6. Expenditure is averaged over all days, not only over days with food. In the real files the difference was too small to matter (§7.1).
7. Weeks and months are always whole ones (§7.1).
8. `list_meals` with one date shows that one day (§7.2).
9. Photo meals show no amount (§7.2).
10. The food skills and `update-mapping` skip an export with a renamed column instead of stopping (§5.7).
11. A day logged with 0 calories counts as a day with food (§5.2).

## 13. Left to the Builder

- Module, table, column, function and test names, and how ranks are stored.
- How the reader and the 70% rule are shared with the app, as long as the app's results don't change.
- The exact wording of answers, errors and tool descriptions, within sections 6 and 7.
- How the shared part of the answers is changed so that whole days can be left out as whole workouts are today.
