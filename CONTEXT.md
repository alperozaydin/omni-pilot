# Omni Pilot

Personal health data backend, nutrition analysis pipeline, and remote MCP server.

## Language

**Watch Workout**:
A single workout recorded by Apple Health / Apple Watch and exported by `My Workouts` as an `ExportDocument` JSON (cardio, walks, or Watch-tracked strength).
_Avoid_: Apple Health activity, watch session

**Strength Session**:
A single lifting session logged in MacroFactor's `Workout Log` (exercises, sets, reps, load, and RIR).
_Avoid_: lifting workout, MacroFactor workout

**Workout Link**:
The match between a Watch Workout and the Strength Session it recorded. Either side can be two records of the same day; both sides stay separate records.
_Avoid_: merge, combined workout

**Workout Entry**:
One training as an answer shows it: a Watch Workout, with the Strength Session that a Workout Link joins to it. A Strength Session without a Watch Workout is none. It counts once in lists and totals.
_Avoid_: training entry, activity, merged workout

**Working Set**:
Any set of a Strength Session that isn't a warm-up, including sets taken to failure. Only Working Sets count in strength figures.
_Avoid_: hard set, real set

**Estimated One-Rep Max (e1RM)**:
The load one could lift once, estimated from a Working Set's load, reps and RIR. Given only for sets of at most 12 reps including RIR, and never for exercises done without load or with load added to body weight.
_Avoid_: max, 1RM, PR

**Zone 3+ Time**:
The time a Watch Workout spent in heart rate zone 3 or above, with zones numbered 1 to 5 as in the Fitness app.
_Avoid_: hard minutes, intensity minutes

**Daily Nutrition Log**:
One day's summary row from MacroFactor's `Quick Export` (calories, macros, expenditure, scale weight, trend weight, and targets).
_Avoid_: daily summary, quick export row

**Food Enrichment**:
Finding the nutrients of each logged food name, by matching it to a USDA food or to the user's own recipe.
_Avoid_: food indexing, food sync

**Food Catalog**:
The read-only view of all logged foods with the nutrients Food Enrichment found for them, as the Health Index holds it.
_Avoid_: food DB, nutrient cache

**Micronutrient Analysis**:
Working out the intake of vitamins, minerals, omega-3 fats, fiber and amino acids from the logged foods and the Supplement Stack, and comparing it with the Reference Ranges.
_Avoid_: nutrition analysis, micro report

**Supplement Stack**:
The supplements the user takes every day, with their daily amounts. There is only the current one, which also counts for past days.
_Avoid_: supplements config, supplement log

**Reference Ranges**:
The user's personal target and upper limit for each nutrient.
_Avoid_: nutrient targets, RDA config

**Averaging Period**:
The number of fully logged days over which a nutrient's intake is averaged before it is compared with its target. It depends on how well the body stores the nutrient.
_Avoid_: window, date range

**Health Index**:
The cloud query store that the remote MCP server reads, built from the Raw Archive, the user's own config files and the app's food files.
_Avoid_: query DB, summary cache

**Upload Inbox**:
Where raw exports arrive from the phone. Short-lived: nothing may rely on a file staying there.
_Avoid_: landing zone, staging, uploads folder

**Raw Archive**:
The permanent, unmodified copy of raw exports, from which the Health Index can always be rebuilt. Only a Deletion Notice takes a Watch Workout out of it.
_Avoid_: backup, history bucket

**Deletion Notice**:
The phone's message that a Watch Workout was deleted in Apple Health. It erases the workout from the Raw Archive and the Health Index, and is kept so that the workout never comes back. A file that only disappears from the Upload Inbox is none.
_Avoid_: tombstone, delete request, cleanup

**Ingest Check**:
The daily comparison of the Upload Inbox, the Raw Archive and the Health Index. It processes what is missing, looks up foods that have no nutrients yet, and tells the user what still needs them.
_Avoid_: health check, monitor, reconciliation

**Open Problem**:
Something the Ingest Check could not repair, with the data and the days it affects. It stays open until a later check finds it solved, or finds another cause for it.
_Avoid_: error, incident, alert
