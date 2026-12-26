import json
import os
import re
import shutil

import pytest

from omni_pilot import sync
from omni_pilot.config import load_food_mappings
from omni_pilot.macrofactor import MacroFactorError
from omni_pilot.parser import generate_food_mappings
from omni_pilot.s3 import S3Error
from omni_pilot.sync import (
    StillChangingError,
    SyncError,
    data_files,
    pull,
    pull_exports,
    pulled_copy_path,
    push,
    state_path,
    upload_export,
)
from tests.helpers import (
    WORKOUT_LOG_HEADERS,
    FakeS3Client,
    food_db,
    food_row,
    foods_of,
    sheet,
    texts_of,
    write_food_log,
    write_strength_export,
    write_workbook,
)


def setup(tmp_path):
    files = data_files(
        str(tmp_path / "db" / "food_db.json"),
        str(tmp_path / "config" / "food_mappings.yaml"),
        str(tmp_path / "config" / "custom_foods.yaml"),
    )
    return files, state_path(files[0].path)


def s3_with_all():
    return FakeS3Client(
        {
            "food_db.json": (b"db1", '"e1"'),
            "food_mappings.yaml": (b"map1", '"e2"'),
            "custom_foods.yaml": (b"rec1", '"e3"'),
        }
    )


def read(path):
    with open(path, "rb") as f:
        return f.read()


def state(state_file):
    with open(state_file) as f:
        return json.load(f)["files"]


def test_state_path_next_to_database():
    assert state_path("/a/db/food_db.json") == "/a/db/.s3_state.json"


def test_pull_writes_files_and_state(tmp_path):
    files, sf = setup(tmp_path)
    found = pull(s3_with_all(), files, sf)
    assert found == ["database", "mappings", "recipes"]
    assert read(files[0].path) == b"db1"
    assert read(files[2].path) == b"rec1"
    s = state(sf)
    assert s["food_db.json"]["etag"] == '"e1"'
    assert len(s["food_db.json"]["sha256"]) == 64


def test_pull_creates_missing_folders(tmp_path):
    files, sf = setup(tmp_path)
    assert not (tmp_path / "db").exists()
    pull(s3_with_all(), files, sf)
    assert (tmp_path / "db").is_dir() and (tmp_path / "config").is_dir()


def test_pull_deletes_local_file_that_came_from_s3_and_is_gone(tmp_path):
    files, sf = setup(tmp_path)
    client = s3_with_all()
    pull(client, files, sf)
    del client.objects["custom_foods.yaml"]
    found = pull(client, files, sf)
    assert found == ["database", "mappings"]
    assert not os.path.exists(files[2].path)
    assert state(sf)["custom_foods.yaml"] == {"etag": None, "sha256": None}


def keep_local_recipes_never_in_s3(tmp_path):
    files, sf = setup(tmp_path)
    client = s3_with_all()
    del client.objects["custom_foods.yaml"]
    os.makedirs(os.path.dirname(files[2].path))
    with open(files[2].path, "wb") as f:
        f.write(b"local recipes")
    found = pull(client, files, sf)
    return files, sf, client, found


def test_pull_keeps_local_file_never_in_s3(tmp_path, capsys):
    files, sf, _, found = keep_local_recipes_never_in_s3(tmp_path)
    assert found == ["database", "mappings"]
    assert read(files[2].path) == b"local recipes"
    assert state(sf)["custom_foods.yaml"] == {"etag": None, "sha256": None}
    assert "recipes: not in S3 — kept the local file; push uploads it" in capsys.readouterr().out


def test_pull_keeps_local_file_when_state_says_absent(tmp_path, capsys):
    files, sf = setup(tmp_path)
    client = s3_with_all()
    del client.objects["custom_foods.yaml"]
    pull(client, files, sf)  # state: custom_foods.yaml absent (etag null)
    with open(files[2].path, "wb") as f:
        f.write(b"new recipes")
    pull(client, files, sf)
    assert read(files[2].path) == b"new recipes"
    assert "recipes: not in S3 — kept the local file" in capsys.readouterr().out


