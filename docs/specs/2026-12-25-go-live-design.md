# Technical Specification: Go-Live with the New Bucket

**Document Version:** 1.0
**Date:** 2026-12-25
**Status:** Approved
**Implements:** BAR-151 (last part of BAR-144, the remote health MCP server)
**Related:** BAR-131 (bucket switch), BAR-137 (history), BAR-150 (Ingest Check), BAR-122 (manual uploads)

Terms are the ones in `CONTEXT.md`. This repo is public, so personal figures and the old bucket's name are left out. Results of the checks that hold such figures go into BAR-151.

---

## 1. Intent

The cloud backend is built, but the phone still uploads to the old bucket. After this, new files arrive by themselves, questions cover the whole history, and the daily Ingest Check watches over it.

**Goals**

- The phone uploads to `omni-pilot-data` with a key that can only do that.
- `workout-review`, the daily food review, the custom-foods skill and `analyze` keep working.
- The history is complete, and that is checked against Apple's Fitness app.
- The Ingest Check runs every morning.

**Non-goals:** a backfill script (§2), uploading manual exports from the app (BAR-122), other changes to `workout-review`.

**What would make this a failure:** uploads that land where nothing reads them, a scheduled review that logs old workouts or stops without anyone noticing, or a daily email about something that is only a setup step.

## 2. Approaches

**Loading the history**

1. **No script: load the few remaining files with the existing code** (picked). All Watch Workouts of the year's zip are in the Raw Archive since BAR-149, with the same bytes. Only a few MacroFactor exports are missing. Loading old workouts again stays manual until BAR-122 ships.
2. **The reusable script of BAR-151.** One command for zips and exports that lists mismatches, but code and tests to maintain for a job that is nearly done.

**Order**

1. **Step by step** (picked). `workout-review` first, then the phone, then the daily check, each confirmed before the next. It needs two deploys.
2. **All in one sitting,** as in BAR-151. One deploy, but everything waits for the phone, and a failure has several possible causes. The reason for one sitting is gone: the new bucket already has every workout of the old one and a newer MacroFactor export.

Switching on the daily check first was ruled out. It would only report missing workouts until the phone uploads again.

## 3. What Changes in the Code

- **A second IAM user, `omni-pilot-phone`,** in the data stack. It may write under `workouts/`, `manual/` and `macrofactor/`, and delete only under `workouts/`. It can't read or list. The stack creates no access key and prints the user's name.
- **`CHECK_SWITCHED_ON = True`** in `infra/app.py`, only in step 3.
- **README and CLAUDE.md:** the phone's user and key, and the check as switched on.

Tests on the stack's template: each user has exactly its own rights, neither has a key or a console login, and `omni-pilot-app` is unchanged.

## 4. Step 1: Before the Phone

1. Deploy `OmniPilotData`, after the user has seen the diff and agreed.
2. The user deletes the old phone key in the console. A forgotten setting then shows as an upload error in the app.
3. **`workout-review`:**
   - It reads the new bucket, `manual/` as well as `workouts/`, and still uses one copy per `workout.id`: the one with the newest `exportedAt`.
   - An unattended run logs only workouts that started in the last 30 days. Older ones are logged when asked for in a chat.
   - Claude changes the copy on the Mac and packs it, and the user uploads it on claude.ai. Right after that, Claude updates the prompt of the scheduled task and nothing else in the task.
   - Then one run by hand. It has to reach the new bucket and must not log anything twice.
4. **Missing MacroFactor exports:** the one in the old bucket and those in the iCloud folder go straight to `exports/`, under the name `macrofactor.export_key` gives them and only if it is absent. They don't go through `macrofactor/`, where an old file would replace the current one that `workout-review` reads.

## 5. Step 2: The Phone

