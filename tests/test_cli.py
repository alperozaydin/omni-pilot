"""tests/test_cli.py"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from omni_pilot.cli import main
from omni_pilot.config import load_food_mappings
from omni_pilot.translator import stored_mappings
from tests.helpers import (
    FOOD_LOG_HEADERS,
    WORKOUT_LOG_HEADERS,
    FakeS3Client,
    food_db,
    food_row,
    foods_of,
    sheet,
    texts_of,
    write_food_log,
    write_workbook,
)

CAPRESE_RECIPE = "caprese:\n  foods: [Salat Caprese]\n  ingredients:\n    - {fdc_id: 170457, amount: 1}\n"


@pytest.fixture(autouse=True)
def _custom_foods_in_tmp(monkeypatch, tmp_path):
    """Point the default custom_foods path into tmp_path; it's absent unless a test writes it."""
    monkeypatch.setattr("omni_pilot.cli.DEFAULT_CUSTOM_FOODS", str(tmp_path / "custom_foods.yaml"))


def write_odd_strength_export(path) -> str:
    """Write an export with a good Food Log and text in a number cell of the Workout Log."""
    return write_workbook(path, {
        "Food Log": [FOOD_LOG_HEADERS, food_row("Apple")],
        "Workout Log": sheet(WORKOUT_LOG_HEADERS, {"Date": "2026-01-05", "Reps": "many"}),
    })


class TestCLIHelp:
    def test_help_exits_cleanly(self, mocker):
        mocker.patch("sys.argv", ["omni_pilot", "--help"])
        with pytest.raises(SystemExit) as exc_info:
            main()
        assert exc_info.value.code == 0

    def test_analyze_is_no_command_of_the_app(self, mocker):
        mocker.patch("sys.argv", ["omni_pilot", "analyze", "x.xlsx"])
        with pytest.raises(SystemExit) as exc_info:
            main()
        assert exc_info.value.code == 2


