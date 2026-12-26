# Lookups in the Ingest Check Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans (recommended for this plan) to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The 8:00 Ingest Check looks up every food that is still missing, and emails only about what the user has to fix or what still fails after three mornings.

**Architecture:** `ingest_check.check` runs BAR-191's lookup step between the repair and the search for problems. The step passes on *why* lookups failed (`LookedUp`, `LookupRun`). A new pure module, `food_problems.py`, combines these causes with the Food Catalog and the counts of mornings in `index/status.json` into Open Problems. The server leaves out those that are solved by now.

**Tech Stack:** Python 3.14, sqlite3, requests, tenacity, TinyDB, pytest with moto.

**Spec:** `docs/specs/2026-12-26-lookups-in-the-ingest-check-design.md` (BAR-192). Read it first. Background: `docs/specs/2026-12-26-cloud-food-lookups-design.md`, `docs/specs/2026-12-25-ingest-check-design.md` and `CLAUDE.md`.

## Global Constraints

- No name of a food or recipe, no USDA ID, no lookup text, no key and no body of an answer in a log line, an email, `index/status.json` or an error's text. Recipes are named by their number in the file, from 1.
- `omni_pilot` never imports `omni_pilot_cloud`. App code stays free of packages with C extensions.
- Without `lookups` (the switch is off): no key read, no request, no food file written, none of the new problems, and open ones are dropped.
- Nothing in the lookup step fails the check. The log line `"job": "check", "outcome": "finished"` stays last.
- `MICRONUTRIENTS_SWITCHED_ON` stays `False`. No deploy, no AWS call, no real request to USDA or Gemini, no push.
- No `SCHEMA_VERSION` change: the index's tables stay as they are.
- Names used by `recipe_tool.py` (another repo) keep working: only add optional parameters to functions of the app.
- This repo is public: made-up foods, figures and IDs only. `BAR-192` belongs in commit messages.
- Comments and docstrings in the style around them: plain English, only what the code can't say.
- Commit messages: one summary line, `feat: … (BAR-192)`.
- Tests: `uv run --group cloud pytest tests_cloud` (about 2 minutes), `uv run pytest`, `uv run --group infra pytest infra/tests`, `make lint`. Baseline on 26 Dec 2026: 1890 and 1135 passed.

## Review Focus

1. **The email fails on the third morning and Lambda runs the check again:** the morning counts once and the email still arrives (Task 5).
2. **A corrected key, but the only waiting food has a lookup text that USDA refuses with a 400:** the key problem closes, because that answer shows the key works (Tasks 1 and 4).
3. **Gemini refuses a request with a body that is no JSON, a list or `null`:** no crash, and not taken for a refused key (Task 1).
4. **A recipe with a missing USDA ID whose foods were never logged:** in the email, in no answer (Tasks 4 and 5).
5. **The key goes from "missing" to "rejected":** the same problem with another text, no second "new" email (Task 4).

## File Structure

| File | Change |
| -- | -- |
| `src/omni_pilot/translator.py` | Recognises a refused key, `GeminiRun` |
| `src/omni_pilot/enricher.py` | `UsdaRun.key_accepted` |
| `src/omni_pilot_cloud/food_lookup.py` | `LookedUp` says what is wrong with the keys and which recipes have a missing ID |
| `src/omni_pilot_cloud/jobs.py` | `run_lookups` returns a `LookupRun` |
| `src/omni_pilot_cloud/open_problems.py` | Counts of mornings in the status, the new kinds and IDs. Shared with the server |
| `src/omni_pilot_cloud/food_problems.py` | **New.** The four new problems, their texts, days and counts. No I/O |
| `src/omni_pilot_cloud/problems.py` | Puts them in their place among the others |
| `src/omni_pilot_cloud/ingest_check.py`, `handler.py` | The lookup step in the check |
| `src/omni_pilot_cloud/server/data_age.py` | Leaves out what is solved |
| `infra/build.sh` | `food_problems` in the package of `ingest` |

---

### Task 1: Both services say what they think of the key

