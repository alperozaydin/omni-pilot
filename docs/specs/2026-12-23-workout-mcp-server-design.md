# Technical Specification: Ask Claude About Watch Workouts

**Document Version:** 1.0
**Date:** 2026-12-23
**Status:** Approved
**Implements:** BAR-147 (part of BAR-144, the remote health MCP server)
**Related:** BAR-132 (login), BAR-133 (hosting), BAR-134 (prototype), BAR-136 (tools), BAR-146 (ingest)

Terms are the ones in `CONTEXT.md`. All examples here are made up.

---

## 1. Intent

The user adds one connector and can ask "How was my last workout?" on the web, iPhone, Apple Watch, in Claude Code and in Antigravity. The figures come from the Health Index within seconds, without starting a skill or attaching a file.

This is the first part of the MCP server, so it also sets the rules every later tool follows: how answers look, size limits, how current the data is, readable errors, login and logs.

**Goals**

- Average heart rate and Zone 3+ Time come first, then the rest.
- The same question gives the same numbers every time.
- Missing data is named as missing, never shown as zero.
- Nobody without a valid token gets anything.
- The six later tools reuse the shared part and add only their own content.

**Non-goals:** sets, reps, load and Workout Links (BAR-149), nutrition and trends (BAR-148), open problems from `index/status.json` (BAR-150), the phone's switch to the new bucket and the full history (BAR-151). The tables of the Health Index don't change.

**What would make this a failure:** a figure for the wrong workout or period without any hint, a gap shown as zero, health data or a token in a log, the hostname in the public repo, or an answer that takes much longer than 3 seconds after a pause.

## 2. Approaches

**How it's built**

1. **The server works everything out when asked, and all tools share one part that writes the answers** (picked by the user). A changed calculation only needs a new server, and the rules for gaps, limits and data age exist once. Slightly more work now.
2. **The Indexer calculates the figures in advance.** The server only looks them up, but every changed calculation means a new `ingest` and a rebuild, and curves for a chosen part of a workout still have to be calculated when asked.
3. **Each tool writes its own answer.** The quickest way to three tools, but the shared rules would exist nine times in the end.

**What an answer looks like**

1. **Short text with small tables** (picked by the user). Units and gaps are in plain words, and it is about a third of the size of JSON for a long interval run. Other programs would find it harder to use.
2. **JSON.** Exact fields, but longer and harder to read.

## 3. How a Request Runs

```
Client → own domain → API Gateway (/mcp only) → server function
  1. check the token            → 401 and stop
  2. get the current Health Index
  3. read rows, calculate
  4. write the answer: content, limits, how current the data is
```

The server is a part of `omni_pilot_cloud`, next to the ingest code. It reads the index with the existing `health_index` module, so both sides agree on tables and `schema_version`.

Settled by the prototype:

- `MCPServer(..., subscriptions=False)`, stateless Streamable HTTP with single JSON answers.
- The hostname is passed as an allowed host.
- The app starts once per Lambda instance, and Mangum runs with `lifespan="off"`. The start-up object must stay referenced: when Python cleans it up, every request fails.
- Both protocol versions work through the SDK (`2026-07-28` and `2025-11-25`).

## 4. Login

- `Authorization: Bearer <token>`, one token per client.
- The check runs before the MCP code sees the request. A missing or unknown token gets a 401.
- AWS holds only SHA-256 fingerprints, one SSM parameter per client under one path (Standard, `SecureString`). The parameter's name is the client's name.
- The server keeps the list for 5 minutes. For an unknown token it looks again right away, at most every 10 seconds per instance. So a new token works within 10 seconds, usually at once, and a removed one stops within 5 minutes.
- If SSM can't be reached, a known token works until the list is 5 minutes old. After that, and for an unknown token that can't be looked up, the answer is a 503, not a 401: the token may be fine, and no request gets in on an outdated list.

