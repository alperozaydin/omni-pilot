# Technical Specification: The Daily Ingest Check

**Document Version:** 1.0
**Date:** 2026-12-25
**Status:** Approved
**Implements:** BAR-150 (part of BAR-144, the remote health MCP server)
**Related:** BAR-140 (what is reported and why), BAR-146 (ingest), BAR-148 (nutrition), BAR-149 (strength), BAR-151 (go-live)

Terms are the ones in `CONTEXT.md`. All examples here are made up.

---

## 1. Intent

Files can get lost between the phone and Claude's answers: an event that never arrives, a run that fails, a phone app that stops uploading, a MacroFactor export nobody shared in time. Today nobody notices. MacroFactor only exports about the last two months, so some of these gaps can never be filled later.

Every morning the Ingest Check processes what is missing. If something is still wrong afterwards, the user gets one email that says what happened and what to do. No email means that all is well.

**Goals**

- Most problems solve themselves, without the user.
- At most one email per run, and none when nothing is new or due.
- If the check fails or doesn't run, AWS emails the user without our code.
- Claude's answers mention an open problem in one short line, only when it affects the question.

**Non-goals:** loading the history and switching the bucket (BAR-151), a "solved" email, an `onFailure` destination, dismissing a problem by hand, checking the app's own data files.

**What would make this a failure:** an email every day about the same thing, silence although data is lost for good, a warning about a normal rest from lifting, or health values in an email, a log or the public repo.

## 2. Approaches

**How an answer knows about open problems**

1. **The check stores each problem with the data and the days it affects, and the server compares them with the question** (picked). One place decides what is a problem.
2. **The server works it out from the Health Index.** It can't: files that failed or can't be read aren't in the index.

**How the check finds what is missing**

1. **Compare by content, then run the Archiver's and Indexer's own code for the rest** (picked). S3's ETag is the same for the same bytes, in the inbox and in the archive, so most files need no download.
2. **Run the Archiver over every file in the inbox each morning** (suggested in BAR-140). The same result, but it downloads everything daily. It stays the fallback: a file whose ETag isn't found is simply processed again, which does no harm.

## 3. What the Real Data Showed

Checked on a copy of the real Health Index and 48 real exports.

- Quick Export has a row for every day it covers, also for days without food. So "exported but not logged" and "never arrived" are easy to tell apart.
- With these rules, the first email today would name one problem: no Watch Workout for 7 days, because the phone still uploads to the old bucket. There is no gap in the last 60 days of nutrition, and every Strength Session has its Watch Workout.
- The last year had six breaks of 5 days or more between workouts. Each gives an email that says it may just be a rest week.

## 4. When It Runs

- **On a schedule:** every day at 8:00 Berlin time, an hour before the daily food review.
- **By command:** `make ingest-check`, with the user's AWS login. It waits for the result and prints what was repaired, the open problems and whether an email was sent.
- Both send `{"command": "check"}` to the `ingest` function. It runs one job at a time, so nothing else changes the archive or the index meanwhile, except `analyze`, which writes to `exports/`.
- "Today" is the day in Berlin.

## 5. Repair

In this order:

1. **Upload Inbox.** All versions of all files under `workouts/`, `manual/` and `macrofactor/` that arrived in the last 60 days, also overwritten and deleted ones that S3 still keeps. The Archiver processes each version whose content isn't in the Raw Archive yet. Folder markers and `.check` are ignored.
2. **`archive/unreadable/`.** Every file is tried again, however old it is, so a code fix reaches it. If it can be read now, it is archived like an upload. The copy under `archive/unreadable/` stays, because nothing may be deleted, but it is no longer a problem.
3. **Health Index.** The whole Raw Archive and the alias file are compared with what the index holds, whatever their age.
   - The index is missing, broken or outdated: rebuild it.
   - The index holds a file that is no longer in the archive (such as a deleted alias file): rebuild it.
   - More than 20 files are missing from it: rebuild it, which is faster than one by one.
   - Otherwise: index each missing or changed file.

One file that fails never stops the others. The check doesn't wait for the S3 events that its own copies cause: it indexes them itself, and the later runs find nothing to do.