def test_push_uploads_kept_local_file_as_new(tmp_path):
    files, sf, client, _ = keep_local_recipes_never_in_s3(tmp_path)
    assert push(client, files, sf) == ["recipes"]
    assert [(p["key"], p["if_match"], p["if_none_match"]) for p in client.puts] == [
        ("custom_foods.yaml", None, True)
    ]
    assert client.objects["custom_foods.yaml"][0] == b"local recipes"


def test_pull_all_absent_stops_without_touching_local(tmp_path):
    files, sf = setup(tmp_path)
    os.makedirs(os.path.dirname(files[0].path))
    with open(files[0].path, "wb") as f:
        f.write(b"local")
    with pytest.raises(SyncError) as e:
        pull(FakeS3Client(bucket="my-bucket"), files, sf)
    assert "my-bucket" in str(e.value) and "one-time copy" in str(e.value)
    assert read(files[0].path) == b"local"
    assert not os.path.exists(sf)


def test_failed_get_leaves_old_local_files(tmp_path):
    files, sf = setup(tmp_path)
    os.makedirs(os.path.dirname(files[0].path))
    with open(files[0].path, "wb") as f:
        f.write(b"local")
    client = s3_with_all()
    client.fail_get_on = "food_mappings.yaml"
    with pytest.raises(S3Error):
        pull(client, files, sf)
    assert read(files[0].path) == b"local"
    assert not os.path.exists(sf)


def test_pull_writes_atomically(tmp_path):
    files, sf = setup(tmp_path)
    pull(s3_with_all(), files, sf)
    leftovers = [n for d in ("db", "config") for n in os.listdir(tmp_path / d) if n.startswith(".tmp")]
    assert leftovers == []


def pulled(tmp_path):
    files, sf = setup(tmp_path)
    client = s3_with_all()
    pull(client, files, sf)
    client.calls.clear()
    return files, sf, client


def test_push_skips_unchanged(tmp_path):
    files, sf, client = pulled(tmp_path)
    assert push(client, files, sf) == []
    assert client.puts == []


def test_push_sends_recorded_etag(tmp_path):
    files, sf, client = pulled(tmp_path)
    with open(files[0].path, "wb") as f:
        f.write(b"db2")
    assert push(client, files, sf) == ["database"]
    assert client.puts[0]["if_match"] == '"e1"'
    assert client.puts[0]["if_none_match"] is False
    assert client.objects["food_db.json"][0] == b"db2"
    assert state(sf)["food_db.json"]["etag"] == client.objects["food_db.json"][1]


def test_push_absent_at_pull_uses_if_none_match(tmp_path):
    files, sf = setup(tmp_path)
    client = s3_with_all()
    del client.objects["custom_foods.yaml"]
    pull(client, files, sf)
    with open(files[2].path, "wb") as f:
        f.write(b"new recipes")
    assert push(client, files, sf) == ["recipes"]
    assert client.puts[0]["if_none_match"] is True
    assert client.puts[0]["if_match"] is None


def test_push_absent_both_sides_skipped(tmp_path):
    files, sf = setup(tmp_path)
    client = s3_with_all()
    del client.objects["custom_foods.yaml"]
    pull(client, files, sf)
    assert push(client, files, sf) == []
    assert client.puts == []


def test_conflict_on_database_stops_before_mappings(tmp_path):
    files, sf, client = pulled(tmp_path)
    for f in files[:2]:
        with open(f.path, "wb") as fh:
            fh.write(b"changed")
    client.objects["food_db.json"] = (b"other", '"e9"')
    with pytest.raises(S3Error) as e:
        push(client, files, sf)
    assert e.value.kind == "conflict"
    msg = str(e.value)
    assert msg == (
        "food_db.json changed in S3 since it was downloaded (the cloud, another device or the daily routine "
        "wrote it). Nothing more was uploaded."
    )
    assert [p["key"] for p in client.puts] == ["food_db.json"]


def test_state_updated_after_each_success(tmp_path):
    files, sf, client = pulled(tmp_path)
    for f in files[:2]:
        with open(f.path, "wb") as fh:
            fh.write(b"changed")
    client.objects["food_mappings.yaml"] = (b"other", '"e9"')
    with pytest.raises(S3Error):
        push(client, files, sf)
    s = state(sf)
    assert s["food_db.json"]["etag"] == client.objects["food_db.json"][1]
    assert s["food_mappings.yaml"]["etag"] == '"e2"'


