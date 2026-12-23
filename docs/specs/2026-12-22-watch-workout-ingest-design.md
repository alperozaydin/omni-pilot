# Technical Specification: Watch Workouts Are Archived and Indexed in the Cloud

**Document Version:** 1.0
**Date:** 2026-12-22
**Status:** Approved
**Implements:** BAR-146 (part of BAR-144, the remote health MCP server)
**Related:** BAR-131 (bucket), BAR-135 (Health Index), BAR-139 (humidity bug), BAR-141 (packaging)

Terms are the ones in `CONTEXT.md`. All examples here are made up.

---

## 1. Intent

A Watch Workout file that lands in `omni-pilot-data` under `workouts/` or `manual/` is kept unchanged forever and can be queried shortly after, without anyone doing anything. Today these files are deleted after a few days, and nothing can answer questions about them.

This is the first cloud code, so it also brings the base for the later tickets: the cloud package, the `ingest` function with its build, the ingest stack, the private deploy values and the test setup.

**Goals**

- The unmodified file is in the Raw Archive before anything else happens with it.
- The Health Index depends only on what is in the Raw Archive, never on the order of arrival.
- One command rebuilds the Health Index.
- The app (`omni_pilot`) and the iPhone copy don't change.

**Non-goals:** MacroFactor files, `exercise_aliases.yaml`, Workout Links, the MCP server, the Ingest Check, the email topic, the phone's IAM user (BAR-147 to BAR-151).

**What would make this a failure:** an older export replacing a newer one, a workout missing from the index without any trace, health data in a log or in the public repo, or `analyze`, `pull` or `push` losing access to their files.

## 2. Approaches

1. **One way to add a file** (picked). A rebuild starts with an empty index and adds every archived file with the same code as a normal upload. "A rebuild equals file-by-file indexing" then follows from the structure. It reads each file one by one, which is fast enough for a few hundred files.
2. **A separate bulk loader for rebuilds.** Faster, but a second path that can give different results.
3. **Changing the existing index when the schema changes.** Ruled out by BAR-144: no migrations.

What an index row holds follows BAR-135: columns for figures, JSON for nested parts.

## 3. The Cloud Package

`src/omni_pilot_cloud/`, next to the app. It may import `omni_pilot`, never the reverse. It uses the `boto3` that Lambda includes.

The function picks the job from the event:

| Event | Job |
| -- | -- |
| S3 event, key under `workouts/` or `manual/` | `archive` |
| S3 event, key under `archive/workouts/` | `index` |
| `{"command": "rebuild"}` | `rebuild` |
| Anything else | The run fails with a clear message |

- Keys in S3 events are URL-encoded and are decoded first.
- One event can hold several files. Each is processed, and the run fails at the end if any of them failed.
- `workouts/.check` and keys ending in `/` (folders made in the console) are ignored.

## 4. Archiver

1. Read the exact object version named in the event.
2. Read only `workout.id` and `exportedAt` from it.
3. Write the unmodified bytes to `archive/workouts/<workout.id>.json`, with `exportedAt` as object metadata.

**Newest `exportedAt` wins**

- The two are compared as points in time, because the text carries a UTC offset.
- Nothing archived yet: write only if still absent. Archived copy is as new or newer: do nothing. Archived copy is older: write only if it is unchanged since the look.
- When S3 refuses a conditional write, look again, with up to 3 new attempts. Then the run fails and Lambda tries again.
- An archived object without readable metadata is compared by the `exportedAt` inside the file.

**Unreadable files**

- A file goes unchanged to `archive/unreadable/<SHA-256>.json` when it isn't JSON, has no `workout.id`, or has no `exportedAt` with a UTC offset.
- `workout.id` is opaque text, but it becomes a file name. Anything except letters, digits, `-`, `_` and `.` makes the file unreadable.
- It is written only if absent, so a second try makes no copy. The original key is stored as metadata for the later Ingest Check.
- This isn't a failed run.

## 5. Indexer

### 5.1 One file

