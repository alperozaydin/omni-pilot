# Technical Specification: Ask Claude About Strength, with Workout Links

**Document Version:** 1.2
**Date:** 2026-12-24
**Status:** Approved
**Implements:** BAR-149 (part of BAR-144, the remote health MCP server)
**Related:** BAR-130 (real files), BAR-135 (Health Index), BAR-136 (tools), BAR-138 (Workout Links), BAR-147 (MCP server), BAR-148 (nutrition and trends)

Terms are the ones in `CONTEXT.md`. All examples here are made up.

---

## 1. Intent

The user asks "How was my last strength session?" and sees sets, load, reps and RIR next to heart rate, zones and effort. "Am I getting stronger?" gets one line per exercise.

The two halves come from different places. The watch records heart rate, MacroFactor holds the sets, and neither knows the other. This part joins them.

**The Watch Workout is the source of truth** (decided by the user). Every training has one, and MacroFactor adds the sets to it. A Strength Session without a Watch Workout is not a training of its own.

**Goals**

- One training is one Workout Entry and counts once. It always has a Watch Workout.
- Every exercise is compared with the last time it was done, in load and in reps. Names of sessions and programs play no part in it, because they change.
- A link is made only when it is clear. Otherwise the answer says why the sets aren't linked.
- Missing sets are named with the real reason, never shown as zero. They never hold back the rest: heart rate, zones, duration and effort are always shown.
- No set gets lost because a newer export leaves out an exercise.
- The same files give the same sessions and links, in any order and after a rebuild.

**Non-goals:** emails and open problems (BAR-150), the full history and the phone's switch (BAR-151), correcting a link by hand, a tool for the active program, any change to `analyze` or `workout-review`.

**What would make this a failure:** heart rate shown next to the wrong session, "not logged" about a session that was logged, a warm-up in a strength figure, a trend made from too little data, or real exercise names and figures in a log or in the public repo.

## 2. Approaches

**Where sessions are merged and linked**

1. **The Indexer merges and links each file as it arrives, the tools only read** (settled in BAR-135 and BAR-138, and how nutrition works). Every tool sees the same links. A changed rule needs a new `ingest` and a rebuild, which takes under half a minute today.
2. **Link when asked.** A changed rule needs only a new server. But each of five tools would depend on the matching code, and the Ingest Check (BAR-150) needs the links without a tool.

**How sets look in `get_workout`**

1. **One row per exercise** (picked by the user). Short enough for the Watch.
2. **One row per set.** Easier to scan for a single set, but up to 44 rows for the longest real session.

## 3. What the Real Files Showed

Checked on 54 real exports with 44 different Strength Sessions. These points shape the rules below.

- **MacroFactor's strength data can lag behind its food data.** Seven exports lack sessions that a later export has for days they cover, one of them seven sessions over almost three weeks. The missing ones were always the newest: no export lacked a session older than its own last one.
- **Exports drop sets.** Two sessions have fewer sets in some exports than in others.
- **Exercises get renamed**, also inside sessions that were exported before.
- **Session names hold the program** (`Test Program (Lower A)`), and both changed several times.
- **The exercises are enough to recognise the same workout.** Among all 44 sessions, the last one that shares at least half of the exercises was always of the same kind, also across renamed programs. Where a session had none, its exercises really were a new mix.
- **The muscle-group sheets lag** behind the log by up to three sessions in the same file.
- Every set has reps, every set except warm-ups has RIR, and sets without load have an empty cell. A muscle group without sets has an empty cell too, never 0.

## 4. What Runs When

| New object | Job |
| -- | -- |
| under `exports/` | Merge nutrition as today, and now sessions, muscle groups and the program (§5). Link the dates of its sessions (§6) |
| under `archive/workouts/` | Index as today, then link the workout's date. If a newer copy moved to another date, link the old date too |
| `exercise_aliases.yaml` | Replace the aliases (§5.4) |

`make rebuild-index` does all three with the same code. One new S3 trigger, for the alias file. The roles don't change: `ingest` may already read it. `SCHEMA_VERSION` goes up, so the server asks for a rebuild until `make rebuild-index` has run.

## 5. Indexer: Merging

An export's rank is the one of the nutrition design (§5.1 there).

### 5.1 Strength Sessions