**Commands on the Mac** (with the user's AWS login)

| Command | What it does |
| -- | -- |
| `make mcp-token NAME=claude` | Makes a random token, stores its fingerprint and copies the token to the clipboard. Never prints it |
| `make mcp-token-remove NAME=claude` | Removes it. An unknown name is an error |

- **A name that exists is refused.** Overwriting it would cut off a connected client. To replace a token without interruption, create one under a new name (such as `claude-2`), switch the client, then remove the old one.
- If copying to the clipboard fails, the stored fingerprint is removed again, and the command says so.
- Names may have lowercase letters, digits and `-`, at most 50 characters, and start with a letter or digit.

## 5. Reading the Health Index

- The server keeps a copy in `/tmp`. Every tool call asks S3 for the index "only if changed", so a new index is seen at the next call.
- The copy is replaced as a whole and opened read-only.
- **No index, or one the server may not read:** readable error. The two look the same, because the role may not list the bucket and S3 then answers 403 for a missing file.
- **Another `schema_version`, or a broken file:** readable error that says the index has to be rebuilt.
- **S3 can't be reached:** readable error, "try again". The server doesn't answer from an old copy without saying so.

## 6. Rules for Every Answer

- **Text**, sent once. The SDK's second, structured copy of the answer is switched off.
- **How current the data is:** the last line of every answer, and of the "nothing found" errors, is `Workouts have arrived up to Mon 5 Jan 2026.` The day is the date of the newest workout in the index.
- **Missing:** a figure every workout should have (average heart rate, Zone 3+ Time, duration, effort, zones; for runs also distance and splits) is shown as `not recorded`. In tables a gap is `–`. Figures only some workouts have (elevation, weather) are left out when the file has none.
- **Size:** at most 40,000 characters per answer and 50 workouts per list. Splits, steps and curve rows count only towards the characters. What is left out is counted, with the way to get it: whole workouts go first, by their IDs. If a single workout is still too long, the ends of its tables go, and the answer points to `get_workout_series`.
- **Never in an answer:** coordinates, calories burned, verdicts. The tools pick single fields for an answer and never pass on JSON from the index as it is.
- **Times and dates:** a workout's own local time, and the local date it started on. Dates always have the weekday and the year. "Today" and default periods use Berlin time.
- **Periods** include both ends. Only a start: up to today. Only an end: the 4 weeks up to it. If the newest workout has a later date than Berlin's today (recorded in a time zone ahead), a period without a given end goes up to its date.
- **Numbers:** heart rate, power and cadence as whole numbers, distance in km with two decimals, pace as min:s per km (per 100 m for swims), durations as min:s or h:min:s.
- **Names of types** are written out (`Traditional strength training`).

**Errors the user should read** arrive as text and say what to change. That also covers wrong input: a date that isn't one, a start after the end, an unknown type. **A parameter the tool doesn't have** is refused by name; the SDK ignores it by default, and the answer would then be for a period nobody asked about.

**The server's instructions** tell Claude: read-only figures without verdicts, zones as in the Fitness app, how times are written, and to mention how current the data is only when it matters (the data ends before the period asked about, or the user asks about today).

## 7. The Three Tools

All have `readOnlyHint: true`, and all parameters are optional unless marked.

**`type`** accepts the names from the files (`running`, `climbing`) in any upper or lower case, with or without spaces, and `strength` for traditional and functional strength training together. An unknown type is an error that lists the types in the index.

### 7.1 `get_workout(workout_id, date, type)`

| Given | Shows |
| -- | -- |
| nothing | the workout that started last |
| `type` | the last one of that type |
| `date`, also with `type` | every workout of that day, in order |
| `workout_id` | that workout. Together with `date` or `type`: error |

A day without a workout is an error that names the nearest days with one, before and after.

```
Running (8 steps), Mon 5 Jan 2026, 07:00 to 07:41
ID: TEST-1

Average heart rate: 150 bpm
Zone 3+ Time: 21:30
Duration: 40:00 active, 41:00 from start to end
Effort: 7 of 10, your rating
Distance: 7.00 km, average pace 5:43 /km
Elevation gain: 32 m
Weather: 4 °C, 83% humidity

Heart rate zones (limits Apple used)
Zone | bpm              | Time
1    | under 120        | 4:00
2    | 120 to under 140 | 14:30
3    | 140 to under 155 | 10:00
4    | 155 to under 170 | 8:30
5    | 170 and up       | 3:00

Splits
km | Time | Pace     | Avg HR | Max HR | Power | Cadence | Up  | Down
1  | 6:05 | 6:05 /km | 131    | 142    | 215 W | 160     | 6 m | 4 m
…

Steps (3.2.1 = block 3, repeat 2, step 1; the file doesn't name warm-ups or recoveries; Start counts pauses, Time doesn't)
Step  | Start | Time | Distance | Pace     | Avg HR | Max HR | Power
3.2.1 | 26:00 | 1:00 | 0.25 km  | 4:00 /km | 165    | 171    | 310 W
…

Last 5 before this one, same type
Date           | Duration | Avg HR | Zone 3+ | Effort | Distance | Pace     | ID
Sat 3 Jan 2026 | 35:10    | 141    | 6:20    | 4      | 5.80 km  | 6:04 /km | TEST-0
…

Workouts have arrived up to Mon 5 Jan 2026.
```

- **Effort:** the user's rating. Only without one, Apple's estimate, named as such.
- **Splits** are shown for every type whose file has them: per km, and per 100 m for swims. A shorter last split shows its distance; under 10 m it is in meters and has no pace, which would be nonsense.
- **Steps** are shown when a workout has more than one. Their number comes from the position in the file (`WOIntervalStepKeyPath`, counted from 1). Without a position, they are numbered in order. If a workout mixes types, each step shows its own. `Start` is the time since the start of the workout with pauses included, so after a pause it is later than the times of the steps before it add up to. It is what `start_minute` in §7.3 takes, and it's left out when no step has it.
- **Multisport workouts** (`swimBikeRun`) have one distance per sport, and the index holds only the first of them. So they get `Distance: one per sport, see the steps` instead of a figure and a pace, and `–` in tables of workouts.
- **Last 5** are the five of the same kind that started before this one, so looking back at an old workout compares it with its own time. Runs with steps are marked. Until BAR-149 brings session names, all strength workouts count as one kind.
- **Strength workouts** say in one line that sets, reps and load aren't part of the answers yet. Otherwise Claude could conclude that nothing was logged.
- **Zones that cover little of the workout:** if heart rate zones add up to less than 90% of the active time, one line gives the share (`Heart rate zones cover 12% of this workout.`). If they add up to nothing, Zone 3+ Time is `not recorded`. Some dives and swims are like this. In tables of workouts ("Last 5" and `list_workouts`), a Zone 3+ Time of such a workout has a `*` (`0:00*`), and one line under the table explains it: `* Heart rate zones cover less than 90% of this workout, so the real Zone 3+ Time may be longer.` The line is there only when the table has a `*`. Without a known active time there is no mark.
- **Zones Apple didn't store:** `My Workouts` calculates them from today's settings. The table's title says so.

### 7.2 `list_workouts(start_date, end_date, type, cursor)`

Without dates: the last 4 weeks (28 days, including today).

```
62 workouts from Tue 9 Dec 2025 to Mon 5 Jan 2026, newest first. This page: 1 to 50.
Date           | Start | Type              | Duration | Avg HR | Zone 3+ | Effort | Distance | ID
Mon 5 Jan 2026 | 07:00 | Running (8 steps) | 40:00    | 150    | 21:30   | 7      | 7.00 km  | TEST-1
…
12 more. For the rest, call again with start_date=2025-12-09, end_date=2026-01-05, cursor=…
Workouts have arrived up to Mon 5 Jan 2026.
```

- A Zone 3+ Time that zones cover only in part has a `*`, with the line that explains it under the table (§7.1).
- The cursor marks the last workout shown, not a page number, so a workout that arrives in between shifts nothing.
- The note repeats the dates and the type, so the next page has the same period even after midnight.
- No workouts in the period is a readable error.

### 7.3 `get_workout_series(workout_id (required), metrics, start_minute, end_minute)`

`metrics`: `heart_rate`, `pace`, `power`, `cadence`. Without it, all that the workout has. This is the only tool that reads the archived file.

```
Running, Mon 5 Jan 2026, 07:00, ID TEST-1
0:00 to 41:00 of 41:00, averages per 30 s. Paused: 20:00 to 21:00.
From | Avg HR | Pace     | Power | Cadence
0:00 | 112    | 6:20 /km | 205 W | 158
0:30 | 124    | 6:05 /km | 214 W | 160
…
Workouts have arrived up to Mon 5 Jan 2026.
```

- **Minutes** count from the start with pauses included, as in the file and as the steps' `Start` in §7.1. A shorter part gives a finer curve.
- **Rows:** the shortest of 10, 15, 20 or 30 seconds, 1, 2, 3, 5, 10, 15 or 30 minutes that gives at most 120 rows. Longer workouts get longer rows. Above 60 hours, 30-minute rows give more than 120.
- Rows inside a pause are left out, like any row with less than 1 s of active time, and the pauses are named, except those shorter than 1 s (the watch often records one right before the end). A part without any row says why in one sentence (`Nothing to show: the workout was paused during this part.`). If there was a pause before the part, the second line says for how long: `13:47 to 14:47 of 16:47, averages per 10 s. Paused before this part: 0:47.`
- A metric that was asked for but isn't in the file is named as `not recorded`. If none of them is, that is an error.

## 8. Calculations

| Figure | How |
| -- | -- |
| Zone 3+ Time | Seconds of heart rate zones 3 and above, from the index |
| Average pace | Active time ÷ distance |
| Pace of a step | The step's active time ÷ its distance |
| Heart rate and power curve | Average of the samples in the row |
| Pace curve | Active time in the row ÷ distance in the row. No distance: `–` |
| Cadence curve | The file's cycling cadence. Without one: steps in the row ÷ its active minutes (foot sports) |
| End of a curve | The file's elapsed time. Without one: the workout's end minus its start, else the active time, else the last sample of all its curves |
| Pauses | `pause` to `resume`, and `motionPaused` to `motionResumed`, joined; an open one runs to the end |

- The pause rule is the watch app's own. In a year of real files, elapsed time minus these pauses gave exactly the active time every time.
- Distance and steps come as amounts over a stretch of time. An amount counts for the active time of its stretch only, so a pause inside a stretch takes no share: each row gets the part of the amount that falls on its active seconds.
- Pace and cadence count only if the distance or steps are in the workout's own totals. In strength files, for example, the curve only holds walking between stations.
- **Coarse samples:** older swims have one distance for up to several minutes. When a sample is longer than a row, a line says that the figure is an even spread over up to that length.

## 9. Logs

- One JSON line per request: client, tool (or the protocol method for others), outcome, result size, duration. CloudWatch adds the time. One line per refused login, with the reason (missing or unknown).
- Never tokens, parameters, answers or readable error texts.
- An unexpected error is caught by our own code before the SDK sees it, because the SDK logs its full text, which can hold health data. The log gets the kind of error and the place in our code, as in `ingest`. The client gets "Something went wrong on the server".
- API Gateway keeps its own access log, the only place that shows requests refused by the limits: request ID, time, method, status, duration. No IP addresses.
- Both are kept 30 days.

## 10. AWS: The Server Stack

`OmniPilotServer`, on its own like the other two. It refers to the bucket by name.

- **Function** `omni-pilot-server`: Python 3.14, ARM, 512 MB, 30 seconds, at most 10 parallel runs.
- **API Gateway (HTTP API):** only the path `/mcp`, the default `execute-api` address off, 2 requests per second with bursts of 20. The access log format contains the request ID, or the deploy fails.
- **Domain:** the hostname with a wildcard certificate for its parent domain, and a DNS record in the user's hosted zone.
- **Role:** read `index/*` and `archive/workouts/*`, and the fingerprints under the one SSM path. Nothing else: no listing, writing or deleting.
- **Outputs:** names of the function and the logs, not the hostname.

**Private values** in `infra/deploy.env`, with placeholders in the example file:

| Name | Example |
| -- | -- |
| `OMNI_PILOT_MCP_HOSTNAME` | `mcp.example.com` |
| `OMNI_PILOT_HOSTED_ZONE_ID` | the ID of the zone for `example.com` |

The parent domain is the hostname without its first part, so the hostname must be exactly one level below the zone. A missing value, or a hostname that can't be right (such as one with `https://`), stops the deploy and is named without repeating the value. All values are needed for every stack command, because `cdk` always builds all stacks.

## 11. Build and Commands

- A dependency group `server` (`mcp`, `mangum`, `tzdata`) in `pyproject.toml`. `cloud` includes it for the tests. `requirements.txt` doesn't change, and `make sync-iphone` already leaves the cloud package out.
- The build makes one package per function, by the same rules as today: locked versions, Linux ARM, compiled code with unchecked hashes, two builds identical.
- **Each package holds only the modules its function needs.** Otherwise every change to a tool would show up as a change to `ingest` in `make infra-diff`.
- `make infra-diff` and `make infra-deploy` build both packages and handle all three stacks.

## 12. Tests

All data is made up. No test talks to AWS; `moto` fakes S3 and SSM.

- **Tools:** a small made-up index gives the expected answer: latest, by ID, by day, by type, two workouts on a day, the last 5 before an old workout, interval steps, missing figures, zones that cover little, paging with a workout arriving in between, every readable error, an unknown parameter.
- **Never in an answer:** a file with every field the watch app can write, where coordinates and calories have values that can be searched for.
- **Calculations:** pace with and without pauses, amounts across a row's edge, open pauses, row lengths at exactly 120 and 121 rows, coarse samples, samples before the start.
- **Size:** 40,000 characters and 50 entries at and just over the limit; the counts of what is left out add up.
- **Default periods:** around midnight in Berlin, and with a workout recorded in another time zone.
- **Health Index:** a new one is seen at the next call, an unchanged one isn't downloaded again; missing, broken and outdated.
- **Login:** no token, a wrong one, a new one at once, a removed one after 5 minutes, at most one extra look in 10 seconds, SSM down.
- **HTTP:** requests as API Gateway sends them, in both protocol versions; wrong host; several requests to the same instance.
- **Logs:** no token, parameter, figure or error text in any line, also after a crash.
- **Token commands:** only the fingerprint is stored, the token is never printed, an existing name is refused, a failed copy leaves nothing behind.
- **Stack and build:** the generated template, each private value missing, identical builds, and each package holds every module of ours that its function imports.
- **Integration:** made-up files are uploaded, `ingest` runs, and the answer is read over HTTP with a token. A newer export changes the next answer.

### Live check

Only after the user has approved the diff and the deploy:

1. The user fills in the two new values in `infra/deploy.env`.
2. Deploy, create the tokens, and connect Claude and Antigravity. Remove the prototype's connector if it's still there.
3. **Copy about ten real files from the year's export straight into the Raw Archive**, among them two interval runs, easy runs, a walk, a swim and a dive. The bucket has no interval run yet, and nothing arrives by itself before BAR-151. They go to the archive as BAR-151's script will put them, with the Archiver's metadata, and not to `manual/`, so `workout-review` never sees them after the bucket switch.
4. Ask one question on the web, iPhone, Watch, in Claude Code and Antigravity. Compare one easy run and one interval run with the Fitness app.
5. Measure the first answer after a pause (target: at most about 3 seconds).
6. Read the logs of both functions for anything that shouldn't be there.

Until BAR-151, "last workout" means the newest file someone copied. The last line of each answer shows that.

**Results (24 Dec 2026):**

- **First answer after a pause:** 2.6 s from the client's first request to the finished answer, with a cold start of 1.4 s in it. The slowest single request took 1.8 s at the gateway. Later tool calls take about 0.1 s.
- **Clients:** questions were answered in the Claude app, on the Watch (which speaks `2025-11-25`) and in Claude Code, where the connector appeared by itself. Antigravity connects and lists all three tools.
- **Figures:** an easy run and an interval run matched the Fitness app.
- **Real files:** all ten were indexed, each in under a second.
- **Removed token:** an instance that had accepted a token refused it after 6 minutes without a request, without a restart in between.
- **Logs:** no token, health data or parameter in either log.
- **Found and fixed:** the watch often records a pause right before the end, which the curve named as a pause without a length.

## 13. Documentation

- **README:** setup of the connector without the address: where it goes, paste only the token without "Bearer", how to set "Always allow", how to replace a token.
- **CLAUDE.md:** the server, its stack and commands, and the rules of sections 6 and 9 that later tools must keep.

## 14. Calls Made in This Document

Not decided by BAR-144, BAR-147 or the user so far. Each can be changed without touching the rest.

1. The "last 5" are the five **before** the workout shown, not the newest five.
2. Elevation gain and weather are part of `get_workout`, because both change heart rate at the same pace.
3. Splits are shown for every type that has them, not only for runs.
4. Interval steps get their position, not a guess such as "recovery".
5. A share is named when heart rate zones cover less than 90% of a workout.
6. Strength workouts say that sets aren't available yet.
7. An existing token name is refused instead of overwritten.
8. A misspelled parameter is an error.
9. About ten real files are copied into the archive for the live check.

## 15. Left to the Builder

- Module, function and test names, and how the package is split.
- The exact wording of answers, errors and tool descriptions, within sections 6 and 7.
- How the shared part cuts long answers, as long as nothing goes missing without a word.
- How the build picks each function's modules.