**Files:**
- Modify: `src/omni_pilot/translator.py`, `src/omni_pilot/enricher.py`, `tests_cloud/food_services.py`
- Test: `tests/test_translator.py`, `tests/test_enricher.py`

**Interfaces — produces:**
- `translator.GeminiKeyRefused(requests.RequestException)`, raised by `translate_new_foods`, with the fixed text `"Gemini refused the API key"`, outside of an `except` block and without the response's body.
- `translator.GeminiRun`: a plain class with `key_refused: bool = False` and `key_accepted: bool = False`.
- `resolve_and_sync_mappings(foods, db_path, mappings_path, settings, time_is_up=lambda: False, run: GeminiRun | None = None)`; the return value stays.
- `UsdaRun.key_accepted: bool`, `False` at the start.
- `FoodServices.usda` and `.gemini` also take `"wrong key"`.

**Rules**

| Answer | USDA | Gemini |
| -- | -- | -- |
| Below 400, and any 4xx not named below | accepted | accepted |
| 401, 403 | refused (`stopped = "key_refused"`, as today) | refused |
| 400 whose JSON has `error.details[*].reason == "API_KEY_INVALID"` | – | refused |
| 429, 5xx, no answer | says nothing | says nothing |

Once accepted stays accepted; a refusal later in the run counts all the same, so readers look at "refused" first. A refused Gemini key is not tried again (`retry_if_not_exception_type((requests.ConnectionError, GeminiKeyRefused))`) and ends the translating like any failed request. An unusable answer with status 200 (the `ValueError` branch of `_translated_groups`) means accepted.

- [x] **Step 1: The fake.** `"wrong key"` answers USDA with 403 and `{"error": {"code": "API_KEY_INVALID", "message": "An invalid api_key was supplied. Get one at https://api.nal.usda.gov:443"}}`, and Gemini with 400 and

```python
{"error": {"code": 400, "message": "API key not valid. Please pass a valid API key.", "status": "INVALID_ARGUMENT",
           "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "API_KEY_INVALID",
                        "domain": "googleapis.com", "metadata": {"service": "generativelanguage.googleapis.com"}}]}}
```

- [x] **Step 2: Failing tests** in `tests/test_translator.py`, in the style of the class around line 350 (HTTP faked with `mocker.patch("requests.post")`):
  - `test_a_refused_key_is_not_tried_again`, parametrized over the 400 above, a 401 and a 403: `requests.post` called once, foods untranslated, `run.key_refused is True`, `run.key_accepted is False`, texts of an earlier group are kept.
  - `test_another_refusal_shows_that_the_key_works`, parametrized over a 400 with the bodies `b"<p>no</p>"`, `b"[]"`, `b"null"`, `b'{"error": "x"}'`, `b'{"error": {"details": "x"}}'`, `b'{"error": {"details": ["x"]}}'` and over a 404: `(run.key_refused, run.key_accepted) == (False, True)`.
  - `test_what_says_nothing_about_the_key`, over 429, 500 and `requests.Timeout`: both `False`.
  - `test_an_unusable_answer_shows_that_the_key_works`: 200 with too few texts, `key_accepted is True`.
  - `test_a_refused_key_is_logged_without_the_answer` with `caplog`: no part of the body and no key.
- [x] **Step 3: Failing test** in `tests/test_enricher.py`: `test_what_an_answer_says_about_the_key`, parametrized `(status, accepted)` over `(200, True), (400, True), (404, True), (401, False), (403, False), (429, False), (500, False)` and a `requests.Timeout` (`False`), through `search_usda(…, run=run)`.
- [x] **Step 4: Run** `uv run pytest tests/test_translator.py tests/test_enricher.py`, expect the new tests to FAIL.
- [x] **Step 5: Implement** by the table. For USDA it belongs in `_ask_usda`, beside `run.note`.
- [x] **Step 6: Run** `uv run pytest`, expect all to PASS.
- [x] **Step 7: Commit** `feat: tell a refused Gemini key from other failed requests (BAR-192)`

---

### Task 2: The lookup step passes on why lookups failed

