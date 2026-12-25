# `make push` merges changes to different foods

BAR-188, part of BAR-185 ("Sharing the food files with people"). Approved on 25 Dec 2026.

## Why

`push` is refused as soon as `food_db.json` changed in S3, even when the changes concern other foods. Soon the cloud will write that file on its own, minutes after a person's push, so this would happen often. After this change, `push` refuses only when another person's edit touches the same food, or when the recipes changed in S3.

It has to be on `main` before the switch day of BAR-185.

## Goals

- Changes to different foods are all kept, from both sides.
- For the same food, a person beats the cloud, and two people-side edits are refused.
- The merge is one function without I/O, which the cloud will use too (BAR-191).

## Not part of this

- The cloud's own writing (BAR-191).
- Merging `custom_foods.yaml`.
- New commands, new steps in the food skills, or new rights for `omni-pilot-app`.

## Approaches

| Approach | Trade-off |
| -- | -- |
| **Reapply the local changes on S3's version, then push as usual (chosen)** | The local files change during a push. An interrupted push leaves S3's version plus the local changes, or is refused next time (see "`push`") |
| Merge in memory and upload the result | Local files stay as they are until the end, but an interrupted push can leave files that match neither side |
| Always fetch and merge before uploading | One path for all cases, but more downloads for every push, and conflicts can still happen in between |

## The merge

A new module in `omni_pilot`, standard library only. It gets three versions of the database: the one that was pulled (base), the caller's own (mine) and S3's (theirs).

**What counts as one unit**

| Unit | Entries |
| -- | -- |
| A food | Its lookup text (`translations`, by `german`) and its match (main table, by `original_name`) together |
| A recipe ingredient | Its entry in `usda_foods`, by `fdc_id` |

The spec says "per entry". A food's two entries are judged together because they depend on each other. If the daily review changes a food's lookup text while the user approves its old match, a merge of single entries would give the new text with the old match, marked as approved.

**Rules per unit.** A deleted entry counts as a change.

| Case | Result |
| -- | -- |
| Only one side changed it | That side's version |
| Both sides have the same content now | That content, no conflict |
| Both changed it, the caller's side doesn't win (the cloud) | S3's version. The caller learns which units it lost |
| Both changed it, the caller's side wins (`push`), and S3's side has a person's edit | Refused, with the names of all such foods |
| Both changed it, the caller's side wins, no person's edit in S3 | The caller's version |

**A person's edit** in S3's version is a lookup text or a mark (`reviewed_fdc_id`, `deferred_fdc_id`, `deferred_query`, `deferred_reason`) that differs from the base and from the caller's version. This covers two first lookup texts for the same new food. An ingredient has none of these, so it never causes a refusal.

`usda_query` in a match is not a lookup text here: the cloud writes it when it matches a food again after `update-mapping`.

**A database that can't be merged** (no JSON, an unknown table, an entry without its key, a key twice) is an error, and `push` refuses.

The result has the form TinyDB writes. S3's entries keep their order and IDs, new ones follow.

## `pull`

It also writes an unchanged copy of the database next to it (`db/.food_db.pulled.json`). The copy counts only if its SHA-256 is the one in the sync state. So a copy from older code counts as missing. `pull` removes it before it writes the first file and writes it again at the end, so an interrupted pull leaves none.

## `push`

1. Upload what changed, as today: conditionally, in the same order. After an upload of the database, the state and then the copy are updated.
2. After a conflict on `food_db.json` or `food_mappings.yaml`: fetch S3's `food_mappings.yaml`, then its `food_db.json`. In this order, because every writer uploads the database first, the database is never older than the mappings.
3. Merge. Write the merged database locally, `food_mappings.yaml` from its lookup texts, S3's database as the new copy, and S3's ETags and hashes as the new sync state. This is the state after a pull with the local changes made again. The copy is removed before the first of these writes and written last. If a push is interrupted in between, nothing in S3 is lost, but the next push that has to merge is refused.
4. Start again with step 1, at most 4 tries.

| Case | What happens |
| -- | -- |
| A person's edit of the same food in S3 | Refused, names the foods. Local files stay as they were |
| No usable copy, S3 has no database, or a database can't be merged | Refused with today's message |
| `custom_foods.yaml` changed here and in S3 | Refused with today's message. The database may be uploaded by then, as today |
| 4 conflicts in a row | An error that says to run `make push` again. Local changes are still there, on top of S3's version |

Every one of these messages has the words "changed in S3 since it was downloaded", because both food skills look for them.

## Tests

- The merge directly: every rule above, for all three tables, with deleted entries.
- `pull` and `push` with the fake S3 client, including a change that arrives between reading and writing, 4 conflicts, an interrupted push, and a missing or outdated copy.
- The messages of the commands.
- By hand after the merge to `main`: the next daily food review has worked.

## Good to know for BAR-191

When the cloud finds a match for a food that wasn't in USDA before, the app's code removes the old record together with its defer mark. To `push` this looks like a person's edit. It then refuses although it wouldn't have to, which is safe but should be avoided there.
