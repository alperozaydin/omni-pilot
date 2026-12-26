"""Pull and push of the app's data files between this device and S3.

S3 is the source of truth: `pull` replaces the local copies, `push` uploads
only what changed and only if S3 still holds the version that was pulled. If
it doesn't, `push` makes the local changes to the food database again on S3's
version (`food_db_merge`) and tries once more. The recipes are never merged.
"""

import hashlib
import json
import os
import tempfile
from typing import NamedTuple

from omni_pilot.food_db_merge import MergeConflict, UnmergeableDatabase, lookup_texts, merge_food_db
from omni_pilot.macrofactor import EXPORTS_PREFIX, MacroFactorError, export_key, read_export
from omni_pilot.parser import generate_food_mappings
from omni_pilot.s3 import S3Client, S3Error

EXPORTS_DIR = "data"  # where pull_exports puts the exports, and where the tools read them

DATABASE_KEY = "food_db.json"
MAPPINGS_KEY = "food_mappings.yaml"
RECIPES_KEY = "custom_foods.yaml"

MAX_PUSH_TRIES = 4


class DataFile(NamedTuple):
    key: str
    path: str
    label: str


class SyncError(Exception):
    """A pull or push cannot go on; the message says why."""


class StillChangingError(SyncError):
    """S3 changed during every try of a push. The local changes are kept, so the same push can run again."""


def data_files(db_path: str, mappings_path: str, custom_foods_path: str) -> list[DataFile]:
    """The three data files in push order (the database goes first)."""
    return [
        DataFile(DATABASE_KEY, db_path, "database"),
        DataFile(MAPPINGS_KEY, mappings_path, "mappings"),
        DataFile(RECIPES_KEY, custom_foods_path, "recipes"),
    ]


def state_path(db_path: str) -> str:
    return os.path.join(os.path.dirname(db_path), ".s3_state.json")


def pulled_copy_path(db_path: str) -> str:
    """The database as S3 had it at the last pull or push: what a push merges against."""
    return os.path.join(os.path.dirname(db_path), ".food_db.pulled.json")


def _path_of(key: str, files: list[DataFile]) -> str:
    return next(f.path for f in files if f.key == key)


def _write_atomic(path: str, body: bytes) -> None:
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(body)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def _remove_pulled_copy(db_path: str) -> None:
    """Before files from S3 replace local ones: if that breaks off, S3's changes would count as local ones."""
    path = pulled_copy_path(db_path)
    if os.path.exists(path):
        os.remove(path)