**Files:**
- Modify: `src/omni_pilot_cloud/food_lookup.py`, `src/omni_pilot_cloud/jobs.py`, `src/omni_pilot_cloud/handler.py`
- Test: `tests_cloud/test_food_lookup.py`, `tests_cloud/test_handler.py`

**Interfaces**
- Consumes: Task 1.
- Produces, in `food_lookup.py`:

```python
KeyTrouble = Literal["rejected", "missing", "unknown"]  # unknown: foods need the service, and no answer tells

class GoneRecipe(NamedTuple):
    number: int  # its place in custom_foods.yaml, from 1
    name: str  # never for a log, an email or the status

class LookedUp(NamedTuple):
    ...  # the five fields of today, then:
    usda_key: KeyTrouble | None = None  # None: it works, or no food needed it
    gemini_key: KeyTrouble | None = None
    gone: tuple[GoneRecipe, ...] = ()  # recipes with a USDA ID that USDA doesn't have, in the file's order
    gone_unknown: bool = False  # whether an ingredient couldn't be asked for, so `gone` may lack a recipe
```

- Produces, in `jobs.py`: `run_lookups(store, lookups) -> LookupRun` with

```python
class LookupRun(NamedTuple):
    reason: str | None  # why an event's run has to fail, as today
    found: LookedUp | None  # None when the step crashed before it had a result
    error: str | None  # why it crashed, also when only the Food Catalog couldn't be updated. Safe to log
```

**Rules**
- `usda_key`: `None` when `usda.failed` is empty; else `"missing"` when stopped with `no_key`, `"rejected"` when stopped with `key_refused`, `None` when `usda.key_accepted`, else `"unknown"`.
- `gemini_key`: `None` when no food is untranslated; else `"missing"` when `keys.gemini is None` (not `settings`, which the loop empties), `"rejected"`, `None` when accepted, else `"unknown"`. One `GeminiRun` for all attempts, like `usda`.
- `gone`: the recipes of the last attempt with an ingredient in `usda.gone`. `gone_unknown`: any USDA ID (an `int`) in `usda.failed`.
- With a broken food file, the four fields keep their defaults: `broken` says enough.
- The log line of the step doesn't change. `handler.run` uses `.reason`.

- [x] **Step 1: Failing tests** in `test_food_lookup.py`:
  - `test_what_is_wrong_with_a_key`, parametrized over service × (`"wrong key"` → `"rejected"`, key `None` → `"missing"`, `"timeout"` → `"unknown"`, 429 → `"unknown"`): log one food that needs the service (for USDA give it a lookup text through `food_files`), check both fields, the other one being `None`.
  - `test_a_key_that_no_food_needs_is_not_looked_at`: everything matched, `Keys(None, None)` → `== NOTHING`.
  - `test_a_refused_lookup_text_shows_that_the_key_works`: `services.statuses = {"corn, raw": 400, "corn": 400}` → `failed == 1`, `usda_key is None`.
  - `test_recipes_with_a_missing_id`: three recipes, the second with an unknown ID, the third with the same one and never logged → `gone == (GoneRecipe(2, …), GoneRecipe(3, …))`, `gone_unknown is False`; with `services.usda = 500` → `((), True)`.
- [x] **Step 2: Failing tests** in `test_handler.py`, calling `run_lookups` directly: a good run → `LookupRun(None, found, None)` with `found.failed == 0`; the three cases of `test_a_catalog_that_cannot_be_updated` have `error` set and `found` present; an SSM that refuses (`Lookups` with a client whose `get_parameters` raises `s3_error("AccessDenied")`) → `found is None`, `error == "ClientError AccessDenied"`.
- [x] **Step 3: Run** both files, expect the new tests to FAIL.
- [x] **Step 4: Implement.** Existing comparisons with `LookedUp(…)` in `test_food_lookup.py` get the new fields where an outage or a key is part of the test.
- [x] **Step 5: Run** the cloud tests, expect PASS.
- [x] **Step 6: Commit** `feat: pass on why food lookups failed (BAR-192)`

---

### Task 3: The status counts mornings