If S3 can't be listed, the check itself fails (§9). If only the index can't be built, that is a problem to report, and the problems that come from the index's content stay as they were at the last check.

## 6. Problems

Worked out after the repair, from what is still wrong.

| Problem | Open when | Email |
| -- | -- | -- |
| A file still can't be archived or indexed, the alias file is broken, or the index can't be built | the check's own try failed | weekly |
| A known MacroFactor column is missing | an export with a day in the last 60 days lacks it | weekly |
| No Watch Workout | the last one is 5 days old or older, or there is none | weekly |
| MacroFactor data is missing | a day that is 30 to 60 days old lacks it (§6.1) | weekly |
| Strength Session without a Watch Workout | the session is 2 to 60 days old (§6.2) | once |
| A file can't be read | it is under `archive/unreadable/` and still can't be read | once |
| Unknown MacroFactor columns or sheets | any export in the index has them | once |

- **Weekly:** on the first day, then 7 days after the last email that named it, until it is solved.
- **Once:** only in the first email. The problem stays known, so it isn't emailed again.
- A missing column is solved by a code fix and the rebuild that comes with it. Until then the export's data stays incomplete, even when a later export has the column again.
- **Not reported:** strength-only exports, days that were exported but not logged, and a strength Watch Workout that MacroFactor will never have.

### 6.1 Missing MacroFactor data

It counts days without data, not days since the last upload.

- **Nutrition is missing** for a day without a Daily Nutrition Log. A day that only has food logged ahead, in an export made before it, is missing too.
- **Strength data is missing** for a day with a strength Watch Workout whose sets are missing because no export covers the day, or none that covers it has a later session. These are the reasons `get_workout` already gives, from the same code. A day without lifting is never missing.
- **One reminder for all days together,** with one weekly rhythm, so a new day doesn't cause a new email every morning.
- The email names the days and the date the export has to start from, which is the earliest of them.
- A day counts until it is 60 days old. The email says from when on the earliest day can't be exported any more. If that comes before the next weekly email, it says that this is the last reminder about it.

**Known limit:** if the user stops logging strength in MacroFactor for good, the strength workouts after the last logged session are reminded of until they are 60 days old. MacroFactor's strength data can lag behind its food data by weeks, so the check can't tell the two apart.

### 6.2 Strength Session without a Watch Workout

Reported per day, and only if no strength Watch Workout of that day is without a link. If one is left over, both sides have arrived and only their durations differ.

## 7. The Email

Plain text through Amazon SNS. The day in the subject and text is written as in the answers.

```
Subject: Omni Pilot: 1 new problem, 1 still open

NEW

A Watch Workout uploaded on Mon 5 Jan 2026 can't be read.
  What to do: Export that workout again from My Workouts.

STILL OPEN

Nutrition is missing for Tue 2 Dec 2025 to Thu 4 Dec 2025.
  What to do: Share a MacroFactor export that starts on Tue 2 Dec 2025 or earlier.
  After Sat 31 Jan 2026, Tue 2 Dec 2025 can no longer be exported.
```

- **It is sent** only if a problem is new or a weekly one is due. It then lists the new problems and all weekly problems that are still open, also those that aren't due. Being listed starts their week again.
- **What to do,** per problem:

| Problem | What to do |
| -- | -- |
| File can't be archived, or index can't be built | Ask Claude Code in the omni-pilot repo to look at it. Gives our own error text, and for a file that isn't archived the day S3 deletes its last copy |
| File can't be indexed | The same. The file is safe in the archive |
| Alias file broken | Correct `exercise_aliases.yaml` and upload it again. Gives the reason |
| Column missing, unknown columns | Ask Claude Code to adapt the reader |
| No Watch Workout | It may just be a rest week. Otherwise open My Workouts on the phone |
| MacroFactor data missing | Share an export that starts on the given day |
| Session without a Watch Workout | Export that day's workout from My Workouts by hand |
| File can't be read | Watch Workout: export it again. MacroFactor: share a new export |