1. Read the current archived file, not the version in the event: the archive always holds the newest.
2. Read `index/health.sqlite`. If it is missing, can't be opened or has another `schema_version`, do a full rebuild instead.
3. If the index already holds this exact file (same ETag), stop without writing.
4. Replace all rows of the workout in one transaction.
5. If the file can't be indexed, remove the rows of an older export of this workout, write the index back and then fail. That export is no longer in the archive, and a rebuild would leave the workout out too.
6. Write the index back only if it is unchanged since step 2. Otherwise start again from step 1, with up to 3 new attempts.

### 5.2 Full rebuild

- It lists `archive/workouts/` and adds each file to an empty index, then writes it under the same condition as above.
- A file that can't be indexed doesn't stop the others. It is logged by its key and left out.
- An S3 error stops the rebuild, and the old index stays. Otherwise a short network problem would write an index with holes.
- A file whose `workout.id` doesn't match its key counts as one that can't be indexed. Otherwise two files could fight over one row.
- **By command:** the result has the number of indexed files and the keys that failed.
- **Because of a changed schema:** the run fails only if the file it was started for failed.
- A changed schema is noticed at the next file or command, not at the deploy. After such a deploy, run `make rebuild-index`.

### 5.3 What the index holds

Everything in the file except `series`, `routes` and `conventions`. Only the tables this ticket fills are created; later tickets add theirs and raise `schema_version`.

| Table | Content |
| -- | -- |
| `index_meta` | `schema_version` |
| `indexed_sources` | archive key, ETag and `exportedAt` of every indexed file |
| `watch_workouts` | one row per workout: ID, local date, start and end (as in the file and in UTC), activity type, durations, indoor, distance, average and maximum heart rate, effort, weather, elevation, speeds, METs, the athlete's values, source, device, archive key; JSON for statistics, splits, events, metadata, heart rate after the workout, data notes |
| `watch_workout_zones` | one row per zone: metric, zone number, limits, seconds, where the zones come from |
| `watch_workout_steps` | one row per entry of `activities`: position, type, start, end, duration; JSON for statistics, zones, events, metadata |

- **Local date:** the day of `workout.start` in the file's own offset.
- **Zone number:** index in the file + 1, also inside the steps' JSON.
- **Distance:** the first distance type with a total above zero, in the order the watch app uses for its file names.
- **Steps:** every workout has at least one `activities` entry, so one row doesn't mean an interval run. The tools decide (BAR-147).
- **No time of indexing** is stored. Two indexes built from the same archive then have the same rows and can be compared directly.

### 5.4 Reading values

- Required: `workout.id`, `exportedAt` and `workout.start`. Anything else may be missing and becomes `NULL`, never zero.
- The app writes unusable numbers as the texts `NaN`, `Infinity` and `-Infinity`. They become `NULL` in a column and `null` inside JSON.
- Any other wrong type is an error that names the field, never its value. The file then isn't indexed.
- **Humidity above 100 is divided by 100** in both places: `weather.humidityPercent` and `metadata.HKWeatherHumidity`. The archived file stays as it is.

## 6. Logs

- One JSON line per file or command, always with the job, the outcome and the duration.
- **File names from the phone are never logged,** because they contain the activity and the distance. The log has the folder with the export date, the start of the content hash, and the workout ID. An archived file is named by its key only if that is a UUID, otherwise by the key's hash: someone may have copied a phone file straight into the archive.
- Error messages can contain values from the file. The function therefore logs the kind of error and the place in the code, and fails with a message of its own.
- Kept 30 days.

## 7. AWS

### 7.1 Data stack (changed)

- `omni-pilot-app` may read and write only `food_db.json`, `food_mappings.yaml`, `custom_foods.yaml` and `exports/`, and still list the whole bucket.
- Files under `workouts/` and `manual/` expire after 30 days. Old versions under `index/` expire after 3 days. The existing 30-day rule for all old versions stays; where two rules overlap, S3 uses the shorter one.

