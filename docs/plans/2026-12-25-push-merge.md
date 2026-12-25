# Push Merge Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `make push` merges changes to different foods instead of refusing whenever `food_db.json` changed in S3.

**Architecture:** A new module without I/O merges three versions of the food database, food by food. `pull` keeps an unchanged copy of the database as the merge's base. After a conflict, `push` reapplies the local changes on S3's version in the local files, then uploads as usual, at most 4 tries.

**Tech Stack:** Python, TinyDB's JSON format, pytest.

**Spec:** `docs/specs/2026-12-25-push-merge-design.md`

## Global Constraints

- `omni_pilot` never imports `omni_pilot_cloud` and gets no new dependency (it has to run in a-Shell).
- `src/omni_pilot/food_db_merge.py` imports only the standard library and does no I/O.
- Every message of a conflict contains `changed in S3 since it was downloaded`.
- `custom_foods.yaml` is never merged. Every upload stays conditional. At most 4 tries.
- No new command, no change to the food skills or to AWS rights.
- Public repo: only made-up foods in tests and docs.
- Commit messages: one line, no body.

## Review Focus

- The copy comes from another pull than the sync state (older code, interrupted pull): refuse, never merge against the wrong base. (Task 2, `test_a_copy_from_another_pull_is_not_used`)
- The network fails after the database was uploaded: the next push uploads the mappings, with the foods of both sides. (Task 2, `test_a_push_that_broke_off_is_completed_by_the_next`)
- Food names with quotes, colons, umlauts or the look of another YAML type (`"100"`): the same text in the database and in the mappings after a merge. (Task 2, `test_odd_food_names_survive`)
- The merged file is used further by TinyDB: a food added afterwards overwrites no other. (Task 1, `test_tinydb_can_go_on_with_the_result`)
- Both sides made the same edit: no refusal. (Task 1, `test_the_same_edit_on_both_sides_is_no_conflict`)

---

### Task 1: The merge

**Files:**
- Create: `src/omni_pilot/food_db_merge.py`
- Test: `tests/test_food_db_merge.py`

**Interfaces:**
- Produces:

```python
class MergeConflict(Exception):
    foods: list[str]          # sorted names of the foods both sides edited

class UnmergeableDatabase(Exception): ...

class Merged(NamedTuple):
    body: bytes               # the merged database as TinyDB writes it
    lost: list[str | int]     # foods and FDC IDs whose version from `mine` was dropped

def merge_food_db(base: bytes, mine: bytes, theirs: bytes, *, winner: Literal["mine", "theirs"]) -> Merged
def lookup_texts(body: bytes) -> dict[str, str]   # german → english, empty ones left out
```

- [ ] **Step 1: Write the failing tests**

Helper: `db(foods: dict[str, dict | None] = {}, texts: dict[str, str] = {}, ingredients: dict[int, dict] = {}) -> bytes`. It gives the JSON of `{"translations": {"1": {"german", "english"}}, "_default": {"1": {"original_name", …}}, "usda_foods": {"1": {"fdc_id", …}}}` with IDs from 1, plus `foods_of(body)`, `texts_of(body)` and `ingredients_of(body)`, which read it back by name or FDC ID.