class TestCLIPullPush:
    @pytest.fixture(autouse=True)
    def _isolated(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)  # pull --exports writes to ./data
        self.db = tmp_path / "db" / "food_db.json"
        self.mappings = tmp_path / "food_mappings.yaml"
        self.recipes = tmp_path / "recipes.yaml"

    def settings(self, tmp_path, s3=None):
        path = tmp_path / "settings.yaml"
        body = {
            "database_path": str(self.db),
            "mappings_path": str(self.mappings),
            "custom_foods_path": str(self.recipes),
        }
        if s3 is not None:
            body["s3"] = s3
        path.write_text(yaml.dump(body))
        return str(path)

    FULL_S3 = {"bucket": "omni-pilot-data", "region": "eu-central-1", "access_key_id": "AKIA", "secret_access_key": "x"}

    def run(self, mocker, *argv):
        mocker.patch("sys.argv", ["omni_pilot", *argv])
        main()

    def test_pull_not_configured_exits_1(self, mocker, tmp_path, capsys):
        with pytest.raises(SystemExit) as exc:
            self.run(mocker, "pull", "--settings", self.settings(tmp_path))
        assert exc.value.code == 1
        assert "S3 is not configured" in capsys.readouterr().out

    def test_pull_incomplete_settings_exits_1(self, mocker, tmp_path, capsys):
        s3 = {"bucket": "omni-pilot-data"}
        with pytest.raises(SystemExit) as exc:
            self.run(mocker, "pull", "--settings", self.settings(tmp_path, s3))
        assert exc.value.code == 1
        assert "region" in capsys.readouterr().out

    def test_pull_prints_labels_and_exits_0(self, mocker, tmp_path, capsys):
        from tests.helpers import FakeS3Client

        fake = FakeS3Client({
            "food_db.json": (b"{}", '"1"'),
            "food_mappings.yaml": (b"mappings: {}\n", '"2"'),
            "custom_foods.yaml": (b"{}\n", '"3"'),
        }, bucket="omni-pilot-data")
        mocker.patch("omni_pilot.cli.S3Client", return_value=fake)
        self.run(mocker, "pull", "--settings", self.settings(tmp_path, self.FULL_S3))
        assert "S3: pulled from omni-pilot-data (database, mappings, recipes)" in capsys.readouterr().out
        assert self.db.read_bytes() == b"{}"

    def test_pull_exports_flag_fetches_exports(self, mocker, tmp_path, capsys):
        from tests.helpers import FakeS3Client

        fake = FakeS3Client({"food_db.json": (b"{}", '"0"'), "exports/a.xlsx": (b"xlsx", '"1"')})
        mocker.patch("omni_pilot.cli.S3Client", return_value=fake)
        self.run(mocker, "pull", "--exports", "--settings", self.settings(tmp_path, self.FULL_S3))
        assert (tmp_path / "data" / "a.xlsx").read_bytes() == b"xlsx"
        assert "a.xlsx" in capsys.readouterr().out

    def test_pull_without_exports_flag_lists_nothing(self, mocker, tmp_path):
        from tests.helpers import FakeS3Client

        fake = FakeS3Client({"food_db.json": (b"{}", '"0"'), "exports/a.xlsx": (b"xlsx", '"1"')})
        mocker.patch("omni_pilot.cli.S3Client", return_value=fake)
        self.run(mocker, "pull", "--settings", self.settings(tmp_path, self.FULL_S3))
        assert not (tmp_path / "data").exists()
        assert ("list", "exports/") not in fake.calls

    def test_pull_s3_error_prints_message_exits_1(self, mocker, tmp_path, capsys):
        from tests.helpers import FakeS3Client

        fake = FakeS3Client()
        fake.fail_get_on = "food_db.json"
        mocker.patch("omni_pilot.cli.S3Client", return_value=fake)
        with pytest.raises(SystemExit) as exc:
            self.run(mocker, "pull", "--settings", self.settings(tmp_path, self.FULL_S3))
        assert exc.value.code == 1
        assert "S3 not reachable" in capsys.readouterr().out

    def export(self, tmp_path, name="e.xlsx"):
        from tests.helpers import food_row, write_food_log

        return write_food_log(tmp_path / name, [food_row("Apple")])

    def test_push_uploads_exports_before_data_files(self, mocker, tmp_path, capsys):
        from tests.helpers import FakeS3Client

        self.db.parent.mkdir()
        self.db.write_text("{}")
        fake = FakeS3Client()
        mocker.patch("omni_pilot.cli.S3Client", return_value=fake)
        path = self.export(tmp_path)
        self.run(mocker, "push", "--export", path, "--settings", self.settings(tmp_path, self.FULL_S3))
        keys = [k for op, k in fake.calls if op == "put"]
        assert keys[0].startswith("exports/")
        assert keys[1] == "food_db.json"
        out = capsys.readouterr().out
        assert "uploaded" in out and "database" in out

    @pytest.mark.parametrize("repeat_flag", [False, True], ids=["one-flag", "flag-per-file"])
    def test_push_accepts_several_exports(self, mocker, tmp_path, repeat_flag):
        from tests.helpers import FakeS3Client, food_row, write_food_log

        fake = FakeS3Client()
        mocker.patch("omni_pilot.cli.S3Client", return_value=fake)
        first = write_food_log(tmp_path / "a.xlsx", [food_row("Apple", date="2026-10-01")])
        second = write_food_log(tmp_path / "b.xlsx", [food_row("Pear", date="2026-10-02")])
        flags = ["--export", first, "--export", second] if repeat_flag else ["--export", first, second]
        self.run(mocker, "push", *flags, "--settings", self.settings(tmp_path, self.FULL_S3))
        exports = [k for op, k in fake.calls if op == "put" and k.startswith("exports/")]
        assert [k[len("exports/"):][:10] for k in exports] == ["2026-10-01", "2026-10-02"]

    def test_push_reports_export_already_in_s3(self, mocker, tmp_path, capsys):
        from tests.helpers import FakeS3Client

        fake = FakeS3Client()
        mocker.patch("omni_pilot.cli.S3Client", return_value=fake)
        path = self.export(tmp_path)
        argv = ["push", "--export", path, "--settings", self.settings(tmp_path, self.FULL_S3)]
        self.run(mocker, *argv)
        capsys.readouterr()
        self.run(mocker, *argv)
        assert "already in S3" in capsys.readouterr().out

    def test_push_skips_an_export_without_dates_and_uploads_the_others(self, mocker, tmp_path, capsys):
        from tests.helpers import FakeS3Client

        fake = FakeS3Client()
        mocker.patch("omni_pilot.cli.S3Client", return_value=fake)
        empty = write_food_log(tmp_path / "empty.xlsx", [])
        self.run(mocker, "push", "--export", empty, self.export(tmp_path),
                 "--settings", self.settings(tmp_path, self.FULL_S3))
        assert f"{empty}: no dates, not uploaded" in capsys.readouterr().out
        assert len([p for p in fake.puts if p["key"].startswith("exports/")]) == 1

    def test_push_unreadable_cell_exits_1_and_pushes_nothing(self, mocker, tmp_path, capsys):
        from tests.helpers import FakeS3Client

        self.db.parent.mkdir()
        self.db.write_text("{}")
        fake = FakeS3Client()
        mocker.patch("omni_pilot.cli.S3Client", return_value=fake)
        with pytest.raises(SystemExit) as exc:
            self.run(mocker, "push", "--export", write_odd_strength_export(tmp_path / "odd.xlsx"),
                     "--settings", self.settings(tmp_path, self.FULL_S3))
        assert exc.value.code == 1
        assert '"Reps" is not a number' in capsys.readouterr().out
        assert fake.puts == []

    def test_push_export_failure_pushes_no_data_file(self, mocker, tmp_path, capsys):
        from omni_pilot.s3 import S3Error
        from tests.helpers import FakeS3Client

        self.db.parent.mkdir()
        self.db.write_text("{}")
        fake = FakeS3Client()
        orig_put = fake.put

        def failing_put(key, body, **kw):
            if key.startswith("exports/"):
                raise S3Error("network", "S3 not reachable")
            return orig_put(key, body, **kw)

        fake.put = failing_put
        mocker.patch("omni_pilot.cli.S3Client", return_value=fake)
        with pytest.raises(SystemExit) as exc:
            self.run(mocker, "push", "--export", self.export(tmp_path),
                     "--settings", self.settings(tmp_path, self.FULL_S3))
        assert exc.value.code == 1
        assert "food_db.json" not in [k for _, k in fake.calls]

    def test_push_conflict_exits_1_with_message(self, mocker, tmp_path, capsys):
        from tests.helpers import FakeS3Client

        self.db.parent.mkdir()
        self.db.write_text("{}")
        fake = FakeS3Client({"food_db.json": (b"other", '"x"')})  # no state: if_none_match conflicts
        mocker.patch("omni_pilot.cli.S3Client", return_value=fake)
        with pytest.raises(SystemExit) as exc:
            self.run(mocker, "push", "--settings", self.settings(tmp_path, self.FULL_S3))
        assert exc.value.code == 1
        out = capsys.readouterr().out
        assert (
            "food_db.json changed in S3 since it was downloaded (the cloud, another device or the "
            "daily routine wrote it). Nothing more was uploaded. Run `make pull` (it replaces your local changes), "
            "redo them, then push again." in out
        )

    def pulled_with_a_local_approval(self, mocker, tmp_path):
        """S3 and the local files have food A; only the local match is approved."""
        fake = FakeS3Client({"food_db.json": (food_db({"A": {"usda_fdc_id": 11}}, {"A": "a"}), '"db-1"')})
        mocker.patch("omni_pilot.cli.S3Client", return_value=fake)
        self.run(mocker, "pull", "--settings", self.settings(tmp_path, self.FULL_S3))
        self.db.write_bytes(food_db({"A": {"usda_fdc_id": 11, "reviewed_fdc_id": 11}}, {"A": "a"}))
        return fake

    def test_push_names_the_foods_edited_twice(self, mocker, tmp_path, capsys):
        fake = self.pulled_with_a_local_approval(mocker, tmp_path)
        fake.objects["food_db.json"] = (food_db({"A": {"usda_fdc_id": 11, "deferred_fdc_id": 11}}, {"A": "a"}), '"x"')

        with pytest.raises(SystemExit) as exc:
            self.run(mocker, "push", "--settings", self.settings(tmp_path, self.FULL_S3))

        assert exc.value.code == 1
        out = capsys.readouterr().out
        assert "changed in S3 since it was downloaded" in out
        assert '"A"' in out
        assert "Run `make pull` (it replaces your local changes), redo them, then push again." in out

    def test_push_that_gave_up_says_to_push_again(self, mocker, tmp_path, capsys):
        fake = self.pulled_with_a_local_approval(mocker, tmp_path)

        def another_device_adds_a_food(key):
            foods = foods_of(fake.objects["food_db.json"][0])
            foods[f"Food {len(foods)}"] = {"usda_fdc_id": 12}
            fake.objects["food_db.json"] = (food_db(foods, {"A": "a"}), f'"other-{len(foods)}"')

        fake.on_put = another_device_adds_a_food

        with pytest.raises(SystemExit) as exc:
            self.run(mocker, "push", "--settings", self.settings(tmp_path, self.FULL_S3))

        assert exc.value.code == 1
        out = capsys.readouterr().out
        assert "changed in S3 since it was downloaded" in out
        assert "Your local changes are kept. Run `make push` again." in out
        assert "make pull" not in out


