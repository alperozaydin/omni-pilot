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

**Health Index**:
The cloud query store built from raw S3 exports that the remote MCP server reads.
_Avoid_: query DB, summary cache

**Upload Inbox**:
Where raw exports arrive from the phone. Short-lived: nothing may rely on a file staying there.
_Avoid_: landing zone, staging, uploads folder

**Raw Archive**:
The permanent, unmodified copy of raw exports, from which the Health Index can always be rebuilt.
_Avoid_: backup, history bucket

**Ingest Check**:
The daily comparison of the Upload Inbox, the Raw Archive and the Health Index. It processes what is missing and tells the user what still needs them.
_Avoid_: health check, monitor, reconciliation

**Open Problem**:
Something the Ingest Check could not repair, with the data and the days it affects. It stays open until a later check no longer finds it.
_Avoid_: error, incident, alert