- **Key:** date, duration in seconds, and the position among sessions with the same date and duration. The name isn't part of it, so a renamed program doesn't create a second session.
- **Which version wins, as a whole with its sets:** the one with the most sets, then the highest rank.
- **Missing columns:** an export whose Workout Log lacks a column that sets need (`Workout`, `Weight (kg)`, `Reps`, `RIR`) never replaces a session from a complete one. Without `Date`, `Workout Duration`, `Exercise` or `Set Type`, its sessions are left out: they couldn't be told apart, or warm-ups would count. The missing column is stored as a finding, as today.
- **Order within a day:** the order in the highest-ranked export that has the session. It matters for pairing (§6) and for the answer.
- **Name:** `Test Program (Lower A)` is stored as program and session name, `Lower A`. Without brackets at the end, the whole text is the session name. It is only shown, never compared.
- **Known limit:** when the duration of a session is changed in MacroFactor, or the session is deleted there, the old one stays. The same limit as for a deleted day of food.

### 5.2 Muscle groups

Per date and muscle group: sets and volume. A day is replaced as a whole. The highest total of sets wins, then the highest rank. The volume is stored but never shown.

### 5.3 Active program

One snapshot, from the highest rank that has one. No tool shows it.

### 5.4 Renamed exercises

`exercise_aliases.yaml` lies in the bucket next to the other personal files. The user uploads it with their own AWS login. The repo has only `config/exercise_aliases.example.yaml`, with made-up names.

```yaml
# current name: its old names
Test Row (Cable):
  - Test Row
  - Old Test Row
```

- Names are compared without regard to upper and lower case, and without the superset ending. The index keeps the names from the file. Aliases are applied when reading.
- **Broken:** it isn't valid YAML, doesn't have this form, lists an old name twice, or uses a current name as an old one. Then no names are joined, the run counts as failed, and every other file is indexed as usual. The error never repeats a name.
- Without the file, no names are joined. Deleting it takes effect at the next rebuild, because S3 only reports new objects.

## 6. Workout Links

Worked out again for a whole date, from the merged tables, each time a file touches it.

**Who takes part:** Watch Workouts of traditional and functional strength training, and all Strength Sessions of the date. "Matches" means at most 300 seconds apart, using the watch's active time and MacroFactor's duration. A record without a duration matches nothing.

1. **One to one.**
   - Two records that match each other and nothing else are linked.
   - Two Watch Workouts and two sessions that all match are paired in order: the earlier workout with the session listed first.
   - If only one way of pairing two and two fits, that one is used.
   - Any other group with several possible matches stays unlinked.
2. **Totals, for what matched nothing in step 1.**
   - One Watch Workout against two sessions added together.
   - Two Watch Workouts against one session: their active times added together, or the time from the first start to the last end.
   - A total is linked only if none of its records also fits another total.
3. **Everything else stays unlinked.** Stored with it: the reason (`too far apart` or `more than one possible match`) and the candidates, which are the unlinked records of the other side that day.

### When a strength workout has no sets

| Situation | Answer |
| -- | -- |
| An export covers the day and also has a later session | Not logged in MacroFactor |
| An export covers the day but has no later session | MacroFactor's strength data doesn't reach past this day yet |
| No export covers the day | No MacroFactor export for this day yet |
| The day has sessions that are linked to no workout | Not linked, with the reason and the candidates |

**This changes the ticket.** It has no second row and says "Not logged" as soon as an export covers the day. With the real files, that would have been wrong for seven sessions at once (§3). An export covers the days from its earliest to its latest date in any sheet. This is looked up when asked, because a later export can change it without touching the day.

### A session without a Watch Workout

**This changes the ticket too.** Such a session is no Workout Entry, has no ID, and is never "the latest workout". Its sets don't count in any figure. It stays in the index, so it counts as soon as its Watch Workout arrives.

So that nothing goes missing without a word, the strength tools say in one line how many sessions of the period they left out, and their dates.

## 7. Changes to Every Answer

- **The last line names strength too:** `Data has arrived up to: workouts Mon 5 Jan 2026, nutrition Sun 4 Jan 2026, strength sessions Sat 3 Jan 2026.` The strength day is the one of the latest session in any export.
- **Sets** are written as `kg × reps @ RIR`: `20 × 10 @2`, or `15 @2` without load. A table's title explains it. Load has up to two decimals, without zeros at the end.
- **Warm-ups** are never in a figure. `get_workout` says how many there were.
- The server's instructions also describe strength, sets, e1RM and the reasons of §6. They tell Claude to group sessions by their exercises (such as lower or upper body) when the user asks for that, and not by their names.
- **Missing strength data is mentioned to the user** (decided by the user). The instructions tell Claude: when an answer says that a strength workout has no sets because an export is missing or doesn't reach the day, say so in one sentence, and still answer the question with what the watch recorded. This differs from the last line, which Claude mentions only when it matters.