DB_WITH_OAT_MILK = json.dumps(
    {"_default": {}, "translations": {"1": {"german": "Haferflocken", "english": "oat milk"}}}
)
REPO_ROOT = Path(__file__).resolve().parents[1]


class TestCLIUpdateMapping:
    """update-mapping sets a food's lookup text in the database and the YAML, through S3 when configured."""

    LOOKED_UP = "The cloud looks it up now, which can take a few minutes. `make pull` then brings the new match."
    LEFT_OUT = "The cloud leaves it out now, which can take a few minutes."
    ONLY_LOCAL = "Only the local files have changed."

    FULL_S3 = TestCLIPullPush.FULL_S3

    @pytest.fixture(autouse=True)
    def _isolated(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)  # exports are read from and pulled to ./data
        self.db = tmp_path / "db" / "food_db.json"
        self.mappings = tmp_path / "food_mappings.yaml"
        self.recipes = tmp_path / "recipes.yaml"

    settings = TestCLIPullPush.settings

    def write_db(self, content: str = DB_WITH_OAT_MILK) -> None:
        self.db.parent.mkdir(exist_ok=True)
        self.db.write_text(content)

    def run(self, mocker, tmp_path, food, query, s3=None) -> int:
        argv = ["omni_pilot", "update-mapping", food, query, "--settings", self.settings(tmp_path, s3)]
        mocker.patch("sys.argv", argv)
        try:
            main()
        except SystemExit as e:
            return e.code
        return 0

    def fake(self, mocker, db: str = DB_WITH_OAT_MILK):
        from tests.helpers import FakeS3Client

        fake = FakeS3Client({
            "food_db.json": (db.encode(), '"db-1"'),
            "food_mappings.yaml": (b"mappings:\n  Haferflocken: oat milk\n", '"map-1"'),
        }, bucket="omni-pilot-data")
        mocker.patch("omni_pilot.cli.S3Client", return_value=fake)
        return fake

    def test_changes_the_lookup_text_on_local_files(self, mocker, tmp_path, capsys):
        self.write_db()

        code = self.run(mocker, tmp_path, "Haferflocken", "cereals, oats, dry")

        out = capsys.readouterr().out
        assert code == 0
        assert '"Haferflocken": "oat milk" → "cereals, oats, dry"' in out
        assert "S3: not configured — local files only" in out
        assert out.splitlines()[-1] == self.ONLY_LOCAL
        assert stored_mappings(str(self.db), str(self.mappings)) == {"Haferflocken": "cereals, oats, dry"}
        assert load_food_mappings(str(self.mappings)) == {"Haferflocken": "cereals, oats, dry"}

    def test_sets_the_first_lookup_text_of_a_food_only_in_an_export(self, mocker, tmp_path, capsys):
        (tmp_path / "data").mkdir()
        write_food_log(tmp_path / "data" / "export.xlsx", [food_row("Haferflocken")])

        code = self.run(mocker, tmp_path, "Haferflocken", "cereals, oats, dry")

        assert code == 0
        assert '"Haferflocken": "cereals, oats, dry" (set)' in capsys.readouterr().out
        assert stored_mappings(str(self.db), str(self.mappings)) == {"Haferflocken": "cereals, oats, dry"}

    def test_an_export_with_a_renamed_column_exits_1(self, mocker, tmp_path, capsys):
        headers = ["Energy (kcal)" if h == "Calories (kcal)" else h for h in FOOD_LOG_HEADERS]
        (tmp_path / "data").mkdir()
        write_food_log(tmp_path / "data" / "export.xlsx", [food_row("Haferflocken")], headers=headers)

        code = self.run(mocker, tmp_path, "Haferflocken", "cereals, oats, dry")

        assert code == 1
        captured = capsys.readouterr()
        assert 'has no column "Calories (kcal)"' in captured.err
        assert 'Unknown food "Haferflocken"' in captured.out
        assert not self.mappings.exists()

    def test_skips_an_export_with_a_renamed_column(self, mocker, tmp_path, capsys):
        headers = ["Energy (kcal)" if h == "Calories (kcal)" else h for h in FOOD_LOG_HEADERS]
        (tmp_path / "data").mkdir()
        write_food_log(tmp_path / "data" / "a.xlsx", [food_row("Milch")], headers=headers)
        write_food_log(tmp_path / "data" / "b.xlsx", [food_row("Haferflocken")])

        code = self.run(mocker, tmp_path, "Haferflocken", "cereals, oats, dry")

        assert code == 0
        assert "Skipped" in capsys.readouterr().err
        assert stored_mappings(str(self.db), str(self.mappings)) == {"Haferflocken": "cereals, oats, dry"}

    def test_does_not_read_exports_when_the_database_knows_the_food(self, mocker, tmp_path):
        self.write_db()
        spy = mocker.patch("omni_pilot.cli.food_names_in_exports", return_value=set())

        assert self.run(mocker, tmp_path, "Haferflocken", "cereals, oats, dry") == 0
        spy.assert_not_called()

    def test_unknown_or_wrongly_cased_name_suggests_and_writes_nothing(self, mocker, tmp_path, capsys):
        self.write_db()
        before = self.db.read_bytes()

        code = self.run(mocker, tmp_path, "haferflocken", "cereals, oats, dry")

        out = capsys.readouterr().out
        assert code == 1
        assert 'Unknown food "haferflocken"' in out
        assert 'Did you mean: "Haferflocken"' in out
        assert self.db.read_bytes() == before
        assert not self.mappings.exists()

    def test_short_name_in_wrong_case_is_suggested(self, mocker, tmp_path, capsys):
        self.write_db(json.dumps({"_default": {}, "translations": {"1": {"german": "Brot", "english": "bread"}}}))

        code = self.run(mocker, tmp_path, "BROT", "bread, whole-wheat")

        assert code == 1
        assert 'Did you mean: "Brot"' in capsys.readouterr().out

    @pytest.mark.parametrize("food, query", [("  ", "x"), ("Haferflocken", "   ")])
    def test_empty_food_or_query_exits_1(self, mocker, tmp_path, capsys, food, query):
        self.write_db()

        assert self.run(mocker, tmp_path, food, query) == 1
        assert "must not be empty" in capsys.readouterr().out

    def test_same_value_writes_and_pushes_nothing(self, mocker, tmp_path, capsys):
        skipped = json.dumps({"_default": {}, "translations": {"1": {"german": "Haferflocken", "english": "skip"}}})
        fake = self.fake(mocker, skipped)

        code = self.run(mocker, tmp_path, "Haferflocken", " Skip ", s3=self.FULL_S3)

        assert code == 0
        assert '"Haferflocken" is already "skip"' in capsys.readouterr().out
        assert fake.puts == []

    def test_food_in_a_recipe_is_written_with_a_note(self, mocker, tmp_path, capsys):
        self.recipes.write_text(CAPRESE_RECIPE)

        code = self.run(mocker, tmp_path, "Salat Caprese", "skip")

        out = capsys.readouterr().out
        assert code == 0
        assert 'custom recipe "caprese", which takes precedence' in out
        assert not any(sentence in out for sentence in (self.LOOKED_UP, self.LEFT_OUT, self.ONLY_LOCAL))
        assert stored_mappings(str(self.db), str(self.mappings))["Salat Caprese"] == "skip"

    def test_with_s3_a_food_in_a_recipe(self, mocker, tmp_path, capsys):
        fake = self.fake(mocker)
        fake.objects["custom_foods.yaml"] = (CAPRESE_RECIPE.encode(), '"rec-1"')

        code = self.run(mocker, tmp_path, "Salat Caprese", "caprese salad", s3=self.FULL_S3)

        out = capsys.readouterr().out
        assert code == 0
        assert 'custom recipe "caprese", which takes precedence' in out
        assert not any(sentence in out for sentence in (self.LOOKED_UP, self.LEFT_OUT, self.ONLY_LOCAL))
        assert b"caprese salad" in fake.objects["food_db.json"][0]

    def test_invalid_recipes_file_only_skips_the_recipe_check(self, mocker, tmp_path, capsys):
        self.write_db()
        self.recipes.write_text("caprese: [")

        code = self.run(mocker, tmp_path, "Haferflocken", "cereals, oats, dry")

        assert code == 0
        out = capsys.readouterr().out
        assert "so it was not checked for a recipe" in out
        assert out.splitlines()[-1] == self.ONLY_LOCAL

    @pytest.mark.parametrize("query", ["cereals, oats, dry", "skip"])
    def test_with_s3_an_invalid_recipes_file_stops_the_cloud(self, mocker, tmp_path, capsys, query):
        """The cloud looks up nothing and updates no figure while a food file is broken."""
        fake = self.fake(mocker)
        fake.objects["custom_foods.yaml"] = (b"caprese: [", '"rec-1"')

        code = self.run(mocker, tmp_path, "Haferflocken", query, s3=self.FULL_S3)

        assert code == 0
        assert query.encode() in fake.objects["food_db.json"][0]
        assert capsys.readouterr().out.splitlines()[-1] == (
            "This has no effect in the cloud until custom_foods.yaml is corrected."
        )

    def test_with_s3_pulls_first_and_pushes_the_change(self, mocker, tmp_path, capsys):
        fake = self.fake(mocker)

        code = self.run(mocker, tmp_path, "Haferflocken", "cereals, oats, dry", s3=self.FULL_S3)

        assert code == 0
        first_put = next(i for i, call in enumerate(fake.calls) if call[0] == "put")
        assert ("get", "food_db.json") in fake.calls[:first_put]
        assert ("list", "exports/") in fake.calls[:first_put]
        assert {p["key"] for p in fake.puts} >= {"food_db.json", "food_mappings.yaml"}
        assert b"cereals, oats, dry" in fake.objects["food_db.json"][0]
        out = capsys.readouterr().out
        assert "uploaded" in out
        assert out.splitlines()[-1] == self.LOOKED_UP

    def test_with_s3_a_skipped_food(self, mocker, tmp_path, capsys):
        self.fake(mocker)

        code = self.run(mocker, tmp_path, "Haferflocken", "Skip", s3=self.FULL_S3)

        assert code == 0
        assert capsys.readouterr().out.splitlines()[-1] == self.LEFT_OUT

    def test_failed_pull_exits_1_and_writes_nothing(self, mocker, tmp_path, capsys):
        fake = self.fake(mocker)
        fake.fail_get_on = "food_db.json"

        code = self.run(mocker, tmp_path, "Haferflocken", "cereals, oats, dry", s3=self.FULL_S3)

        assert code == 1
        assert "S3 not reachable" in capsys.readouterr().out
        assert not self.db.exists()
        assert fake.puts == []

    def test_update_mapping_goes_through_when_another_food_changed(self, mocker, tmp_path):
        fake = self.fake(mocker)

        def the_cloud_adds_a_food(key):
            fake.on_put = None
            fake.objects["food_db.json"] = (
                food_db({"Milch": {"usda_fdc_id": 11}}, {"Haferflocken": "oat milk", "Milch": "milk"}), '"db-2"'
            )

        fake.on_put = the_cloud_adds_a_food

        code = self.run(mocker, tmp_path, "Haferflocken", "cereals, oats, dry", s3=self.FULL_S3)

        assert code == 0
        in_s3 = fake.objects["food_db.json"][0]
        assert texts_of(in_s3) == {"Haferflocken": "cereals, oats, dry", "Milch": "milk"}
        assert foods_of(in_s3) == {"Milch": {"usda_fdc_id": 11}}
        assert load_food_mappings(str(self.mappings)) == texts_of(in_s3)

    def test_push_conflict_keeps_the_local_change_and_hints_pull(self, mocker, tmp_path, capsys):
        fake = self.fake(mocker)

        def another_device_sets_the_same_food(key):
            fake.objects["food_db.json"] = (food_db(texts={"Haferflocken": "oats, raw"}), '"db-2"')

        fake.on_put = another_device_sets_the_same_food

        code = self.run(mocker, tmp_path, "Haferflocken", "cereals, oats, dry", s3=self.FULL_S3)

        out = capsys.readouterr().out
        assert code == 1
        assert "make pull" in out.splitlines()[-1]
        assert not any(sentence in out for sentence in (self.LOOKED_UP, self.LEFT_OUT, self.ONLY_LOCAL))
        assert stored_mappings(str(self.db), str(self.mappings))["Haferflocken"] == "cereals, oats, dry"

    def test_incomplete_s3_settings_exits_1(self, mocker, tmp_path, capsys):
        code = self.run(mocker, tmp_path, "Haferflocken", "x", s3={"bucket": "omni-pilot-data"})

        assert code == 1
        assert "region" in capsys.readouterr().out