**Files:**
- Modify: `src/omni_pilot_cloud/open_problems.py`
- Test: `tests_cloud/test_open_problems.py`

**Interfaces — produces:**

```python
@dataclass(frozen=True)
class Mornings:
    count: int
    last: str  # the last day that counted

@dataclass(frozen=True)
class Status:
    checked_at: datetime
    problems: tuple[Problem, ...]
    failing: dict[str, Mornings] = field(default_factory=dict)  # hash of a food's name -> its mornings in a row
    crashed: Mornings | None = None  # of the lookup step

# The kinds of problems with food lookups
FOOD_FILE, MISSING_ID, API_KEY, FAILING_FOODS, LOOKUPS = "food_file", "missing_id", "api_key", "failing_foods", "lookups"
FOOD_KINDS = frozenset({FOOD_FILE, MISSING_ID, API_KEY, FAILING_FOODS, LOOKUPS})

def food_file_problem_id(key: str) -> str:  # f"food_file:{key}"
```

- [ ] **Step 1: Failing tests:** a status with both new fields is read as it was written; a body without `failing` and `crashed` gives `({}, None)`; added to `test_anything_else_is_no_status`: `failing` as a list, a count that is text, a count of 0, a `last` that is no day, `crashed` as text.
- [ ] **Step 2: Run** `uv run --group cloud pytest tests_cloud/test_open_problems.py`, expect FAIL.
- [ ] **Step 3: Implement** in `write_status` and `read_status`. In JSON, a `Mornings` is `{"count": 2, "last": "2026-01-12"}`.
- [ ] **Step 4: Run** again, expect PASS.
- [ ] **Step 5: Commit** `feat: count mornings in the status file (BAR-192)`

---

### Task 4: The four problems

**Files:**
- Create: `src/omni_pilot_cloud/food_problems.py`, `tests_cloud/test_food_problems.py`

**Interfaces**
- Consumes: `LookupRun`, `LookedUp`, `GoneRecipe` (Task 2), `Status`, `Mornings`, the kinds (Task 3), `Repaired`, `days.ranges`.
- Produces:

```python
REPORTED_AFTER = 3  # mornings in a row

class FoodProblems(NamedTuple):
    problems: list[Problem]
    failing: dict[str, Mornings]
    crashed: Mornings | None

def find_food_problems(connection: sqlite3.Connection, repaired: Repaired, run: LookupRun, before: Status | None,
                       today: date) -> FoodProblems
```

It doesn't set `since` and `emailed`: `ingest_check` does, by the `id`. The connection may have plain tuples as rows.

**Problems,** all `weekly=True`, in this order:

| Kind | ID | Open when | Affected days (`"micronutrients"`) |
| -- | -- | -- | -- |
| `food_file` | `food_file:<key>`, in the order of `FOOD_FILES` | `food_files.state` is `invalid`, or `run.error` is set and the file is in `repaired.not_indexed` | all (`Affected("micronutrients")`) |
| `missing_id` | `food_file:custom_foods.yaml` | `found.gone`, and that file isn't reported as `food_file` | days with a food of these recipes |
| `api_key` | `api_key:usda`, `api_key:gemini` | the key is `rejected` or `missing` | days with a `lookup_failed` (USDA) or `untranslated` (Gemini) food |
| `failing_foods` | `failing_foods` | a food that isn't left out has 3 mornings or more | days with one of these foods |
| `lookups` | `lookups` | `crashed.count >= 3` | days with any `lookup_failed` or `untranslated` food |

A problem without any affected day has `affects=()`.

**What this run can't tell** keeps the problem of `before` with the same ID as it is, text included:

| Problem | Kept when |
| -- | -- |
| `api_key` | the key is `"unknown"`, or `found` is `None` or has `broken` |
| `missing_id` | nothing new is found, the file isn't reported, and `gone_unknown`, or `found` is `None` or has `broken` (another file) |
| `failing_foods` | `run.error` is set |

Only a problem of kind `missing_id` is kept by the second row: an invalid file that is valid again is solved.