def test_no_state_treats_all_as_absent(tmp_path, capsys):
    files, sf = setup(tmp_path)
    for f in files:
        os.makedirs(os.path.dirname(f.path), exist_ok=True)
        with open(f.path, "wb") as fh:
            fh.write(b"local")
    client = FakeS3Client({"food_mappings.yaml": (b"s3 version", '"x"')})
    with pytest.raises(S3Error) as e:
        push(client, files, sf)
    assert e.value.kind == "conflict"
    assert all(p["if_none_match"] for p in client.puts)
    assert client.objects["food_mappings.yaml"][0] == b"s3 version"
    assert "no sync state — uploading as new files" in capsys.readouterr().out


def test_unreadable_state_treated_as_no_state(tmp_path, capsys):
    files, sf, client = pulled(tmp_path)
    with open(sf, "w") as f:
        f.write("{not json")
    with pytest.raises(S3Error) as e:
        push(client, files, sf)
    assert e.value.kind == "conflict"
    assert "no sync state" in capsys.readouterr().out


def test_deleted_locally_after_pull_stops(tmp_path):
    files, sf, client = pulled(tmp_path)
    os.remove(files[1].path)
    with pytest.raises(SyncError):
        push(client, files, sf)


# --- push merges ---

MATCH = {"usda_fdc_id": 11, "per_100g": {"iron_mg": 1.0}}
APPROVED = {**MATCH, "reviewed_fdc_id": 11}
CHANGED_IN_S3 = "changed in S3 since it was downloaded"


class FoodFiles:
    """Local files pulled from S3, where one food, A, has the lookup text "a" and a match."""

    def __init__(self, tmp_path):
        self.tmp_path = tmp_path
        self.files, self.state_file = setup(tmp_path)
        self.db_path, self.mappings_path, self.recipes_path = (f.path for f in self.files)
        self.copy_path = pulled_copy_path(self.db_path)
        self.client = FakeS3Client({"custom_foods.yaml": (b"rec1", '"e3"')})
        self.writes = 0
        self.change_s3({"A": MATCH}, {"A": "a"})
        pull(self.client, self.files, self.state_file)
        self.client.calls.clear()

    def mappings(self, texts) -> bytes:
        path = self.tmp_path / "mappings-for-s3.yaml"
        path.unlink(missing_ok=True)
        generate_food_mappings([], texts, str(path))
        return path.read_bytes()

    def change_s3(self, foods=None, texts=None):
        """Another writer reads S3's database, changes these foods and writes database and mappings."""
        body, _ = self.client.objects.get("food_db.json", (food_db(), ""))
        texts = texts_of(body) | (texts or {})
        self.writes += 1
        self.client.objects["food_db.json"] = (
            food_db(foods_of(body) | (foods or {}), texts), f'"other-db-{self.writes}"'
        )
        self.client.objects["food_mappings.yaml"] = (self.mappings(texts), f'"other-map-{self.writes}"')

    def change_locally(self, foods=None, texts=None):
        body = read(self.db_path)
        all_texts = texts_of(body) | (texts or {})
        with open(self.db_path, "wb") as f:
            f.write(food_db(foods_of(body) | (foods or {}), all_texts))
        generate_food_mappings([], all_texts, self.mappings_path)

    def push(self):
        return push(self.client, self.files, self.state_file)

    def in_s3(self, key="food_db.json") -> bytes:
        return self.client.objects[key][0]

    def mappings_in_s3(self) -> dict[str, str]:
        path = self.tmp_path / "mappings-from-s3.yaml"
        path.write_bytes(self.in_s3("food_mappings.yaml"))
        return load_food_mappings(str(path))

    def local(self) -> dict[str, bytes]:
        """Every local file, the copy and the sync state too."""
        paths = [p for folder in ("db", "config") for p in (self.tmp_path / folder).iterdir()]
        return {p.name: p.read_bytes() for p in paths}


@pytest.fixture
def food_files(tmp_path):
    return FoodFiles(tmp_path)


