# Technical Specification: Supplements and Targets in S3

**Document Version:** 1.0
**Date:** 2026-12-25
**Status:** Approved
**Implements:** BAR-187 (part of BAR-185, cloud micronutrients)
**Related:** BAR-155 (settings and keys), BAR-189 (the first user of the two files)

Terms are the ones in `CONTEXT.md`.

---

## 1. Intent

The Supplement Stack and the Reference Ranges are local files today, so the cloud and other devices don't have them. They move to S3 as `supplements.yaml` and `reference_ranges.yaml`, so that every place judges nutrients by the same numbers.

**Goals**

- The user edits either file with `make edit-config`, which never saves invalid input.
- The Health Index takes over every change within seconds.
- When a file is missing or invalid, the morning email says so and everything else keeps working.

**Non-goals:** using the files in an answer (BAR-189), API keys (BAR-191), changing what the old `analyze` reads, `pull` and `push`, dated supplements.

**What would make this a failure:** a typo silently changes a verdict later, a broken file stops workouts or nutrition from being indexed, a value from a file ends up in a log or an email, or the index is rebuilt every morning.

## 2. Approaches

1. **Handle both files like `exercise_aliases.yaml`** (picked). Events, repair, rebuild and the way a broken file is reported exist already. The index stores each checked file whole, as JSON, with its state.
2. **The same, with a table per file and a column per field.** More code to map fields in both directions, and nothing would query single fields: the analysis needs the whole file.
3. **The server reads the two files itself.** Ruled out by BAR-185: the server gets no new rights and has no `yaml`.

## 3. Design

### The check

One module without I/O, `src/omni_pilot_cloud/config_files.py`, used by the command and by the ingest function. It turns a file's bytes into its checked content, or raises `FieldError`.

An error text names the line, the field and what is wrong. It never repeats a value or an unknown name from the file, because it ends up in logs, the status file and the email.

**Both files:** valid YAML, one mapping, no entry twice (YAML silently keeps the last one), numbers that are finite and not negative. `true` is no number. A number that YAML reads differently than it looks (`010` is 8, `1:30` is 90) is refused.

**`supplements.yaml`:** a known nutrient per line, with its daily amount. `{}` means "no supplements". An empty file is invalid, because it may be an accident.

**`reference_ranges.yaml`:**

| Part | Rule |
| -- | -- |
| `demographic` | `body_weight_kg` is required and above zero. `sex` and `age_group` are optional texts |
| `nutrients` | Exactly the 35 known nutrients. The error names a missing one, which is our own name |
| `name`, `unit`, `type` | Required. The unit has to be the one at the end of the nutrient's key |
| `type` | `rda` needs `rda`, `ai` needs `ai`, `who_per_kg` needs `safe_mg_per_kg` and may have `mg_per_kg`. One of another type is refused, because it would be ignored |
| `ul` | Optional, a number or empty |
| `ul_applies_to` | Optional: `supplements` or `retinol`. `retinol` only for vitamin A |
| `averaging_period_days` | Optional: a whole number above zero. 7 when absent, and the checked content always has it |
| `source`, `note` | Optional texts |
| Any other field | Refused, so that a typo in an optional field can't go unnoticed |

**Known nutrients** are `NUTRIENT_CATEGORIES`. It moves unchanged from `reporter.py`, which loads Rich and Jinja2, to `analysis_inputs.py`, which loads the standard library only. `reporter.py` imports it back. The kinds of upper limit (`UL_APPLIES_TO`) move from `config.py` the same way.

### The Health Index

One new table, `config_files`: `source_key`, `state` (`ok`, `missing`, `invalid`), `reason` (only when invalid) and `content_json` (only when ok). A new index has both files as `missing`. `SCHEMA_VERSION` goes up.

- **A valid file** replaces the row and is noted in `indexed_sources`.
- **An invalid file** loses its content, gets its state and reason, and isn't noted as indexed. The run fails, as for the alias file, and the next Ingest Check tries again. If nothing changed, nothing is written.
- **A rebuild** reads both files with the same code, so it gives the same rows.
- **A deleted file** causes no event. The Ingest Check notices it, rebuilds the index once, and the state is `missing` from then on.
- Names that only begin like one of the files are ignored.

### The Ingest Check

- Both files count as files the index has to hold.
- A missing or invalid file is one open problem per file, repeated weekly, with the text `supplements.yaml is missing in S3.` or `supplements.yaml can't be used: <reason>.` and the advice to run `make edit-config`.
- The ID has the file and not the reason, so a second mistake in the same file isn't a new problem. Going from missing to invalid is no new problem either.
- Open problems get a new kind of data, `micronutrients`. No tool asks about it yet, so no answer mentions these problems. The server ignores a status file with a kind it doesn't know, so both functions are deployed together.

### `make edit-config`

`make edit-config NAME=supplements` or `NAME=reference_ranges`, with the user's AWS login. The ending `.yaml` is accepted too.

1. Read the file from S3. Without one, start from `FROM=<file>`, otherwise from the example file. `FROM` is refused when S3 has the file already, so that it can't be overwritten by accident.
2. Write it to a new temporary folder that only the user can read, and open `$VISUAL`, else `$EDITOR`, else `nano`. The editor's setting may have arguments, such as `code --wait`.
3. Check the result. If it is invalid, print the reason and offer to open the editor again. Without a yes, nothing is saved.
4. If nothing changed, say so and save nothing. The first upload from `FROM` is saved unchanged too, the untouched example isn't: its values are nobody's.
5. Save only if S3 still has the version from step 1 (`If-Match`, or `If-None-Match: *` for a first upload). Otherwise say that the file changed meanwhile, that nothing was saved, and to start again.
   After any other error, offer to try again, with the AWS login as it is then. The edit is kept in memory for that.
6. Delete the temporary folder in every case: after an error, Ctrl-C, or a closed terminal.

An editor that fails or can't be started saves nothing. The exit code is 0 when the file was saved or nothing changed, else 1. Values are never printed.

### Rights and packages

- The `ingest` role may read the two files, and not write them. Two new triggers. No change for `omni-pilot-app`, the phone and the server.
- The `ingest` package gains `omni_pilot/analysis_inputs.py` and `omni_pilot/matcher.py`, and no new package.

### Files in the repo

- New: `config/reference_ranges.example.yaml` with generic values and `averaging_period_days: 28` for vitamins A, D and B12, iron, omega-3 ALA and omega-3 EPA + DHA.
- `config/reference_ranges.yaml` stays until the switch, because the old `analyze` reads it.
- README and `CLAUDE.md` describe the files, the command and the new problems. Until the switch, a change has to be made twice: locally and in S3.

## 4. Checks

- **The check itself:** every rule above, and that no error repeats a value or an unknown name. Both example files pass, the supplements example with one line filled in.
- **Through the whole chain:** both files arrive, change, break and disappear; workouts, strength and nutrition go on; events and a rebuild give the same rows; a lost event is picked up; two checks in a row rebuild nothing; the email comes on the first morning, then weekly; none of the nine tools mentions the problem.
- **The command,** with faked AWS clients and a fake editor: every step above, and that the temporary folder is gone after each.
- **Stacks and packages:** triggers, rights, module lists.
- **The old `analyze`** and its tests stay as they are.

## 5. Going live

With the user, in this order:

1. Upload both files from the current local ones, with the six 28-day periods added. Otherwise the first morning brings an email.
2. Show `make infra-diff` and wait for the go-ahead.
3. Deploy both functions, then run `make rebuild-index`.
4. Look at the index: both files are `ok`.