### 7.2 Ingest stack (new)

- **Function** `omni-pilot-ingest`: Python 3.14, ARM, one run at a time, 15 minutes, 512 MB to start with (BAR-148 measures it with real exports).
- **Triggers:** new objects under `workouts/`, `manual/` and `archive/workouts/`. The bucket is referred to by name, so neither stack needs the other. CDK adds a small helper function of its own that sets up the triggers.
- **Role:**

| Action | Where |
| -- | -- |
| List | the bucket |
| Read, also by version | `workouts/`, `manual/`, `macrofactor/`, `archive/`, `exports/`, `index/`, `exercise_aliases.yaml` |
| Write | `archive/`, `exports/`, `index/` |
| Delete | nothing |

  Listing is needed from the start: a rebuild lists the archive, and without it S3 answers 403 instead of 404 for a missing file.
- **Budget:** $5 a month for the account, with emails at $3 actual, $5 actual and $5 forecast.

### 7.3 Private values

`infra/deploy.env` (gitignored, with `infra/deploy.env.example` in the repo) holds `OMNI_PILOT_ALERT_EMAIL`. A missing or empty value, or one still set to the example's placeholder, stops the build and is named. Hostname and zone ID follow in BAR-147.

## 8. Build and Commands

- **Build:** packages of the dependency group `ingest` in their locked versions for Linux ARM, plus the cloud package, compiled with unchecked hashes. No Docker. Two builds give identical files.
- The group holds `openpyxl` and `pyyaml` from the start. This ticket doesn't use them, but `pyyaml` is compiled, so the build for ARM is proven now and not in BAR-148.

| Command | What it does |
| -- | -- |
| `make infra-diff`, `make infra-deploy` | Build first, then handle all stacks. `STACK=<name>` picks one |
| `make rebuild-index` | Starts the rebuild with the user's AWS login, waits, prints the counts and any failed keys. Exit code 1 if something failed. Says so if the function is busy |
| `make test-cloud` | Runs the cloud tests and the stack tests |

- `make test` stays as it is, without cloud packages.
- `make sync-iphone` leaves out the cloud package and its tests. `requirements.txt` gets no new packages.

## 9. Tests

All data is made up. No test talks to AWS; `moto` fakes S3 with conditional writes and versions.

- **Archiver:** both orders of arrival; two copies at once; a repeated event; different UTC offsets; every reason for an unreadable file, twice; `.check`; a version that was overwritten meanwhile.
- **Indexer:** every value of a complete made-up file is found in the index; optional parts missing; `NaN`; humidity in both places, with the archived file unchanged; any order gives the same rows, and so does a rebuild; a write conflict; a missing, broken and outdated index; one bad file in a rebuild.
- **Handler:** the job for every kind of event; several files in one event; no file name, activity, distance or value in any log line or error.
- **Stacks:** the generated templates: function, triggers, role without delete, log retention, lifecycle rules, the app's tighter policy, budget; a missing private value.
- **Build:** two builds are identical and contain compiled code.
- **Integration:** made-up files go into the fake bucket, and `ingest` runs for every event AWS would send.
- **App:** nothing in `omni_pilot` or the skills' scripts imports the cloud package.

### Live check

Only after the user has approved the diff and the deploy:

1. Deploy both stacks. Check `pull`, `analyze` and `push` with the app's key right away, since its policy got tighter.
2. Copy a few real Watch Workouts from the old bucket to `workouts/`. The phone uploads to the old bucket until BAR-151, so nothing arrives by itself before that.
3. Check the Raw Archive (same bytes), the Health Index and the logs.
4. Run `make rebuild-index` and compare the rows before and after.

## 10. Documentation

`CLAUDE.md` (cloud package, commands, stacks, invariants) and `README.md` (the new commands and `deploy.env`), without private values.

## 11. Left to the Builder

- Module, column and test names, and how the modules share the S3 calls.
- The exact wording of messages and log fields, within section 6.
- How the build script is written, as long as `make` runs it.