## 8. Existing Tools

### 8.1 `get_workout`

The parameters and what they find stay as they are. A strength workout now has its sets.

```
Strength training, Mon 5 Jan 2026, 09:00 to 09:52
ID: TEST-1

Average heart rate: 128 bpm
Zone 3+ Time: 4:10
Duration: 47:00 active, 52:00 from start to end
Effort: 7 of 10, your rating

Lower A (Test Program), 47:40 in MacroFactor. 4 warm-up sets not shown.
Working Sets as kg × reps @ RIR. Change: heaviest load and all reps against the last time.
Exercise     | Superset | Working Sets                       | e1RM    | Last time                                        | Change
Test Squat   | SS1      | 22.5 × 9 @2, 22.5 × 8 @1           | 30.8 kg | Thu 1 Jan 2026: 20 × 10 @2, 20 × 9 @1            | +2.5 kg, −2 reps
Test Push-Up | SS1      | 15 @2, 14 @1, 12 @0                | –       | Thu 1 Jan 2026: 15 @2, 12 @1                     | +14 reps, +1 set
Test Curl    |          | 10 × 10 @1                         | 13.7 kg | –                                                | first time

Heart rate zones (limits Apple used)
…

Last 5 before this one with at least half of the same exercises
Date           | Session | Duration | Avg HR | Zone 3+ | Effort | Sets | Reps | ID
Thu 1 Jan 2026 | Lower A | 46:10    | 126    | 3:30    | 6      | 4    | 46   | TEST-0

Data has arrived up to: …
```

- **Last time** is the last earlier linked session that has the exercise, whatever that session was called. So a new mix of exercises still gets a comparison for each exercise.
- **Change** always gives load and reps: the heaviest load, all reps of the Working Sets together, and the number of sets when it differs. `same load` and `same reps` are written out. Without load, only reps and sets.
- **The last 5** share at least half of all exercises the two workouts have together. If there is none, one line says so. A strength workout without sets is compared with all strength workouts, as today.
- **One Watch Workout for two sessions:** both sessions with their sets, and one line: `Heart rate, zones and effort cover both sessions.` The last 5 look at the exercises of both.
- **Two Watch Workouts for one session** are one Workout Entry. The ID of either shows it, with the figures of each one after the other, never mixed.
- **Without sets:** everything the watch recorded is shown as usual, and directly below the first figures one line gives the reason (§6). When an export is missing or doesn't reach the day, the line also says what to do: `Sets, reps and load are missing: no MacroFactor export for this day yet. Share a new export to add them.` If the day has sessions that aren't linked, their sets are shown below it, without a comparison: `Not linked: the durations are too far apart. This day has: Lower A, 30:10.`

### 8.2 `list_workouts`

- One line per Workout Entry. The type of a strength workout shows its sessions: `Strength training: Lower A + Upper A`.
- A `Note` column, only when a row needs it, holds the short reason for missing sets: `not logged in MacroFactor`, `no strength data yet`, `no export yet`, `not linked`.
- **Two Watch Workouts in one entry:** active time and Zone 3+ Time are added, average heart rate is weighted by active time, and both efforts are shown (`6 / 7`).

`get_workout_series` stays as it is.

## 9. New Tools

Read-only. Parameters are optional unless marked. Periods include both ends.

### 9.1 `get_strength_progress(start_date, end_date)`

```
Strength from Mon 6 Oct 2025 to Sun 4 Jan 2026. Best sets as kg × reps @ RIR, e1RM in brackets.
First 4 weeks: Mon 6 Oct 2025 to Sun 2 Nov 2025. Last 4 weeks: Mon 8 Dec 2025 to Sun 4 Jan 2026.
Exercise     | Sessions | Best, first 4 weeks  | Best, last 4 weeks     | Change                                 | Last done
Test Row     | 12       | 20 × 10 @2 (28.0 kg) | 22.5 × 9 @2 (30.8 kg)  | +2.5 kg, −1 rep, e1RM +2.8 kg (+10%)   | Sun 4 Jan 2026
Test Push-Up | 9        | 12 @1                | 15 @2                  | +3 reps                                | Sat 3 Jan 2026
Test Curl    | 3        | –                    | 10 × 10 @1 (13.7 kg)   | not enough data                        | Sat 3 Jan 2026
```