**Counting,** by `sha256(name)[:8]`:
- With `run.error` or `found.broken`: `failing` stays as it was. No `failing_foods` problem with `broken`.
- Otherwise every logged food that is `lookup_failed` or `untranslated` is one of two things. *Left out* (its number stays, or it has none): all `lookup_failed` while `api_key:usda` is open, also when only kept; all `untranslated` while `api_key:gemini` is; the foods of the recipes in `found.gone`. *Failing*: `Mornings(1, today)` when new, one more when `last` isn't today, else unchanged. All other foods are dropped.
- `crashed` follows the same rule with `run.error`, and is `None` after a run without one.

**Texts**

| Case | `text` | `advice` | `note` |
| -- | -- | -- | -- |
| Invalid recipes | `custom_foods.yaml can't be used: recipe 3 isn't valid.` | ``Run `make pull` in the omni-pilot repo, correct the file and run `make push`.`` | `custom_foods.yaml can't be used, so changes to foods don't count yet` |
| The other two files | the same with their name | `Ask Claude Code in the omni-pilot repo to look at it.` | the same with their name |
| One recipe | `Recipe 3 in custom_foods.yaml uses a USDA food that no longer exists.` | `Ask Claude Code in the omni-pilot repo to find another one.` | `a recipe uses a USDA food that no longer exists, so its foods aren't counted` |
| Several | `Recipes 1, 3 and 7 in custom_foods.yaml use USDA foods that no longer exist.` | the same | the same |
| USDA key | `USDA rejects the API key, so new foods can't be looked up.` / `The USDA key is missing, so new foods can't be looked up.` | ``Run `make set-api-keys` in the omni-pilot repo.`` | `USDA rejects the API key, so new foods aren't counted` / `the USDA key is missing, so new foods aren't counted` |
| Gemini key | the same with `Gemini` and `translated` | the same | the same with `Gemini` |
| Failing foods | `2 foods still can't be looked up or translated after 3 mornings or more.` (`1 food …`) | `Nothing, if USDA or Gemini has an outage.` / `Otherwise ask Claude Code in the omni-pilot repo to give them a lookup text or a recipe.` (two lines) | `2 foods still can't be looked up, so they aren't counted` / `1 food still can't be looked up, so it isn't counted` |
| Crash | `The food lookups haven't worked for 3 mornings: <error>.` | `Ask Claude Code in the omni-pilot repo to look at it.` | `the food lookups don't work at the moment, so new foods aren't counted` |

The reason in `food_files` starts with `<key>: `, which the text leaves out. An error SQLite caused has no such start and is in all three rows.

- [ ] **Step 1: Failing tests** with `connect(tmp_path, export, food=food_files(…))` and made-up `LookupRun`s:
  - One per row of the texts table: the whole `Problem`, by `==`.
  - `test_the_third_morning`: days 1 and 2 give no problem, day 3 does; the same day twice counts once; a day in between without a run neither counts nor starts again (Mon, Tue, Thu → reported on Thu).
  - `test_a_food_that_recovers_starts_again`.
  - `test_another_food_changes_only_the_number`: the ID stays `failing_foods`, and a food with 1 morning isn't in the number.
  - `test_foods_with_a_known_cause_are_left_out`, parametrized over a USDA key, a Gemini key and a missing ID: a food at 2 mornings stays at 2 and no `failing_foods` problem appears; the run after without the cause gives 3.
  - `test_a_crash_and_a_broken_file_leave_the_numbers_alone`: with a crash an open `failing_foods` problem stays, with a broken file it closes.
  - `test_what_a_run_cannot_tell_stays_open`: each row of the "kept" table, and the same without an earlier problem gives none.
  - `test_a_key_that_works_again`: `usda_key=None` with a failed food → the key problem is gone and the food counts 1.
  - `test_a_key_from_missing_to_rejected_is_the_same_problem`: the same ID, the new text.
  - `test_an_invalid_file_and_a_missing_id_have_one_id`.
  - `test_a_recipe_that_was_never_logged_affects_no_day`: `affects == ()`.
  - `test_foods_that_usda_does_not_have_are_no_problem`: `not_in_usda`, a weak match and `skipped`, on 3 mornings.
  - `test_nothing_names_a_food`: over all problems and `write_status(Status(…))` no made-up food name, recipe name or USDA ID.
