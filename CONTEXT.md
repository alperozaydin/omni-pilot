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