| Test | Assertion |
| -- | -- |
| `test_changes_to_different_foods_are_kept` (parametrized over the three tables) | Mine changes A and adds C, theirs changes B and adds D: the result has all four, `lost == []`, for both winners |
| `test_a_deleted_entry_is_a_change` (three tables) | Mine deletes A, theirs changes B: A is gone, B is theirs. The same the other way round |
| `test_a_persons_edit_of_the_same_food_is_refused` (parametrized: `reviewed_fdc_id` added, changed, removed; `deferred_fdc_id`, `deferred_query`, `deferred_reason` added; lookup text changed; match deleted together with a changed text) | Mine changed `per_100g` of A, theirs has the edit: `MergeConflict` with `foods == ["A"]` |
| `test_all_refused_foods_are_named` | Edits of B and A: `foods == ["A", "B"]` |
| `test_the_local_version_beats_the_cloud` | Mine adds `reviewed_fdc_id` to A, theirs picked A again (`usda_fdc_id`, `per_100g`, no mark): mine is kept, `lost == []` |
| `test_a_new_lookup_text_beats_the_clouds_match` | Mine changed A's text and deleted its match, theirs only changed the match: mine's text, no match for A |
| `test_a_new_lookup_text_in_s3_and_an_approval_of_the_old_match_are_refused` | Theirs changed A's text and has a new match, mine approved the old one: `MergeConflict` |
| `test_a_new_match_for_a_changed_lookup_text_is_not_a_persons_edit` | Base has A's text but no match, theirs adds a match with `usda_query`, mine changes the text again: mine is kept |
| `test_two_first_lookup_texts_are_refused` | A is new on both sides with different texts: `MergeConflict` |
| `test_the_same_edit_on_both_sides_is_no_conflict` | Both add the same mark to A, theirs also has a changed `per_100g`: no refusal, mine is kept. Both have equal entries: result equals theirs |
| `test_the_same_ingredient_never_refuses` | Both add FDC ID 1 with different `last_updated`: mine with `winner="mine"`; theirs and `lost == [1]` with `winner="theirs"` |
| `test_the_cloud_drops_its_result` | `winner="theirs"`, both changed A (with and without a mark in theirs): theirs is kept, `lost == ["A"]` |
| `test_nothing_of_mine_gives_s3s_bytes` | Mine equals base, theirs is written with `indent=1`: `merged.body == theirs` byte for byte |
| `test_s3s_entries_keep_their_ids` | Theirs has rows `"3"` and `"7"`, mine adds one: rows `"3"`, `"7"`, `"8"` in this order |
| `test_tinydb_can_go_on_with_the_result` | Write the result to `tmp_path`, open it with TinyDB, insert a food: all earlier foods are still there |
| `test_a_database_that_cannot_be_merged` (parametrized over the three positions and: `b""`, `b"db1"`, `b"[]"`, an unknown table, a row without its key, the same key twice, a row ID that is no number) | `UnmergeableDatabase`. The message holds no food name |
| `test_lookup_texts` | `{"A": "x"}` for texts A → `"x"`, B → `""` |

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_food_db_merge.py -q`
Expected: error, `No module named 'omni_pilot.food_db_merge'`

- [ ] **Step 3: Implement the module**

- Table → key field: `translations` → `german`, `_default` → `original_name`, `usda_foods` → `fdc_id`. A missing table reads as empty.
- A unit is a food (its rows in `translations` and `_default`, compared as a pair) or an ingredient (its row in `usda_foods`). Compare units, never single rows.
- `PERSON_MARKS = ("reviewed_fdc_id", "deferred_fdc_id", "deferred_query", "deferred_reason")`. A person's edit: the lookup text or one of the marks in theirs differs from base **and** from mine (a missing row or field is `None`).
- Collect all refused foods before raising.
- When the merged tables equal theirs, return `theirs` itself. Otherwise `json.dumps(tables).encode("utf-8")`, as TinyDB writes it: theirs' rows in their place, new ones after them with the highest ID + 1.
- Raise outside of `except` blocks (or `from None`): the cloud logs these errors, and a JSON error could show content.

- [ ] **Step 4: Run them to see them pass**

Run: `uv run pytest tests/test_food_db_merge.py -q && make lint`
Expected: all pass, no lint error

- [ ] **Step 5: Commit**

```bash
git add src/omni_pilot/food_db_merge.py tests/test_food_db_merge.py
git commit -m "feat: merge two versions of the food database food by food (BAR-188)"
```

### Task 2: `pull` keeps a copy, `push` merges

**Files:**
- Modify: `src/omni_pilot/sync.py`
- Modify: `tests/helpers.py` (`FakeS3Client`)
- Test: `tests/test_sync.py`

**Interfaces:**
- Consumes: `merge_food_db`, `lookup_texts`, `MergeConflict`, `UnmergeableDatabase` from Task 1; `omni_pilot.parser.generate_food_mappings(foods, existing_mappings, output_path)`.
- Produces: `pulled_copy_path(db_path: str) -> str` (`.food_db.pulled.json` beside the database), `MAX_PUSH_TRIES = 4`, `class StillChangingError(SyncError)`. The signatures of `pull` and `push` stay.

- [ ] **Step 1: Write the failing tests**

`FakeS3Client` gets `on_put: Callable[[str], None] | None = None`, called with the key before a `put` checks its conditions, so a test can change `objects` between `push`'s read and its write.

The tests use real little databases and a mappings file made with `generate_food_mappings`, all pulled first. "The cloud adds B" means that `objects` gets a new `food_db.json` and `food_mappings.yaml` with new ETags.

| Test | Assertion |
| -- | -- |
| `test_pull_keeps_a_copy_of_the_database` | The copy has S3's bytes. After a local change and a push, it has the pushed bytes |
| `test_push_merges_a_change_to_another_food` | Local approval of A, the cloud adds B: `push` returns `["database"]`. S3's database has both, the local file equals S3's, S3's mappings are unchanged and the local ones equal them. A second `push` returns `[]` |
| `test_push_writes_the_mappings_from_the_merged_database` | Local new text for A (both files), the cloud adds B: returns `["database", "mappings"]`, S3's mappings have A's new text and B |
| `test_a_change_while_pushing_is_merged_too` | `on_put` adds another food at the first retry of the database: S3 ends with all changes |
| `test_the_mappings_alone_can_conflict` | `on_put` changes both S3 files right before the mappings' upload: S3 ends with all changes in both files |
| `test_push_gives_up_after_four_tries` | `on_put` adds a food at every upload of the database: `StillChangingError` with `changed in S3 since it was downloaded`, 4 puts, the approval of A is still in the local file. Without `on_put`, the next `push` works |
| `test_push_refuses_two_edits_of_the_same_food` | S3 has a mark for A, local another change of A: `S3Error`, kind `conflict`, text below. All local files, the copy, the state and S3 are unchanged |
| `test_push_refuses_without_a_copy` | Copy deleted, the cloud adds B: `conflict` with today's text, S3 and local files unchanged |
| `test_a_copy_from_another_pull_is_not_used` | Copy overwritten with another valid database: as above |
| `test_push_refuses_when_s3_has_no_database` | Mappings conflict and `food_db.json` is gone from S3: `conflict` with today's text naming `food_mappings.yaml` |
| `test_changed_recipes_are_never_merged` | Local change of the recipes and the approval, the cloud adds B, S3's recipes changed: `conflict` naming `custom_foods.yaml`, S3's recipes unchanged, the database is merged |
| `test_a_push_that_broke_off_is_completed_by_the_next` | Local new text for A, the cloud adds B, `on_put` raises `S3Error("network", …)` for the mappings: the error gets through. The next `push` returns `["mappings"]`, with A and B in it |
| `test_a_failed_read_after_a_conflict_changes_nothing` | `fail_get_on = "food_db.json"` after the pull: `network` error, local files unchanged |
| `test_odd_food_names_survive` | Foods `Öl "extra": 5%`, `100` (as text) and `it's` after a merge: `load_food_mappings` of S3's mappings equals `lookup_texts` of S3's database |