def test_pull_keeps_a_copy_of_the_database(food_files):
    assert food_files.copy_path == os.path.join(os.path.dirname(food_files.db_path), ".food_db.pulled.json")
    assert read(food_files.copy_path) == food_files.in_s3()

    food_files.change_locally({"A": APPROVED})
    assert foods_of(read(food_files.copy_path)) == {"A": MATCH}
    food_files.push()

    assert foods_of(read(food_files.copy_path)) == {"A": APPROVED}


def test_push_merges_a_change_to_another_food(food_files, capsys):
    food_files.change_locally({"A": APPROVED})
    food_files.change_s3({"B": MATCH}, {"B": "b"})
    their_mappings = food_files.client.objects["food_mappings.yaml"]

    assert food_files.push() == ["database"]

    assert foods_of(food_files.in_s3()) == {"A": APPROVED, "B": MATCH}
    assert read(food_files.db_path) == food_files.in_s3()
    assert food_files.client.objects["food_mappings.yaml"] == their_mappings
    assert read(food_files.mappings_path) == their_mappings[0]
    # Every writer uploads the database first, so read in this order it is never older than the mappings.
    assert [key for op, key in food_files.client.calls if op == "get"] == ["food_mappings.yaml", "food_db.json"]
    assert "S3 changed meanwhile — your changes were merged with it" in capsys.readouterr().out
    assert food_files.push() == []


def test_push_writes_the_mappings_from_the_merged_database(food_files):
    food_files.change_locally(texts={"A": "a, raw"})
    food_files.change_s3({"B": MATCH}, {"B": "b"})

    assert food_files.push() == ["database", "mappings"]

    assert food_files.mappings_in_s3() == {"A": "a, raw", "B": "b"}
    assert read(food_files.mappings_path) == food_files.in_s3("food_mappings.yaml")


def test_a_change_while_pushing_is_merged_too(food_files):
    food_files.change_locally({"A": APPROVED})
    food_files.change_s3({"B": MATCH}, {"B": "b"})

    def add_c_at_the_retry(key):
        if [p["key"] for p in food_files.client.puts] == ["food_db.json"] * 2:
            food_files.change_s3({"C": MATCH}, {"C": "c"})

    food_files.client.on_put = add_c_at_the_retry

    assert food_files.push() == ["database"]
    assert foods_of(food_files.in_s3()) == {"A": APPROVED, "B": MATCH, "C": MATCH}
    assert food_files.mappings_in_s3() == {"A": "a", "B": "b", "C": "c"}


def test_the_mappings_alone_can_conflict(food_files):
    food_files.change_locally(texts={"A": "a, raw"})

    def add_b_before_the_mappings(key):
        if key == "food_mappings.yaml":
            food_files.client.on_put = None
            food_files.change_s3({"B": MATCH}, {"B": "b"})

    food_files.client.on_put = add_b_before_the_mappings

    assert food_files.push() == ["database"]  # the other writer's mappings have the new text of A already
    assert texts_of(food_files.in_s3()) == {"A": "a, raw", "B": "b"}
    assert food_files.mappings_in_s3() == {"A": "a, raw", "B": "b"}
    assert foods_of(read(food_files.db_path)) == {"A": MATCH, "B": MATCH}


def test_push_gives_up_after_four_tries(food_files):
    food_files.change_locally({"A": APPROVED})
    food_files.client.on_put = lambda key: food_files.change_s3({f"Food {food_files.writes}": MATCH})

    with pytest.raises(StillChangingError) as e:
        food_files.push()

    assert CHANGED_IN_S3 in str(e.value)
    assert [p["key"] for p in food_files.client.puts] == ["food_db.json"] * 4
    assert foods_of(read(food_files.db_path))["A"] == APPROVED

    food_files.client.on_put = None
    assert food_files.push() == ["database"]
    foods = foods_of(food_files.in_s3())
    assert foods["A"] == APPROVED
    assert len(foods) == 5