def _sha256(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def _save_state(state_file: str, state: dict[str, dict]) -> None:
    _write_atomic(state_file, json.dumps({"files": state}, indent=2).encode("utf-8"))


def _load_state(state_file: str) -> dict[str, dict] | None:
    try:
        with open(state_file, encoding="utf-8") as f:
            files = json.load(f)["files"]
        if not isinstance(files, dict):
            return None
        return files
    except (OSError, ValueError, KeyError, TypeError):
        return None


def pull(client: S3Client, files: list[DataFile], state_file: str) -> list[str]:
    """Replace the local data files with S3's. Returns the labels found in S3."""
    fetched = [(f, client.get(f.key)) for f in files]
    if all(result is None for _, result in fetched):
        raise SyncError(
            f"S3 bucket {client.config.bucket} has none of the data files — "
            "wrong bucket, or the one-time copy was not done"
        )

    previous = _load_state(state_file) or {}
    state: dict[str, dict] = {}
    found: list[str] = []
    pulled_database: bytes | None = None
    _remove_pulled_copy(_path_of(DATABASE_KEY, files))
    for f, result in fetched:
        if result is None:
            # Delete only a copy that came from S3; a file never uploaded is kept for push.
            came_from_s3 = (previous.get(f.key) or {}).get("etag") is not None
            if os.path.exists(f.path):
                if came_from_s3:
                    os.remove(f.path)
                else:
                    print(f"{f.label}: not in S3 — kept the local file; push uploads it")
            state[f.key] = {"etag": None, "sha256": None}
        else:
            body, etag = result
            _write_atomic(f.path, body)
            state[f.key] = {"etag": etag, "sha256": _sha256(body)}
            found.append(f.label)
            if f.key == DATABASE_KEY:
                pulled_database = body
    # Before the state, whose SHA-256 says whether the copy is the one of this pull.
    if pulled_database is not None:
        _write_atomic(pulled_copy_path(_path_of(DATABASE_KEY, files)), pulled_database)
    _save_state(state_file, state)
    return found


def push(client: S3Client, files: list[DataFile], state_file: str) -> list[str]:
    """Upload the data files that changed since the last pull. Returns their labels.

    When the database or the mappings changed in S3 meanwhile, the local
    changes are merged with them first, in the local files too.
    """
    state = _load_state(state_file)
    if state is None:
        print("no sync state — uploading as new files")
        state = {}

    uploaded: list[str] = []
    for tries_left in reversed(range(MAX_PUSH_TRIES)):
        refused = _upload_changed(client, files, state, state_file, uploaded)
        if refused is None:
            return uploaded
        if refused == RECIPES_KEY:
            raise _changed_in_s3(refused)
        if tries_left:
            _reapply_local_changes(client, files, state, state_file, refused)
            print("S3 changed meanwhile — your changes were merged with it")
    raise StillChangingError(
        f"{refused} changed in S3 since it was downloaded, {MAX_PUSH_TRIES} times in a row while pushing."
    )


def _changed_in_s3(key: str) -> S3Error:
    return S3Error(
        "conflict",
        f"{key} changed in S3 since it was downloaded (the cloud, another device "
        "or the daily routine wrote it). Nothing more was uploaded.",
    )


def _upload_changed(
    client: S3Client, files: list[DataFile], state: dict[str, dict], state_file: str, uploaded: list[str]
) -> str | None:
    """Upload what differs from the state, adding the labels to `uploaded`. Returns the key S3 refused, if any."""
    for f in files:
        recorded = state.get(f.key) or {}
        etag = recorded.get("etag")
        recorded_sha = recorded.get("sha256")

        if not os.path.exists(f.path):
            if etag is not None:
                raise SyncError(
                    f"{f.path} was deleted locally after it was downloaded; "
                    "deleting files in S3 is not supported"
                )
            continue

        with open(f.path, "rb") as fh:
            body = fh.read()
        sha = _sha256(body)
        if sha == recorded_sha:
            continue

        try:
            if etag is not None:
                new_etag = client.put(f.key, body, if_match=etag)
            else:
                new_etag = client.put(f.key, body, if_none_match=True)
        except S3Error as e:
            if e.kind != "conflict":
                raise
            return f.key

        # The state first: without it the next push would be refused, without the copy only a merge is.
        state[f.key] = {"etag": new_etag, "sha256": sha}
        _save_state(state_file, state)
        if f.key == DATABASE_KEY:
            _write_atomic(pulled_copy_path(f.path), body)
        uploaded.append(f.label)
    return None


def _reapply_local_changes(
    client: S3Client, files: list[DataFile], state: dict[str, dict], state_file: str, refused: str
) -> None:
    """Leave the local files as a pull right now would, with the local changes to the database made again.

    Nothing is written when that fails. `refused` is the file whose upload S3 refused.
    """
    db_path = _path_of(DATABASE_KEY, files)
    base = _pulled_copy(db_path, state)
    # Mappings missing in the state were never downloaded (there was no sync state), so they aren't replaced.
    if base is None or MAPPINGS_KEY not in state:
        raise _changed_in_s3(refused)

    # The mappings first: every writer uploads the database first, so it is never older than they are.
    s3_mappings = client.get(MAPPINGS_KEY)
    s3_database = client.get(DATABASE_KEY)
    if s3_database is None:
        raise _changed_in_s3(refused)
    s3_body, s3_etag = s3_database
    with open(db_path, "rb") as f:
        local = f.read()
    try:
        merged = merge_food_db(base, local, s3_body, winner="mine").body
    except UnmergeableDatabase as e:
        raise _changed_in_s3(refused) from e
    except MergeConflict as e:
        foods = ", ".join(f'"{food}"' for food in e.foods)
        raise S3Error(
            "conflict",
            f"{DATABASE_KEY} changed in S3 since it was downloaded, and the same foods were edited on "
            f"another device or by the daily routine: {foods}. Nothing more was uploaded.",
        ) from e
    mappings = _mappings_file(s3_mappings[0] if s3_mappings else None, lookup_texts(merged))

    _remove_pulled_copy(db_path)
    _write_atomic(_path_of(MAPPINGS_KEY, files), mappings)
    _write_atomic(db_path, merged)
    state[DATABASE_KEY] = {"etag": s3_etag, "sha256": _sha256(s3_body)}
    state[MAPPINGS_KEY] = (
        {"etag": s3_mappings[1], "sha256": _sha256(s3_mappings[0])} if s3_mappings else {"etag": None, "sha256": None}
    )
    _save_state(state_file, state)
    _write_atomic(pulled_copy_path(db_path), s3_body)


def _pulled_copy(db_path: str, state: dict[str, dict]) -> bytes | None:
    """The copy of the pulled database, or None if it isn't the version the state is about."""
    try:
        with open(pulled_copy_path(db_path), "rb") as f:
            copy = f.read()
    except OSError:
        return None
    return copy if _sha256(copy) == (state.get(DATABASE_KEY) or {}).get("sha256") else None


def _mappings_file(current: bytes | None, texts: dict[str, str]) -> bytes:
    """food_mappings.yaml with these lookup texts: `current` byte for byte if it has the same ones."""
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, MAPPINGS_KEY)
        if current is not None:
            with open(path, "wb") as f:
                f.write(current)
        generate_food_mappings([], texts, path)
        with open(path, "rb") as f:
            return f.read()


def upload_export(client: S3Client, path: str) -> tuple[str, bool] | None:
    """Upload an export unless S3 already holds it. Returns (key, uploaded), None if it has no dates."""
    with open(path, "rb") as f:
        body = f.read()
    try:
        key = export_key(body, read_export(body))
    except MacroFactorError as e:
        raise MacroFactorError(f"{path}: {e}") from e
    if key is None:
        return None
    try:
        client.put(key, body, if_none_match=True)
    except S3Error as e:
        if e.kind != "conflict":
            raise
        return key, False
    return key, True


def pull_exports(client: S3Client, exports_dir: str = EXPORTS_DIR) -> list[str]:
    """Download the exports S3 holds that exports_dir lacks. Returns the file names."""
    have = set(os.listdir(exports_dir)) if os.path.isdir(exports_dir) else set()
    pulled: list[str] = []
    for key in client.list(EXPORTS_PREFIX):
        name = key.removeprefix(EXPORTS_PREFIX)
        if not name or name in have:
            continue
        result = client.get(key)
        if result is None:
            continue
        _write_atomic(os.path.join(exports_dir, name), result[0])
        pulled.append(name)
    return pulled