- **What it never holds:** health values, file names from the phone, names of exercises, sessions or foods. Known columns are named. Unknown ones are only counted, with their sheet: in a shifted sheet, a food's name could stand where a column's name belongs.
- **A file is named** by what it is and the day it was uploaded, a file in the Raw Archive also by its key, by the rules that already apply to logs.
- **An address that isn't confirmed gets nothing,** but SNS accepts the message anyway. So before sending, the check asks SNS whether a confirmed address exists. If not, sending failed.
- **If sending fails,** the problems are stored as open but not as emailed, and the run fails. AWS tries it again, and so does the next morning's check. A doubled email is possible when storing fails right after sending; a lost one isn't.

## 8. Open Problems in Answers

`index/status.json` holds when the check ran and every open problem: its kind and ID, since when it is open, when it was last emailed, a short text for answers, and which data it affects on which days. It is a file of its own, so it works when the index is broken. If it is missing or broken, the check starts with an empty one, so open problems may be emailed once more.

Every answer that ends with the line on how current the data is gets one more line before it, if a problem affects the asked data on the asked days. That includes "nothing found" errors.

```
Open problem: a Watch Workout uploaded on Mon 5 Jan 2026 can't be read, so it may be missing here.
Data has arrived up to: …
```

| Problem | Affects | Days |
| -- | -- | -- |
| Watch Workout can't be read, archived or indexed | workouts, strength | the day of the upload and the day before |
| Export can't be read, archived or indexed | nutrition, strength | from the last day of nutrition that has arrived to the upload; nothing once a later export has arrived |
| Alias file broken | strength | all |
| Known column missing | nutrition or strength, by its sheet | the days of the export |
| No Watch Workout | workouts, strength | from the day after the last one |
| MacroFactor data missing | nutrition or strength | the missing days |
| Session without a Watch Workout | workouts | that day |
| Index can't be built | everything | all |
| Unknown columns | nothing | – |

- **Which days a question is about:** the period of the answer. For the latest workout, from its day to today, since a newer one could be missing. For one workout by ID, its day.
- **By tool:** the workout tools ask about workouts, and also about strength when a strength workout is shown or listed. `get_nutrition` and `list_meals` ask about nutrition. `get_fitness_trend` asks about what its metrics come from. The strength tools ask about strength. `get_training_summary` asks about workouts and strength.
- The strength tools and the training summary already name sessions without a Watch Workout, so they don't get a second line about them.
- **Several problems** share the one line. After three, the rest is counted.
- **A status older than 2 days is ignored,** so a test run before the go-live leaves no stale warnings, and a check that stopped can't mislead. The alarm covers that case.
- The server's instructions tell Claude to pass an open problem on in one sentence, and still to answer the question.
- If the status can't be read, the answer comes without the line.

## 9. When the Check Itself Fails

- At the very end, the check writes a "finished" line to the log. A CloudWatch alarm goes off when there was none for 26 hours, whether the check failed or never ran. AWS then emails the user through the same topic.
- CloudWatch looks back somewhat further than the 26 hours, so the email comes 26 to about 29 hours after the last finished check. One late check doesn't set it off.
- A failed run is tried twice more by Lambda.

**Known limit:** the alarm uses the same address. If it were unsubscribed, both would be silent. That is why confirming it in the console matters (§11).

## 10. AWS

All in the ingest stack.

- **Topic** for emails with `OMNI_PILOT_ALERT_EMAIL` as its subscriber. The budget keeps its own emails.
- **Schedule** with EventBridge Scheduler in the time zone `Europe/Berlin`, so summer time needs no change.
- **Alarm** on a metric counted from the "finished" lines.
- **One switch** in the repo, `CHECK_SWITCHED_ON` in `infra/app.py`, turns on the schedule and the alarm's emails together. It is off until BAR-151. The command works either way.
- **The role** may additionally list the bucket's object versions, publish to the topic and read the topic's number of confirmed subscribers. Still no delete.
- The server's role doesn't change: it may already read `index/`.
- **Cost:** within the free tier (one alarm, one metric, a few emails). Checked after the deploy and noted in BAR-150.

## 11. Confirming the Address

In the README: don't click the link in Amazon's email, which anyone who opens a later email's unsubscribe link, also a mail scanner, could undo. Copy the link, open the subscription in the SNS console, choose "Confirm subscription" and paste it. Unsubscribing then needs an AWS login.

## 12. Logs

