# Supplements and Targets in S3: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (recommended for this plan) or superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `supplements.yaml` and `reference_ranges.yaml` live in S3, are edited with `make edit-config`, and reach the Health Index within seconds, with an email when one is missing or invalid.

**Architecture:** One check, `config_files.py`, turns a file's bytes into its checked content. The ingest function handles both files like `exercise_aliases.yaml` and stores the content whole in one new table with its state. The Ingest Check reports a file that isn't ok. A Mac command edits a file through a temporary folder and saves it conditionally.

**Tech Stack:** Python 3.14, PyYAML, sqlite3, boto3, moto, pytest, uv, AWS CDK (Python), ruff.

**Spec:** `docs/specs/2026-12-25-supplements-and-targets-in-s3-design.md`. Read it with this plan. The rules of the check are in its tables and aren't repeated here.

## Global Constraints

- The repo is public: only made-up data in code, tests, docs and commits. Never print, copy or commit a value from the user's local `config/supplements.yaml`.
- No test talks to AWS. `moto` fakes S3.
- No AWS change, no deploy, no upload, no `git push` and no pull request by the implementer. Going live is done with the user.
- `omni_pilot` never imports `omni_pilot_cloud`. `analysis_inputs.py` keeps to the standard library and `matcher.py`. `requirements.txt` doesn't change.
- Modules of `ingest` never import from `omni_pilot_cloud.server`.
- Error texts, logs, emails and `status.json` never hold a value or an unknown name from a file. Known nutrient keys, field names and line numbers are fine.
- Errors are raised outside of `except` blocks or with `from None`, as in the rest of the package.
- The old `analyze` gives the same reports, and `config/reference_ranges.yaml` doesn't change.
- `pull` and `push` don't change (BAR-188 changes them in parallel).
- Commit messages are one line. Never use bare `git stash`.

## Review Focus

1. **An editor with its own window returns at once** (`code` without `--wait`): the command must not claim success, and says what to set (Task 4).
2. **Numbers that YAML reads differently than they look** (`010`, `1:30`, `2,5`, `true`): refused, never stored as another number (Task 1).
3. **S3 fails while a valid file is indexed:** the problem names the file, although the index still says ok (Task 3).
4. **S3 holds an invalid file and the user closes the editor without a change:** the command says it is invalid, not "nothing changed" (Task 4).
5. **The AWS login has expired:** a clear message, exit code 1, no traceback, and no temporary file left (Task 4).

## Files

| File | Responsibility |
| -- | -- |
| `src/omni_pilot/analysis_inputs.py` | Also: `NUTRIENT_CATEGORIES`, `UL_APPLIES_TO` |
| `src/omni_pilot/{reporter,config}.py` | Import them back |
| `src/omni_pilot_cloud/config_files.py` (new) | The check, and the rows of the two files. No S3 |
| `src/omni_pilot_cloud/__init__.py` | `SUPPLEMENTS_KEY`, `RANGES_KEY`, `CONFIG_KEYS`, `BUCKET_NAME` |
| `src/omni_pilot_cloud/{health_index,indexer,jobs}.py` | Table, indexing, rebuild, names in logs |
| `src/omni_pilot_cloud/{repair,problems,open_problems}.py` | The Ingest Check |
| `src/omni_pilot_cloud/edit_config.py` (new), `commands.py`, `Makefile` | `make edit-config` |
| `infra/omni_pilot_infra/{ingest_stack,data_stack}.py`, `infra/build.sh` | Rights, triggers, package |
| `config/reference_ranges.example.yaml` (new) | Generic targets with the 28-day periods |
| `README.md`, `CLAUDE.md`, `CONTEXT.md` | Docs |

---

### Task 1: The check and the example file

**Files:**
- Create: `src/omni_pilot_cloud/config_files.py`, `config/reference_ranges.example.yaml`, `tests_cloud/test_config_files.py`
- Modify: `src/omni_pilot/analysis_inputs.py`, `src/omni_pilot/reporter.py:25-44`, `src/omni_pilot/config.py:24-25`, `src/omni_pilot_cloud/__init__.py`
- Test: `tests/test_analysis_inputs.py`