The existing tests stay as they are, `test_conflict_on_database_stops_before_mappings` with its exact text included.

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_sync.py -q`
Expected: the new tests fail, the old ones pass

- [ ] **Step 3: Implement**

- `pull` writes the copy after the data files and before the state.
- Split today's loop of `push` into a helper that uploads what changed. After an upload of `food_db.json` it writes the copy, then the state.
- On a conflict of `food_db.json` or `food_mappings.yaml`, before the 4th try is used up, reapply the local changes:
  1. The copy, only if its SHA-256 is the state's `sha256` of `food_db.json`.
  2. Fetch `food_mappings.yaml` first, then `food_db.json`. Every writer uploads the database first, so the database is never older than the mappings.
  3. `merge_food_db(copy, local, s3, winner="mine")`.
  4. The new mappings: put S3's file into a temporary folder, run `generate_food_mappings([], lookup_texts(merged), path)` on it and read it back. It leaves a file with the same mappings alone, so nothing is uploaded without need.
  5. Only now write, atomically: mappings, merged database, copy (S3's bytes), state (S3's ETags and hashes; absent mappings as `{"etag": None, "sha256": None}`).
  6. Print `S3 changed meanwhile — your changes were merged with it`.
- No usable copy, no database in S3 or `UnmergeableDatabase`: today's conflict text, with the file whose upload was refused.
- `MergeConflict`: `S3Error("conflict", …)` with `food_db.json changed in S3 since it was downloaded, and the same foods were edited on another device or by the daily routine: "A", "B". Nothing more was uploaded.`
- 4th conflict: `StillChangingError("<key> changed in S3 since it was downloaded, 4 times in a row while pushing.")`
- A label is in the result once, in upload order.
- Update the module's docstring.

- [ ] **Step 4: Run them to see them pass**

Run: `uv run pytest -q && make lint`
Expected: all pass, no lint error

- [ ] **Step 5: Commit**

```bash
git add src/omni_pilot/sync.py tests/helpers.py tests/test_sync.py
git commit -m "feat: push merges changes to different foods (BAR-188)"
```

### Task 3: Messages of the commands, and the docs

**Files:**
- Modify: `src/omni_pilot/cli.py` (`_push_or_exit`)
- Modify: `CLAUDE.md`, `README.md`
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: `StillChangingError` from Task 2.

- [ ] **Step 1: Write the failing tests**

Beside the existing push tests, through the commands with `FakeS3Client`:

| Test | Assertion |
| -- | -- |
| `test_push_names_the_foods_edited_twice` | Exit code 1. The output has `changed in S3 since it was downloaded`, `"A"` and ``Run `make pull` (it replaces your local changes), redo them, then push again.`` |
| `test_push_that_gave_up_says_to_push_again` | Exit code 1. The output has `changed in S3 since it was downloaded` and ``Your local changes are kept. Run `make push` again.``, and not `make pull` |
| `test_update_mapping_goes_through_when_another_food_changed` | The cloud adds B between pull and push: exit code 0, S3 has the new text and B |
| `test_analyze_that_gave_up_says_to_run_it_again` | `push` raises `StillChangingError`: exit code 1, `Results were not saved to S3:` and `Run analyze again.`, and not `make push` |

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_cli.py -q`
Expected: `test_push_that_gave_up_says_to_push_again` fails. The others may pass already: they pin what Task 2 made possible

- [ ] **Step 3: Implement and update the docs**

- `_push_or_exit`: a `StillChangingError` gets the hint ``Your local changes are kept. Run `make push` again.``
- `CLAUDE.md`: in "S3 storage", the copy, the merge and `food_db_merge.py`. In "Key invariants", replace "there is no merge" in the Push entry with the rules (a food's lookup text and match are one unit, who wins, what refuses, the fetch order, 4 tries) and name the tests that pin them.
- `README.md`, "Sharing Data Across Devices (S3)": the bullet "Push never overwrites a newer file" says what is merged, when a push is refused and what to do then.

- [ ] **Step 4: Run everything**

Run: `make test && make lint && make test-cloud`
Expected: all pass

- [ ] **Step 5: Commit**

```bash
git add src/omni_pilot/cli.py tests/test_cli.py CLAUDE.md README.md
git commit -m "feat: say what to do when a push gives up, and document the merge (BAR-188)"
```

## After the merge to `main`

- [ ] The next daily food review (9:00 Berlin time) has worked. Only then BAR-188 is done.