- **Change** always gives the load and the reps of the two best sets, and the e1RM when both have one.
- **Without dates:** the 13 weeks up to the last day with a linked session.
- **The period is cut to the days that have sessions.** Exports arrive days or weeks apart. Counted up to today, the last 4 weeks would often be half empty.
- **Under 8 weeks:** the two windows would overlap. The answer then shows each exercise's best set of the period, without a change, and says that the period is too short to compare.
- **All exercises are shown**, the most recently done first. At most 50, and the rest are counted.
- In the real files, 9 of 24 exercises have sets in both windows of the default period. The others were started or dropped in between and say `not enough data`, which the ticket asks for.

### 9.2 `get_exercise_history(exercise (required), start_date, end_date)`

```
Test Row, 12 sessions from Mon 6 Oct 2025 to Sun 4 Jan 2026. Sets as kg × reps @ RIR.
Date           | Session | Working Sets          | Reps | Best set   | e1RM    | ID
Mon 6 Oct 2025 | Upper A | 20 × 10 @2, 20 × 9 @1 | 19   | 20 × 10 @2 | 28.0 kg | TEST-7
…
Also logged as: Old Test Row.
```

- **Without dates:** the 26 weeks up to the exercise's last session. Oldest first, at most 50 rows: the newest stay, and a line says how to get the rest.
- **Only a full name gets figures**, the current or an old one. Case, spaces and punctuation don't matter. Anything else is an error with the closest matches (at most 10) and when each was last done, even if only one is close.
- When no set has an e1RM, a line says why: no load, load on top of body weight, or more than 12 reps.

### 9.3 `get_training_summary(start_date, end_date, group_by)`

`group_by`: `week` (default) or `month`.

```
Training from Mon 15 Dec 2025 to Mon 5 Jan 2026, by week
Week of                 | Workouts | By type                               | Active time | Zone 3+
Mon 15 Dec 2025         | 5        | Running 2 (14.20 km), Strength 3      | 4:10:00     | 1:02:00
…
Mon 5 Jan 2026 (so far) | 1        | Strength 1                            | 47:00       | 4:10

Working Sets per muscle group, as MacroFactor counts them (a secondary muscle gets half a set)
Muscle group | 15 Dec | 22 Dec | 29 Dec | 5 Jan
Quads        | 10     | 12.5   | 11     | –
…
MacroFactor has no muscle-group figures yet for the session on Mon 5 Jan 2026, so its sets are missing above.
```

- **Without dates:** this week and the 3 before it, or this month and the 5 before it. Weeks and months are whole ones and marked `so far`, as in `get_nutrition`.
- **Distance** is given per type. A total over runs, swims and walks would say nothing.
- **Workouts** are Watch Workouts, so sessions without one don't count (§6). MacroFactor gives muscle groups only per day, so they count for the days that have a linked session.
- Muscle groups without a set in the whole period are left out. A week with sessions but no figures has a gap, a week without sessions 0.
- At most 50 weeks or months, as in `get_nutrition`.

## 10. Calculations

| Figure | How |
| -- | -- |
| Working Set | Every set whose type isn't `Warm-Up Set` |
| e1RM | `weight × (1 + (reps + RIR) / 30)`, for sets with load of at most 12 reps including RIR. Never for names starting with `Weighted`. A set without RIR has none |
| Best set | The highest e1RM. Without any: the heaviest, then the most reps. Then the higher RIR, then the earlier set |
| Change since last time | The difference of the heaviest load, of all reps together, and of the number of sets |
| Change over a period | The difference in load and in reps between the two best sets, and in e1RM (kg and percent) when both have one |
| Same workout | Shared exercises ÷ all different exercises of the two workouts, at least one half. Only Working Sets count, after applying aliases |
| First and last 4 weeks | The first and the last 28 days of the period |

The name that counts for `Weighted` is the one after applying aliases.

## 11. Logs and Privacy

The rules of the earlier designs stay. New: names of exercises, sessions and programs, loads and reps are never logged, and neither is anything from the alias file. MacroFactor's volume never appears in an answer.

## 12. Tests

All data is made up. No test talks to AWS.