**Interfaces:**
- Produces in `omni_pilot_cloud/__init__.py`: `SUPPLEMENTS_KEY = "supplements.yaml"`, `RANGES_KEY = "reference_ranges.yaml"`, `CONFIG_KEYS = (SUPPLEMENTS_KEY, RANGES_KEY)`. Don't add them to `TRIGGER_PREFIXES` yet.
- Produces in `config_files.py`: `read_config(key: str, body: bytes) -> dict`, which raises `FieldError`. Supplements: `{nutrient: number}`. Ranges: `{"demographic": {…}, "nutrients": {key: {…}}}` in the file's order, where optional fields that are empty or absent are left out and `averaging_period_days` is always there.
- Produces in `analysis_inputs.py`: `NUTRIENT_CATEGORIES`, `UL_APPLIES_TO`, both unchanged.

- [ ] **Step 1: Move the two names, test first.** Add `(reporter, "NUTRIENT_CATEGORIES")` and `(config, "UL_APPLIES_TO")` to the parameters of `test_moved_names_stay_available_in_their_old_module`. Run `uv run pytest tests/test_analysis_inputs.py`: 2 failures. Move both, and import them back as `from omni_pilot.analysis_inputs import X as X`. Run `uv run pytest`: all pass.

- [ ] **Step 2: Write the example file.** Copy `config/reference_ranges.yaml` with these changes: `demographic` is `sex: "male"`, `age_group: "25-50"`, `body_weight_kg: 70`; `averaging_period_days: 28` for `vitamin_a_mcg`, `vitamin_d_mcg`, `b12_cobalamin_mcg`, `iron_mg`, `omega3_ala_g` and `omega3_epa_dha_mg`; the header explains `averaging_period_days` (number of fully logged days the intake is averaged over, 7 when absent) and says that the user's own file is in S3 and is edited with `make edit-config NAME=reference_ranges`. Change the first comment of `config/supplements.example.yaml` the same way, and say that `{}` means no supplements.

- [ ] **Step 3: Write the failing tests** in `tests_cloud/test_config_files.py`. Build the ranges bodies by loading the example file, changing one thing and dumping it, or by replacing one line of its text where the line number or the raw text matters.

```python
EXAMPLE = Path("config/reference_ranges.example.yaml")  # resolve from __file__
SLOW = {"vitamin_a_mcg", "vitamin_d_mcg", "b12_cobalamin_mcg", "iron_mg", "omega3_ala_g", "omega3_epa_dha_mg"}

def test_the_example_ranges_pass():
    ranges = read_config(RANGES_KEY, EXAMPLE.read_bytes())
    assert list(ranges["nutrients"]) == [key for keys in NUTRIENT_CATEGORIES.values() for key in keys]
    periods = {key: one["averaging_period_days"] for key, one in ranges["nutrients"].items()}
    assert {key for key, days in periods.items() if days == 28} == SLOW
    assert {days for key, days in periods.items() if key not in SLOW} == {7}
    assert "ul" not in ranges["nutrients"]["potassium_mg"]
    assert ranges["demographic"]["body_weight_kg"] == 70

def test_the_file_of_the_old_analyze_passes_too():
    # until the switch; the user uploads it. All periods are 7.

@pytest.mark.parametrize(("body", "expected"), [
    (b"{}", {}), (b"vitamin_d_mcg: 25\niron_mg: 1.5\n", {"vitamin_d_mcg": 25, "iron_mg": 1.5}),
    (b"iron_mg: 0", {"iron_mg": 0}),
])
def test_supplements(body, expected): ...
```

`test_supplements_that_are_refused`, body → exact error text:

| Body | Error |
| -- | -- |
| `b""`, `b"# only a comment"` | `the file is empty; write {} for no supplements` |
| `b"iron_mg: [\n"` | starts with `line `, ends with `: not valid YAML` |
| `b"\xff\xfe\xff"`, 5,000 times `[` | ends with `not valid YAML` |
| `b"- iron_mg"`, `b"SECRET"` | `line 1: has to be a list of entries such as "name: value"` |
| `b"iron_mg: 1\nSECRET: 1"`, `b"iron_mg: 1\n1: 1"`, `b"iron_mg: 1\n<<: {zinc_mg: 1}"` | `line 2: unknown nutrient` |
| `b"iron_mg: 1\niron_mg: 2"` | `line 2: iron_mg is there twice` |
| `iron_mg:` with each of nothing, `SECRET`, `"5"`, `true`, `2,5`, `[1]`, `.nan`, `.inf`, `010`, `1:30`, 400 times `9` | `line 1: iron_mg has to be a plain number` |
| `b"iron_mg: -1"` | `line 1: iron_mg can't be negative` |

`test_ranges_that_are_refused`, change → error text without its `line N: ` prefix:

| Change | Error |
| -- | -- |
| empty file | `the file is empty` (no line) |
| no `nutrients` | `nutrients is missing` (no line) |
| no `demographic` | `demographic is missing` (no line) |
| another entry at the top | `unknown entry` |
| `demographic.SECRET` | `demographic has an unknown field` |
| no weight | `demographic: body_weight_kg is missing` |
| weight 0 | `demographic: body_weight_kg has to be above zero` |
| without `iron_mg` and `zinc_mg` | `nutrients has no iron_mg, zinc_mg` |
| nutrient `SECRET` | `unknown nutrient` |
| `iron_mg: 5` | `iron_mg has to be a list of fields such as "name: value"` |
| `iron_mg.ul_aplies_to` | `iron_mg has an unknown field` |
| a field twice | `iron_mg: ul is there twice` |
| no `name` / `unit` / `type`, no `rda` with type `rda` | `iron_mg: name is missing` and so on |
| `unit: mcg` | `iron_mg: unit has to be mg` |
| `type: SECRET` | `iron_mg: type has to be rda, ai or who_per_kg` |
| `ai: 5` with type `rda` | `iron_mg: ai isn't used with type rda` |
| `rda: SECRET`, `rda: -1`, `ul: 010` | `iron_mg: rda has to be a plain number`, `iron_mg: rda can't be negative`, `iron_mg: ul has to be a plain number` |
| `ul_applies_to: SECRET` | `iron_mg: ul_applies_to has to be supplements or retinol` |
| `ul_applies_to: retinol` | `iron_mg: ul_applies_to can be retinol only for vitamin_a_mcg` |
| `averaging_period_days` 0, -1, 7.5, 7.0, `true`, `SECRET` | `iron_mg: averaging_period_days has to be a whole number above zero` |
| `name: 5`, `name: ""`, `name: "\ud800"` | `iron_mg: name has to be a text` |