def test_push_refuses_two_edits_of_the_same_food(food_files):
    food_files.change_locally({"A": {**MATCH, "deferred_fdc_id": 11}})
    food_files.change_s3({"A": APPROVED})
    local, in_s3 = food_files.local(), dict(food_files.client.objects)

    with pytest.raises(S3Error) as e:
        food_files.push()

    assert e.value.kind == "conflict"
    assert str(e.value) == (
        "food_db.json changed in S3 since it was downloaded, and the same foods were edited on another "
        'device or by the daily routine: "A". Nothing more was uploaded.'
    )
    assert food_files.local() == local
    assert food_files.client.objects == in_s3


def assert_refused(food_files, key="food_db.json"):
    """A push is refused with the message for a conflict that can't be merged, and changes nothing."""
    local, in_s3 = food_files.local(), dict(food_files.client.objects)
    with pytest.raises(S3Error) as e:
        food_files.push()
    assert e.value.kind == "conflict"
    assert str(e.value) == (
        f"{key} changed in S3 since it was downloaded (the cloud, another device or the daily routine "
        "wrote it). Nothing more was uploaded."
    )
    assert food_files.local() == local
    assert food_files.client.objects == in_s3


def test_push_refuses_without_a_copy(food_files):
    food_files.change_locally({"A": APPROVED})
    food_files.change_s3({"B": MATCH}, {"B": "b"})
    os.remove(food_files.copy_path)

    assert_refused(food_files)


def test_a_copy_from_another_pull_is_not_used(food_files):
    food_files.change_locally({"A": APPROVED})
    food_files.change_s3({"B": MATCH}, {"B": "b"})
    with open(food_files.copy_path, "wb") as f:
        f.write(food_db({"B": MATCH}, {"B": "b"}))

    assert_refused(food_files)


def test_push_refuses_when_s3_has_no_database(food_files):
    generate_food_mappings([], {"A": "a, raw"}, food_files.mappings_path)
    food_files.change_s3(texts={"B": "b"})
    del food_files.client.objects["food_db.json"]

    assert_refused(food_files, key="food_mappings.yaml")


def test_mappings_that_were_never_pulled_are_not_replaced(food_files):
    """Without a sync state nothing in S3 is overwritten, not by a second push either."""
    os.remove(food_files.state_file)
    del food_files.client.objects["food_db.json"], food_files.client.objects["custom_foods.yaml"]
    food_files.client.objects["food_mappings.yaml"] = (food_files.mappings({"B": "b"}), '"other"')

    with pytest.raises(S3Error) as e:
        food_files.push()  # uploads the database, which S3 didn't have

    assert e.value.kind == "conflict"
    assert food_files.mappings_in_s3() == {"B": "b"}
    assert_refused(food_files, key="food_mappings.yaml")


def stop_after_write(monkeypatch, number):
    """Stop the process, as Ctrl-C would, right after this many local files were written."""
    write, written = sync._write_atomic, []

    def stopping(path, body):
        write(path, body)
        written.append(path)
        if len(written) == number:
            raise KeyboardInterrupt

    monkeypatch.setattr(sync, "_write_atomic", stopping)


@pytest.mark.parametrize("number", [1, 2, 3, 4])
def test_what_an_interrupted_pull_wrote_is_no_local_change(food_files, number):
    """It isn't the user's edit, so it must not win over a newer version in S3."""
    food_files.change_s3(texts={"A": "a, wrong"})
    with pytest.MonkeyPatch.context() as patch, pytest.raises(KeyboardInterrupt):
        stop_after_write(patch, number)
        pull(food_files.client, food_files.files, food_files.state_file)
    food_files.change_s3({"A": {**MATCH, "usda_name": "Better"}}, {"A": "a"})

    assert_refused(food_files)


@pytest.mark.parametrize("number", [1, 2, 3, 4])
def test_an_interrupted_merge_never_beats_a_newer_match(food_files, number):
    food_files.change_locally({"A": APPROVED})
    food_files.change_s3({"B": MATCH}, {"B": "b"})
    with pytest.MonkeyPatch.context() as patch, pytest.raises(KeyboardInterrupt):
        stop_after_write(patch, number)
        food_files.push()
    newer = {**MATCH, "usda_name": "Better"}
    food_files.change_s3({"B": newer})

    try:
        food_files.push()
    except S3Error as e:
        assert e.kind == "conflict"

    assert foods_of(food_files.in_s3())["B"] == newer
    assert foods_of(read(food_files.db_path))["A"] == APPROVED