- **Merging:** every order of several exports gives the same rows, and so does a rebuild. A dropped exercise, a renamed program, two sessions with the same duration, each missing column, equal sets with different ranks, a strength-only export.
- **Muscle groups and program:** highest total, then rank; an export without them.
- **Aliases:** none, valid, each way of being broken, a change, a rebuild with a broken file.
- **Links:** every rule at exactly 300 and 301 seconds; two and two with all, one and no way of pairing; both kinds of total; a total that fits twice; no duration; both strength types; other types ignored; links before and after the second file arrives; a workout that moves to another date.
- **Reasons:** each row of the table in §6, also when only a later export changes the reason. With each of them, heart rate, zones, duration and effort are still in the answer, also when the index has no export at all.
- **Comparison:** last time in another session, a renamed session, a renamed exercise, first time, more and fewer sets, load up with reps down; exactly half of the exercises and just under.
- **Sessions without a Watch Workout:** in no list, count or figure, named in the strength tools, and counted once the workout arrives.
- **Calculations:** 12 and 13 reps including RIR, no load, `Weighted`, no RIR, warm-ups that would be the best set, ties.
- **Tools:** defaults, each kind of entry, both IDs of an entry with two Watch Workouts, paging, exactly 8 weeks and one day less, unclear names, 50 and 51 rows, only one kind of data in the index.
- **Never in an answer:** volume, calories burned, coordinates. **Never in a log:** names or figures.
- **Integration, over HTTP:** a Watch Workout and an export of the same day give one entry; the same files in any order give the same answers; a strength-only export updates strength and leaves nutrition alone.
- **Stack:** the new trigger, unchanged roles. **Build:** each package holds exactly the modules it imports.

### Live check

Only after the user has approved the diff and the deploy:

1. Compare the merged sessions and links with a separately written merge of the real exports.
2. Deploy `ingest` and `server`, then run `make rebuild-index`. Note its run time and memory in BAR-149.
3. **Copy the strength Watch Workouts of the last months into the Raw Archive**, as was done with ten files for BAR-147. The bucket has only two so far, and only linked sessions count, so there would be nothing to compare before BAR-151.
4. The user looks at the list of possible renames, decides which are real, and uploads the alias file.
5. Ask Claude about the last strength session, one exercise, the progress and the last weeks. The user compares them with MacroFactor and the Fitness app.
6. Read the logs of both functions.

**Results (25 Dec 2026):**

- The merged sessions, sets, muscle groups and program were the same as in the separate merge, for three random orders of the exports.
- Instead of only the last months, the user had the whole year of Watch Workouts copied into the Raw Archive, by the Archiver's own rule (`archive_upload`, reading from the zip).
- Every Strength Session in the bucket is linked: nearly all one to one, at most 171 seconds apart, and two Watch Workouts with two sessions each. Two workouts for one session, and two and two on one day, haven't happened yet.
- The index built file by file, while the workouts arrived one after the other, had exactly the same rows as after `make rebuild-index`. The rebuild took 41 seconds, and no run used more than 132 of the 512 MB.
- One exercise had been renamed. The alias file joins its history.
- `get_workout` and `list_workouts` were asked in Claude. The three new tools were run with the same code on the live index, because an open chat keeps its old list of tools.
- The logs hold only what they may.
- Still open: the user compares the figures with MacroFactor and the Fitness app.

## 13. Documentation

- **README:** the new questions, the alias file and how to upload it.
- **CONTEXT.md:** a Workout Entry always has a Watch Workout.
- **CLAUDE.md:** the merge and link rules, the new tables and tools, and that strength data can lag behind an export's dates.

## 14. Calls Made in This Document

Not decided by BAR-144 or BAR-149. Each can be changed without touching the rest.

1. "Not logged" needs a later session in the export (§6). Told to the user, no objection.
2. The same workout is one that shares at least half of the exercises (§8.1). The user asked for a comparison by exercises; the half comes from the real files.
3. Sessions without a Watch Workout are left out everywhere, also of progress, and named in one line (§6). The user decided to ignore them.
4. Progress periods end at the last session, not today (§9.1). Told to the user, no objection.
5. Under 8 weeks, the best sets are still shown (§9.1).
6. A partial exercise name never gets figures, even with one match (§9.2). Told to the user, no objection.
7. Distance per type instead of a total (§9.3). Told to the user, no objection.
8. A record with several possible matches takes no part in totals (§6).
9. A broken alias file joins nothing, instead of keeping the last good version, so a rebuild gives the same index (§5.4). Told to the user, no objection.
10. How two Watch Workouts look in one line of a list (§8.2). This hasn't happened yet.

## 15. Left to the Builder

- Module, table, column, function and test names, and how winners and links are stored.
- The exact wording of answers, errors and tool descriptions, within sections 6 to 9.