The rules of the earlier designs stay. Each repaired or failed file gets the line it would get in a normal run. The check ends with one line of its own: outcome, how many files were repaired, how many problems are open, whether an email was sent. Problems are logged by kind only.

## 13. Tests

All data is made up, and "today" is given. No test talks to AWS. `moto` fakes S3. SNS is faked by hand, because `moto` never counts a confirmed subscription.

- **Repair:** a lost event; an overwritten and a deleted upload; 60 and 61 days; a file that is already archived isn't downloaded; an unreadable file that a fix makes readable; a missing, broken and outdated index; a deleted alias file; 20 and 21 missing files; one failing file between others; an S3 error while listing.
- **Problems:** every row of §6 on the last day without and the first day with a problem, and solved again. Everything that isn't reported.
- **Missing data:** a strength-only export doesn't cover nutrition; days that expire one after the other; the last reminder; a week without lifting; each reason for missing sets.
- **Emails:** new, still open, not due, due after 7 days, once; two runs on one day; the subject; no confirmed address; a failed send, then a good one; none of the forbidden content.
- **Status:** missing, broken, older than 2 days, not readable.
- **Answers:** every tool with a problem inside and just outside its period, and of another kind of data; errors; several problems; the 40,000 characters.
- **Command:** each result and exit code.
- **Stack:** topic, schedule with time zone, alarm, switched on and off, role without delete.
- **Integration, over HTTP:** a broken file causes one email and is mentioned only in answers it affects; a file whose event got lost is picked up; a strength-only export causes no email.

### Live check

Only after the user has approved the diff and the deploy:

1. Deploy `ingest` and `server` with the switch off. The user confirms the address (§11).
2. `make ingest-check`. It should send one real email about the missing Watch Workouts, and a second run right after should send none.
3. Ask Claude about the last workout: the answer mentions the problem. A question about nutrition doesn't.
4. Turn the alarm's actions on by hand, set the alarm off, wait for the email and turn them off again.
5. Read the logs. Note the run time and the alarm's cost in BAR-150.

**Results (25 Dec 2026):**

- Both stacks are deployed, with the schedule and the alarm's emails switched off.
- The first `make ingest-check` found nothing to repair and sent one email, about the missing Watch Workouts. A second run right after found the same problem and sent none.
- The answer about the last workout had the line about the open problem, an answer about nutrition didn't. Both were asked through Claude's connector.
- The runs took 1.5 and 0.7 seconds and at most 128 of the 512 MB. The logs hold only what they may.
- Each run looks again at a few older uploads whose newer version is already archived, as expected (§2).
- The alarm's test email was sent, and its emails are switched off again. The metric counted both finished checks. AWS evaluates an alarm over more than a day only about once an hour, so it is slow to go back to OK.
- The user confirmed the address with the link in the email, not as in §11, and is fine with it. So an email's unsubscribe link works without an AWS login.
- There is one alarm and one custom metric, which is within the free tier.

## 14. Documentation

- **README:** what the emails mean, confirming the address, `make ingest-check`.
- **CLAUDE.md:** the new modules, the command, the switch, the invariants.
- **CONTEXT.md:** Open Problem.

## 15. Calls Made in This Document

Not decided by BAR-140, BAR-144 or BAR-150. The user approved 1 to 8.

1. Strength data is only missing for a strength Watch Workout (§6.1).
2. One reminder for all missing days, and being listed restarts the week (§6.1, §7).
3. No confirmed address counts as not sent (§7).
4. Unknown columns are counted, not named (§7).
5. The 60 days limit the Upload Inbox and the missing days, not the Raw Archive (§5).
6. A missing, broken or outdated index is rebuilt by the check (§5).
7. The server ignores a status older than 2 days (§8).
8. One switch in the repo for schedule and alarm (§10).
9. A missing column stays open for exports of the last 60 days, even if a later export has it (§6).
10. More than 20 missing files lead to a rebuild (§5).
11. The days a broken file affects are guessed from its upload (§8), because its own date can't be read.

## 16. Left to the Builder

- Module, function and test names, the form of `index/status.json`, and how the tools get the problems.
- The exact wording of emails and lines, within §7 and §8.