def test_a_push_interrupted_after_the_state_was_saved_goes_on(food_files):
    food_files.change_locally({"A": APPROVED}, {"A": "a, raw"})
    with pytest.MonkeyPatch.context() as patch, pytest.raises(KeyboardInterrupt):
        stop_after_write(patch, 1)
        food_files.push()

    assert food_files.push() == ["mappings"]
    assert food_files.mappings_in_s3() == {"A": "a, raw"}


def test_never_pulled_mappings_are_kept_when_the_database_conflicts(food_files):
    os.remove(food_files.state_file)
    del food_files.client.objects["food_db.json"], food_files.client.objects["custom_foods.yaml"]
    food_files.client.objects["food_mappings.yaml"] = (food_files.mappings({"C": "c"}), '"other"')
    with pytest.raises(S3Error):
        food_files.push()  # uploads the database, is refused for the mappings
    food_files.client.objects["food_db.json"] = (
        food_db({"A": MATCH, "B": MATCH}, {"A": "a", "B": "b"}), '"newer"'
    )
    food_files.change_locally({"A": APPROVED})

    assert_refused(food_files)


def test_changed_recipes_are_never_merged(food_files):
    food_files.change_locally({"A": APPROVED})
    with open(food_files.recipes_path, "wb") as f:
        f.write(b"my recipes")
    food_files.change_s3({"B": MATCH}, {"B": "b"})
    food_files.client.objects["custom_foods.yaml"] = (b"their recipes", '"e9"')

    with pytest.raises(S3Error) as e:
        food_files.push()

    assert e.value.kind == "conflict"
    assert str(e.value).startswith("custom_foods.yaml changed in S3 since it was downloaded")
    assert food_files.in_s3("custom_foods.yaml") == b"their recipes"
    assert read(food_files.recipes_path) == b"my recipes"
    assert foods_of(food_files.in_s3()) == {"A": APPROVED, "B": MATCH}


def test_a_push_that_broke_off_is_completed_by_the_next(food_files):
    food_files.change_locally(texts={"A": "a, raw"})
    food_files.change_s3({"B": MATCH}, {"B": "b"})

    def break_off(key):
        if key == "food_mappings.yaml":
            raise S3Error("network", "S3 not reachable")

    food_files.client.on_put = break_off
    with pytest.raises(S3Error) as e:
        food_files.push()
    assert e.value.kind == "network"

    food_files.client.on_put = None
    assert food_files.push() == ["mappings"]
    assert food_files.mappings_in_s3() == {"A": "a, raw", "B": "b"}


def test_a_failed_read_after_a_conflict_changes_nothing(food_files):
    food_files.change_locally(texts={"A": "a, raw"})
    food_files.change_s3({"B": MATCH}, {"B": "b"})
    food_files.client.fail_get_on = "food_db.json"
    local = food_files.local()

    with pytest.raises(S3Error) as e:
        food_files.push()

    assert e.value.kind == "network"
    assert food_files.local() == local


def test_odd_food_names_survive(food_files):
    food_files.change_locally(texts={'Öl "extra": 5%': "oil, olive"})
    food_files.change_s3(texts={"100": "muesli", "it's": "skip"})

    food_files.push()

    expected = {"A": "a", 'Öl "extra": 5%': "oil, olive", "100": "muesli", "it's": "skip"}
    assert texts_of(food_files.in_s3()) == expected
    assert food_files.mappings_in_s3() == expected


# --- exports ---

EXPORT_KEY = re.compile(r"exports/\d{4}-\d{2}-\d{2}_\d{4}-\d{2}-\d{2}_[0-9a-f]{8}\.xlsx")


def make_export(tmp_path, name="export.xlsx", dates=("2026-10-04", "2026-10-02", "2026-10-06")):
    rows = [food_row("Banana", date=d) for d in dates]
    return write_food_log(tmp_path / name, rows)