Plus: `test_an_error_names_the_line` (a changed `rda` of `iron_mg` in the example's text gives exactly its line number), and `test_no_error_repeats_what_is_in_the_file` over all refused bodies (`"SECRET" not in str(error)`). `mg_per_kg` alone is no replacement for `safe_mg_per_kg`.

- [ ] **Step 4: Run** `uv run --group cloud pytest tests_cloud/test_config_files.py`. Expected: import error.

- [ ] **Step 5: Implement `read_config`.** Read from `yaml.compose(body, Loader=yaml.SafeLoader)` like `aliases.py`, since a dict loses lines and duplicates. A line is `node.start_mark.line + 1`; for a YAML error, `problem_mark` when there is one. Check an unknown name before a duplicate, so that only known names are printed. A number is a scalar with the int or float tag whose constructed value equals `float(node.value)` and is finite; any `ValueError` or `OverflowError` on the way means it isn't one. That one comparison refuses `010` and `1:30`.

- [ ] **Step 6: Run** the same command: all pass. Then `uv run pytest` and `make lint`.

- [ ] **Step 7: Commit** `feat: check supplements and targets with one set of rules (BAR-187)`

---

### Task 2: Both files in the Health Index

**Files:**
- Modify: `src/omni_pilot_cloud/{__init__,config_files,health_index,indexer,jobs}.py`, `infra/omni_pilot_infra/ingest_stack.py:19-22`, `infra/build.sh`
- Test: `tests_cloud/test_indexer.py`, `tests_cloud/test_handler.py`, `tests_cloud/test_integration.py`, `infra/tests/test_ingest_stack.py`, `infra/tests/test_build.py`

**Interfaces:**
- Consumes: `read_config`, `CONFIG_KEYS`.
- Produces in `config_files.py`:
  - `replace_config(connection, key: str, content: dict, etag: str) -> None`: state `ok`, the content as JSON, and the entry in `indexed_sources`, in one transaction.
  - `refuse_config(connection, key: str, reason: str) -> bool`: state `invalid` with the reason, no content, no entry in `indexed_sources`. Returns whether anything changed.
- Produces the table `config_files (source_key TEXT PRIMARY KEY, state TEXT NOT NULL, reason TEXT, content_json TEXT)`. `health_index.create` adds a row with state `missing` per key of `CONFIG_KEYS`. `SCHEMA_VERSION = 4`.

- [ ] **Step 1: Write the failing tests** in `test_indexer.py`, next to those of the alias file. `configs(store)` returns the rows by `source_key`. `VALID` is `{SUPPLEMENTS_KEY: b"iron_mg: 5\n", RANGES_KEY: <the example file>}`; put it in `tests_cloud/helpers.py` as `VALID_CONFIG` with `store_config(store) -> None`, which puts both.

```python
def test_a_new_index_has_both_files_as_missing(store):
    rebuild(store)
    assert configs(store) == {key: {"source_key": key, "state": "missing", "reason": None, "content_json": None}
                              for key in CONFIG_KEYS}

@pytest.mark.parametrize("key", CONFIG_KEYS)
def test_a_config_file_is_replaced(store, key):
    # rebuild, put VALID[key]: Indexed("indexed"), state ok, json.loads(content_json) == read_config(key, body),
    # indexed_sources has its ETag; again: Indexed("unchanged"); another valid body replaces the content

@pytest.mark.parametrize("key", CONFIG_KEYS)
def test_a_broken_config_file_loses_its_content_and_stops_nothing(store, key):
    # like test_a_broken_alias_file_joins_nothing_and_stops_nothing: FieldError, state invalid with the error as reason,
    # content None, not in indexed_sources; a second try writes no new index version; an export is still indexed;
    # a rebuild reports it in `failed` and gives the same rows; a valid upload makes it ok with reason None

def test_a_rebuild_reads_the_config_files(store):  # also with f"{key}.bak" objects next to them, which are ignored
def test_a_config_file_builds_a_missing_index(store):  # Indexed("rebuilt", …)
```

In `test_handler.py`: an event for `supplements.yaml.bak` is ignored, one for a broken file fails the run, its log line has `"key": "supplements.yaml"` and the reason, and neither has `SECRET` (add cases to the existing test for private data in logs). In `test_integration.py`: `test_config_files_in_any_order_equal_a_rebuild` with a workout, an export and both files, comparing `index_rows`.

- [ ] **Step 2: Run them.** Expected: failures, first `unknown event` or a missing table.

- [ ] **Step 3: Implement.** `TRIGGER_PREFIXES` gets `*CONFIG_KEYS`. In `indexer.py`, `_add`, `_remove` (which gets the reason) and `_build` treat the config keys as described; in `_build` a refused file also gets its state. In `jobs.py`, the rule for names that only begin like the alias file covers all three keys, and `safe_name` returns the config keys as they are. Update the docstrings that say the index holds nothing but the Raw Archive: it now also has the user's two files.

- [ ] **Step 4: Infra.** `READABLE` gets both names, `WRITABLE` doesn't. `infra/build.sh`: `ingest` gets `omni_pilot/{analysis_inputs,matcher}` and `omni_pilot_cloud/config_files`. Update the expected values in `test_new_files_start_the_function` (8 triggers), `test_role_reads_and_writes_only_what_it_needs` and `test_only_the_ingest_function_has_code_of_the_app`. Add to `test_data_stack.py` that neither IAM user's policy names a config file, unless an existing test already compares the whole policy.

- [ ] **Step 5: Run** `make test-cloud`. Expected: all pass, with `schema_version` 4 in `test_indexer.py`.

- [ ] **Step 6: Commit** `feat: keep supplements and targets in the Health Index (BAR-187)`

---

### Task 3: The Ingest Check

**Files:**
- Modify: `src/omni_pilot_cloud/{repair,problems,open_problems}.py`
- Test: `tests_cloud/{helpers,test_repair,test_problems,test_ingest_check,test_integration,test_open_problems,test_server_open_problems}.py`

**Interfaces:**
- Consumes: the table `config_files`, `CONFIG_KEYS`, `store_config`.
- Produces: `Data` with `"micronutrients"`; problems with kind `config_file` and ID `config_file:<key>`, in `FROM_INDEX`.

- [ ] **Step 1: Prepare the existing tests.** From now on, a bucket without the two files has two problems. `_build_index` in `helpers.py` stores both files as ok, so tests of problems and of tools are unaffected. The `run` fixture of `test_ingest_check.py` and the `check` fixture of `test_integration.py` call `store_config` once before the first check. Change the counts of repaired files in `test_ingest_check.py` accordingly, and nothing else about what these tests assert.

- [ ] **Step 2: Write the failing tests.**

```python
# test_problems.py
def test_a_missing_config_file(tmp_path):  # for both keys; the state is set by hand on the connection
    assert problem == Problem(
        "config_file:supplements.yaml", "config_file", True, "supplements.yaml is missing in S3.",
        "Run `make edit-config NAME=supplements` in the omni-pilot repo.",
        "supplements.yaml is missing, so supplements aren't counted", (Affected("micronutrients"),))
# note of the other file: "reference_ranges.yaml is missing, so there are no targets"

def test_an_invalid_config_file(tmp_path):
    # text: "supplements.yaml can't be used: line 2: unknown nutrient."; same ID, advice and kind as when missing
    # note: "supplements.yaml can't be used, so supplements aren't counted"

def test_a_config_file_that_could_not_be_indexed(tmp_path):
    # state ok, but in repaired.not_indexed with "ClientError SlowDown":
    # exactly one problem, "supplements.yaml can't be used: ClientError SlowDown.", and none of kind not_indexed
```

`test_the_order_and_the_kinds`: `config_file` comes right after `aliases`, is weekly and is in `FROM_INDEX`.

```python
# test_repair.py
def test_config_files_cause_no_rebuild_every_morning(store, rebuilds):
    # both files valid, then one invalid: two more repairs each give rebuilds unchanged and no new index version
def test_a_deleted_config_file_takes_effect(store, rebuilds):
    # state missing after one rebuild; the next repair rebuilds nothing

# test_integration.py
def test_config_files_arrive_change_break_and_disappear(store, ask, check, clock):
    # A share, a workout and both files arrive through events: no email.
    # A change with a lost event: the check picks it up, no email.
    # supplements.yaml breaks (with SECRET as a nutrient): the event's run fails, the next export and workout are still
    # indexed, the check emails once ("Omni Pilot: 1 new problem"), not the next day, and again after 7 days.
    # Email and index/status.json don't have SECRET. No tool's answer has "Open problem".
    # The fixed file: no problem. The deleted file: "is missing in S3" in a new email.
```

`KINDS` in `test_server_open_problems.py` gets `"micronutrients"`, which shows that no tool names such a problem. `test_open_problems.py`: a status with `micronutrients` is read as it was written.

- [ ] **Step 3: Run them.** Expected: failures.

- [ ] **Step 4: Implement.** `repair._archived_files` lists the alias file and both config files with the same exact-name rule. `problems._config_files(connection, repaired)` yields one problem per file: the reason from `repaired.not_indexed` or, without one, from the index. `_files` leaves out the config keys.

- [ ] **Step 5: Run** `uv run --group cloud pytest tests_cloud` and `make lint`: all pass.

- [ ] **Step 6: Commit** `feat: report missing and invalid supplements and targets (BAR-187)`

---

### Task 4: `make edit-config`

**Files:**
- Create: `src/omni_pilot_cloud/edit_config.py`, `tests_cloud/test_edit_config.py`
- Modify: `src/omni_pilot_cloud/{__init__,commands}.py`, `infra/omni_pilot_infra/data_stack.py:8`, `Makefile`

**Interfaces:**
- Consumes: `read_config`, `CONFIG_KEYS`, `Store.get`, `Store.put(if_match=…, if_absent=…)`.
- Produces: `BUCKET_NAME = "omni-pilot-data"` in `omni_pilot_cloud/__init__.py`, imported by `data_stack.py` so that `from omni_pilot_infra.data_stack import BUCKET_NAME` still works. `edit_config(store: Store, name: str, start_from: Path | None = None, edit: Callable[[Path], None] = open_editor, ask: Callable[[str], str] = input) -> int` returns the exit code. `open_editor(path: Path) -> None` raises `EditorFailed`.
- Command line: `commands.main(["edit-config", "--from=PATH", "--", NAME])`, `--from` optional.

What it prints (`<key>` is the file's name):

| Case | Text | Exit code |
| -- | -- | -- |
| Unknown name | `There is no config file with this name. Use NAME=supplements or NAME=reference_ranges.` | 1 |
| `FROM` can't be read | `The file given with FROM can't be read.` | 1 |
| `FROM`, but S3 has the file | `S3 has <key> already, so FROM isn't used. Run the command without FROM to edit it.` | 1 |
| S3 can't be read | `Could not read <key> from S3: <error>` | 1 |
| Invalid | `<key> can't be used: <reason>.`, then the question `Open the editor again? [Y/n] ` | – |
| Answer other than empty, `y` or `yes`, or no input | `Nothing was saved.` | 1 |
| Unchanged | `Nothing changed, so nothing was saved.` and `If your editor opens a window of its own, it has to wait until you close the file, for example: export EDITOR="code --wait"` | 0 |
| Editor missing or failed | `The editor <first word of the setting> failed. Nothing was saved.` | 1 |
| Changed in S3 meanwhile | `<key> changed in S3 since you opened it. Nothing was saved. Run the command again to edit the new version.` | 1 |
| S3 refuses the write | `Could not save <key>: <error>` | 1 |
| Ctrl-C, SIGHUP, SIGTERM | `Nothing was saved.` | 1 |
| Saved | `<key> saved to S3.` | 0 |

- [ ] **Step 1: Write the failing tests** with the `store` fixture and a fake editor, a function that gets the path, records it with its content, and writes the next of the given contents. A fixture checks after every test that no recorded path's folder exists any more.

One test per row above, plus:
  - An edited file keeps its comments: S3 gets the exact bytes, conditionally (another write by the fake editor to the same key makes it a conflict, for an existing file and for a first upload, and S3 keeps the other version).
  - The first upload from `FROM` is saved although nothing changed. Without `FROM` it starts from the example file, and the untouched example of the ranges isn't saved.
  - Invalid, then corrected after a yes: the editor opens with the invalid text still there, and the result is saved.
  - S3 holds an invalid file and the editor changes nothing: the reason is printed, not "Nothing changed".
  - The name is accepted with `.yaml`, and the temporary file has the key as its name.
  - The folder and file are readable by the user only (`0o700` for the folder).
  - `open_editor` takes `VISUAL`, then `EDITOR`, then `nano`, and splits arguments (`code --wait`). Test it with a small script as the editor, and with one that exits with 1.
  - SIGHUP during the editor (`os.kill(os.getpid(), signal.SIGHUP)` in the fake one) removes the folder, and the old handlers are back afterwards.
  - An error of the login (`NoCredentialsError`, and `ClientError` with `ExpiredToken`) at reading and at writing.
  - `commands.main(["edit-config", "--", "supplements"])` calls it.

- [ ] **Step 2: Run** `uv run --group cloud pytest tests_cloud/test_edit_config.py`. Expected: import error.

- [ ] **Step 3: Implement.** `tempfile.TemporaryDirectory` for the folder, so that an editor's backup files go too. Handlers for SIGHUP and SIGTERM that raise `KeyboardInterrupt`, set for the time of the command. The check comes before the comparison with the start. Example files are found from the module's path (`<repo>/config/<stem>.example.yaml`). `start_from` goes through `expanduser`.

- [ ] **Step 4: Makefile.** Target `edit-config` with the `ifndef NAME` guard of its neighbours, `$(call shell_quote,NAME)` and, only when set, `--from=$(call shell_quote,FROM)`; add it to `.PHONY` and `help` (`make edit-config NAME=supplements - Edit supplements or reference_ranges in S3 (FROM=<file> for the first upload)`). Check with `make -n edit-config NAME=supplements FROM="a b.yaml"`.

- [ ] **Step 5: Run** `make test-cloud` and `make lint`: all pass.

- [ ] **Step 6: Commit** `feat: edit supplements and targets in S3 with make edit-config (BAR-187)`

---

### Task 5: Docs

**Files:** Modify `README.md`, `CLAUDE.md`, `CONTEXT.md`

- [ ] **Step 1: README.** Next to "Renamed exercises": where the two files live, `make edit-config`, the first upload with `FROM`, `averaging_period_days`, `{}` for no supplements, what happens to a missing or invalid file, that nothing uses them yet, and that until the switch a change has to be made locally too. Add the new problem to the table of the daily check (every 7 days until solved).
- [ ] **Step 2: CLAUDE.md.** The command; `config_files.py` and `edit_config.py` in the module lists; `handler.py`'s jobs and the data flow with the two files; `NUTRIENT_CATEGORIES` in `analysis_inputs.py` in the first key invariant; "the Health Index holds nothing that isn't in the Raw Archive" extended by the alias file and the two config files; what a log may name; the ingest package's modules of the app. New invariants with their tests: an invalid file loses its content, so file-by-file indexing and a rebuild agree; error texts name line and field, never a value; no answer names these problems yet.
- [ ] **Step 3: CONTEXT.md.** In "Health Index": built from the Raw Archive and the user's own config files. Add nothing else.
- [ ] **Step 4: Check everything.** `make test`, `make test-cloud`, `make lint`, `git status` clean, and `git diff main --stat` shows no change to `config/reference_ranges.yaml`, `requirements.txt`, `sync.py` or `cli.py`.
- [ ] **Step 5: Commit** `docs: describe supplements and targets in S3 (BAR-187)`

---

### After the implementation: with the user, not part of the implementer's work

Spec §5: the user uploads both files with `make edit-config`, sees `make infra-diff`, approves the deploy of both functions, then `make rebuild-index` runs and both files are `ok`.