1. The user connects the iPhone by cable and unlocks it, and the app is reinstalled.
2. The user makes the access key of `omni-pilot-phone` in the console and types bucket, region and key into the app. The key goes nowhere else, also not into a chat. The app's check has to say "Connected".
3. Workouts recorded since the last upload should arrive by themselves, because the app keeps its list of exported workouts. If some don't, the user exports them as a zip, and Claude archives them with `archive_upload`.
4. The user shares a new MacroFactor export with the longest range and all data. It is also the test of that way in.
5. Claude is asked about the new workout and the new nutrition days.

## 6. Step 3: Checks and Go-Live

**History.** One full rebuild first, with its run time noted. Then:

| Check | How |
| -- | -- |
| Against the Fitness app | The user counts November 2026 per type, before seeing our figures. It has to equal the Raw Archive and the Health Index |
| Against `My Workouts` | The app's count per type for the last 365 days equals the Health Index for the same days |
| Older workouts | Every workout in the iCloud folder is in the Raw Archive |
| Older exports | Every MacroFactor file of the iCloud folder and the old bucket is in `exports/` |
| MacroFactor | The Health Index has at least the Strength Sessions and food days counted in BAR-130 |
| Gaps | Days that no export covers say "no data" |

A mismatch is explained before the next step.

**Go-live**

1. Turn the switch on and deploy `OmniPilotIngest`, after the user has seen the diff and agreed.
2. Run `make ingest-check` right away, or the alarm goes off before the first morning.
3. The next morning: the scheduled check has finished, and the food review and `workout-review` have run. One `analyze` run works too.
4. The user asks one question each about a workout, strength, nutrition and a trend, spread over the web, iPhone, Watch, Claude Code and Antigravity, so that every client and every topic is covered.

BAR-151 also asks to confirm the first day with two Strength Sessions and two Watch Workouts of similar length. The history has none (BAR-149), so there is nothing to confirm.

## 7. If Something Goes Wrong

- **`workout-review`:** the old skill file and prompt are kept, and the old bucket isn't touched, so both can be put back.
- **The phone:** files wait in the app until an upload works. A new key can be made at any time.
- **The daily check:** the switch goes back off with one deploy.

## 8. Afterwards

- The user deletes the iCloud folder when all checks have passed.
- The old bucket and its user are deleted after 30 days, with the user's go-ahead. A Linear issue with that date keeps track of it, so BAR-151 can be closed.

## 9. Calls Made in This Document

The user picked both approaches in §2. These are proposals:

1. The user is called `omni-pilot-phone` (§3).
2. The old phone key goes first, not last (§4).
3. The app's count is compared for the last 365 days, not for the dates of the zip, because the app's menu has no fixed dates (§6).
4. Topics and clients are spread, instead of every topic on every client (§6).
5. The old bucket gets its own Linear issue (§8).

## 10. Results

**25 Dec 2026:**

- **The phone's user** is deployed. The app was installed from another Mac, says "Connected", and its check left its trace in the new bucket. The user also deleted the old phone user, not only its key.
- **The app fills in the old bucket and key by itself** in its S3 settings, and both have to be replaced. A key made under the wrong user gives `AccessDenied`.
- **`workout-review`:** the skill and the prompt are updated. The prompt of the live task had a paragraph that the copy on the Mac lacked, so the new text was built from the live one. A run by hand loaded the new skill, read only the three folders and logged nothing twice.
- **MacroFactor:** the four missing exports are loaded. MacroFactor offered only single months, so the new export came as two files, one right after the other. Both were archived and indexed within seconds, and Claude answered with the new days.
- **History:** a full rebuild took 45 seconds and gave the same counts as before. The month counted in the Fitness app matches the index for every type. Every workout of the year's zip and every older export is in the archive and the index, Strength Sessions and food days reach the counts of BAR-130, and days without an export say "no data".
- **The daily check** is switched on, and one run finished right after the deploy. The alarm is OK.
- **The app's menu** shows the same number of workouts for the last 365 days as the index. It was compared as a total, not per type.
- **Questions:** the user asked Claude on the different clients, and all of them answered.

**Still open:** the first new workout from the phone (none was recorded since the last upload), the first scheduled check, and one run each of the food review and `analyze`.