def test_same_file_is_uploaded_once_whatever_it_is_called(tmp_path):
    path = make_export(tmp_path)
    copy = tmp_path / "other name.xlsx"
    shutil.copy(path, copy)
    client = FakeS3Client()

    key, _ = upload_export(client, path)

    assert key.startswith("exports/2026-10-02_2026-10-06_")
    assert upload_export(client, str(copy)) == (key, False)


def test_export_without_dates_is_not_uploaded(tmp_path):
    path = write_food_log(tmp_path / "empty.xlsx", [])
    client = FakeS3Client()

    assert upload_export(client, path) is None
    assert client.calls == []


def test_strength_only_export_is_uploaded(tmp_path):
    key, uploaded = upload_export(FakeS3Client(), write_strength_export(tmp_path / "strength.xlsx"))

    assert uploaded is True
    assert key.startswith("exports/2026-10-04_2026-10-04_")


def test_export_with_an_unusable_cell_is_not_uploaded_and_named(tmp_path):
    path = write_workbook(tmp_path / "odd.xlsx", {
        "Workout Log": sheet(WORKOUT_LOG_HEADERS, {"Date": "2026-01-05", "Reps": "many"}),
    })
    client = FakeS3Client()

    with pytest.raises(MacroFactorError) as exc:
        upload_export(client, path)

    assert str(exc.value) == f'{path}: Workout Log, row 2: "Reps" is not a number'
    assert client.calls == []


def test_upload_export_uses_if_none_match(tmp_path):
    path = make_export(tmp_path)
    client = FakeS3Client()

    key, uploaded = upload_export(client, path)

    assert uploaded is True
    assert client.puts[0]["key"] == key
    assert client.puts[0]["if_none_match"] is True
    assert client.puts[0]["body"] == read(path)


def test_upload_existing_export_is_success(tmp_path):
    path = make_export(tmp_path)
    client = FakeS3Client()
    upload_export(client, path)

    key, uploaded = upload_export(client, path)

    assert EXPORT_KEY.fullmatch(key)
    assert uploaded is False
    assert len(client.objects) == 1


def test_upload_export_other_errors_propagate(tmp_path):
    class Failing(FakeS3Client):
        def put(self, key, body, **kwargs):
            raise S3Error("network", "S3 not reachable")

    with pytest.raises(S3Error):
        upload_export(Failing(), make_export(tmp_path))


def test_pull_exports_fetches_only_missing(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "2026-09-01_2026-09-30_aaaaaaaa.xlsx").write_bytes(b"have")
    client = FakeS3Client(
        {
            "exports/2026-09-01_2026-09-30_aaaaaaaa.xlsx": (b"have", '"a"'),
            "exports/2026-10-01_2026-10-20_bbbbbbbb.xlsx": (b"new", '"b"'),
            "food_db.json": (b"db", '"c"'),
        }
    )

    pulled = pull_exports(client, str(data))

    assert pulled == ["2026-10-01_2026-10-20_bbbbbbbb.xlsx"]
    assert [c for c in client.calls if c[0] == "get"] == [
        ("get", "exports/2026-10-01_2026-10-20_bbbbbbbb.xlsx")
    ]
    assert read(data / "2026-10-01_2026-10-20_bbbbbbbb.xlsx") == b"new"
    assert read(data / "2026-09-01_2026-09-30_aaaaaaaa.xlsx") == b"have"


def test_pull_exports_creates_data_folder(tmp_path):
    data = tmp_path / "fresh" / "data"
    client = FakeS3Client({"exports/2026-10-01_2026-10-20_bbbbbbbb.xlsx": (b"new", '"b"')})

    assert pull_exports(client, str(data)) == ["2026-10-01_2026-10-20_bbbbbbbb.xlsx"]
    assert os.path.isdir(data)


def test_pulled_export_name_drops_prefix(tmp_path):
    path = make_export(tmp_path)
    client = FakeS3Client()
    key, _ = upload_export(client, path)
    data = tmp_path / "data"

    pull_exports(client, str(data))

    assert os.listdir(data) == [key.removeprefix("exports/")]
    assert read(data / key.removeprefix("exports/")) == read(path)


def test_pull_exports_with_nothing_in_s3_does_nothing(tmp_path):
    assert pull_exports(FakeS3Client(), str(tmp_path / "data")) == []