- [ ] **Step 2: Run** `uv run --group cloud pytest tests_cloud/test_food_problems.py`, expect FAIL.
- [ ] **Step 3: Implement.** The module's docstring says why names never leave it, like the one of `problems.py`.
- [ ] **Step 4: Run** again, expect PASS.
- [ ] **Step 5: Commit** `feat: work out the problems with food lookups (BAR-192)`

---

### Task 5: The check runs the lookups

**Files:**
- Modify: `src/omni_pilot_cloud/ingest_check.py`, `src/omni_pilot_cloud/problems.py`, `src/omni_pilot_cloud/handler.py`, `src/omni_pilot_cloud/jobs.py` (docstring), `infra/build.sh`
- Test: `tests_cloud/test_ingest_check.py`, `tests_cloud/test_problems.py`, `tests_cloud/test_handler.py`, `tests_cloud/test_integration.py`

**Interfaces**
- Consumes: `run_lookups`, `find_food_problems`, `Status`, `FOOD_KINDS`.
- Produces: `check(store, topic, now, lookups: Lookups | None = None) -> Checked`; `problems.find(connection, repaired, today, food: Sequence[Problem] = ())`, which puts `food` right after the config files.

**Rules**
- Order: `repair`, then `run_lookups` when `lookups` is given and `repaired.index_error is None`, then one `reading(store)` for all problems.
- With `lookups` and an `index_error`: the problems of `FOOD_KINDS` and both counts stay as they were, beside those of `FROM_INDEX`. `FROM_INDEX` itself doesn't change.
- Without `lookups`: no food problem, and both counts are empty.
- Both writes of the status have the counts.
- `reading` may still give `None` when the index vanished meanwhile: then treat it like an `index_error` for the food problems.

- [ ] **Step 1: Failing tests** in `test_ingest_check.py` (fixture `lookups`, a `run` that takes it):
  - `test_the_check_looks_up_what_is_missing`, parametrized: a new food; a "not in USDA" answer with `last_updated="2020-01-01"`; a match with `match_version=1`; a `food_db.json` put directly with one match removed. After one check the catalog has `usda`, no problem, no email.
  - `test_failed_lookups_never_fail_the_check`, parametrized over `services.usda` in `"timeout", 500, 429, "wrong key"`, `services.gemini` in the same, and an SSM client that raises: `check` returns, and the status is stored.
  - `test_a_rejected_key_is_emailed_the_first_morning_and_weekly`: emails on day 0 and 7, none on days 1 to 6, for each service, and for a parameter deleted from SSM.
  - `test_failing_foods_are_emailed_on_the_third_morning_and_weekly`: `services.usda = 500` → emails on day 2 and day 9 only.
  - `test_an_outage_causes_no_second_email`: a missing ID and a rejected key, each reported on day 0, USDA down on day 1, the cause still there on day 2: one email in all.
  - `test_a_failed_email_on_the_third_morning`: `sns.error` set, `check` raises, the same day again without it: one email, the count still 3.
  - `test_the_counts_stay_when_the_index_cannot_be_built` and `test_the_switch_turned_off_drops_the_problems_and_counts`.
- [ ] **Step 2: Failing tests** elsewhere:
  - `test_handler.py`: `test_what_starts_no_lookups` loses `CHECK`; new `test_the_check_runs_one_lookup_step`: one `lookup` line, then the check's line last with `"outcome": "finished"`, also with `services.usda = "timeout"`; `test_no_name_text_or_key_is_logged` and `test_a_check_logs_and_emails_nothing_from_a_file` get a check with `lookups`, and look at the emails and the status too.
  - `test_problems.py`: `test_the_order_and_the_kinds` with `food` → right after `config_file`; `test_a_food_file_is_no_problem_yet` becomes `test_a_food_file_is_no_problem_with_the_switch_off`.
  - `test_integration.py`: `test_a_broken_food_file_is_no_problem_of_the_email_yet` gets a name for the switch turned off. New, with the switch on: a broken recipe file is emailed the first morning, and is gone after it was corrected; a recipe with a missing ID that was never logged is in the email and in no answer.