@pytest.mark.skipif(shutil.which("make") is None, reason="make not installed")
@pytest.mark.parametrize("args", [["QUERY=x"], ["FOOD=x"]])
def test_make_update_mapping_needs_food_and_query(args):
    done = subprocess.run(["make", "-n", "update-mapping", *args], cwd=REPO_ROOT, capture_output=True, text=True)

    assert done.returncode != 0
    assert "Usage: make update-mapping" in done.stderr


@pytest.mark.skipif(shutil.which("make") is None, reason="make not installed")
def test_make_update_mapping_hands_food_and_query_to_the_shell_unexpanded():
    """Quotes and $ in a name would be mangled if make pasted the values into the command line."""
    done = subprocess.run(
        ["make", "-n", "update-mapping", 'FOOD=Müsli "Bio": Nuss', "QUERY=a $HOME b"],
        cwd=REPO_ROOT, capture_output=True, text=True,
    )

    assert done.returncode == 0
    assert """update-mapping 'Müsli "Bio": Nuss' 'a $HOME b'""" in done.stdout


@pytest.mark.skipif(shutil.which("make") is None, reason="make not installed")
def test_make_analyze_with_a_file_starts_nothing():
    done = subprocess.run(["make", "analyze", "FILE=data/x.xlsx"], cwd=REPO_ROOT, capture_output=True, text=True)
    assert done.returncode != 0
    assert "FILE is no longer used: make analyze covers everything in S3." in done.stderr
    assert "PYTHONPATH=src uv run python -m omni_pilot.cli push --export <file>" in done.stderr
    assert "omni_pilot_cloud" not in done.stdout


@pytest.mark.skipif(shutil.which("make") is None, reason="make not installed")
@pytest.mark.parametrize(("dates", "options"), [
    ([], ""),
    (["START=2026-01-01", "END=2026-01-05"], " --start='2026-01-01' --end='2026-01-05'"),
    (["END=2026-01-05"], " --end='2026-01-05'"),
    (["START="], ""),
])
def test_make_analyze_hands_over_the_dates(dates, options):
    # Inside `make test`, GNU make 4 (Linux) otherwise prints the folder around the command
    done = subprocess.run(["make", "--no-print-directory", "-n", "analyze", *dates], cwd=REPO_ROOT,
                          capture_output=True, text=True)
    assert done.returncode == 0
    assert " ".join(done.stdout.split()).endswith(f"python -m omni_pilot_cloud.commands analyze{options}")