- [ ] **Step 3: Run** the four files, expect the new tests to FAIL.
- [ ] **Step 4: Implement,** and add `food_problems` to the list of `ingest` in `infra/build.sh`, before `problems`.
- [ ] **Step 5: Run** the cloud tests and `uv run --group infra pytest infra/tests`, expect PASS.
- [ ] **Step 6: Commit** `feat: look up missing foods in the Ingest Check (BAR-192)`

---

### Task 6: Answers name only what is still wrong

**Files:**
- Modify: `src/omni_pilot_cloud/server/data_age.py`
- Test: `tests_cloud/test_server_get_micronutrients.py`, `tests_cloud/test_integration.py`

**Interfaces — consumes:** the kinds and `food_file_problem_id` (Task 3). The server may not import `food_problems.py`, `jobs.py` or `problems.py`: they aren't in its package.

**Rules,** in `_problem_line`, looked up only when such a problem touches the question:
- `food_file`: left out when `food_files.state` of its file isn't `invalid`.
- `missing_id`, `api_key`, `failing_foods`, `lookups`: left out when no food logged from `first` to `last` is `lookup_failed` or `untranslated`. A logged food without a row in the catalog counts as `lookup_failed`, as in `micronutrients.py`.
- Everything else as today.

- [ ] **Step 1: Failing tests:** in `test_server_get_micronutrients.py`, beside `test_a_problem_that_is_solved_is_not_named`: one test per rule, with the problem named before and left out after the change, and with a missing food only on a day outside of the question. In `test_integration.py`: `test_a_problem_solved_after_the_check_is_not_named`: a check with a wrong Gemini key, the answer has `Open problem: Gemini rejects the API key, so new foods aren't counted.`, the other nine tools don't; then the key works, a new export arrives, and without another check the line is gone.
- [ ] **Step 2: Run** both files, expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the cloud and the infra tests, expect PASS.
- [ ] **Step 5: Commit** `feat: name a food problem in answers only while it lasts (BAR-192)`

---

### Task 7: Documentation and the whole suite

**Files:** `README.md`, `CLAUDE.md`, `CONTEXT.md`, the docstrings of `jobs.py`, `handler.py`, `problems.py`, `ingest_check.py`

- [ ] **Step 1: README,** "The Daily Check": with the food lookups on, the check looks up what is missing; a row in the table for each of the four problems, and what to do about it; `make ingest-check` can take several minutes. Correct the sentences that say a broken food file or a failed lookup causes no email: they now hold only for the switch turned off.
- [ ] **Step 2: CLAUDE.md,** in its style and with the names of the tests: `food_problems.py` among the ingest modules; the changed parts of `ingest_check.py`, `problems.py`, `jobs.py`, `handler.py`, `open_problems.py`, `translator.py` and `data_age.py`; the daily data flow; the invariants (when a morning counts, what is left out and why, a problem closes only when a run shows it, an invalid file and a missing ID share one ID, the server leaves out what is solved). Correct "neither the Ingest Check nor a rebuild starts it" and "A broken food file is no problem yet".
- [ ] **Step 3: CONTEXT.md:** the Ingest Check also looks up missing foods.
- [ ] **Step 4: Find what is left:** `grep -rn "BAR-192\|no problem yet\|starts no lookups\|looks up nothing\|only in the log" README.md CLAUDE.md src tests_cloud` and correct what no longer holds.
- [ ] **Step 5: Run** `make test`, `make test-cloud` and `make lint`, expect all to pass.
- [ ] **Step 6: Commit** `docs: describe the lookups in the Ingest Check (BAR-192)`

## After the plan

Needs the user and is no part of the implementation: the pull request, `make infra-diff`, the deploy of both functions with the switch off, and that the next scheduled check finishes as before.
