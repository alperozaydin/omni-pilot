from __future__ import annotations

import os

import pytest
import yaml

from omni_pilot.config import (
    S3_ENV_VARS,
    S3ConfigError,
    load_food_mappings,
    load_s3_config,
    load_settings,
)


def _write_yaml(path: str, data: dict) -> None:
    with open(path, "w") as f:
        yaml.dump(data, f)


class TestLoadSettings:
    def test_loads_valid_settings(self, tmp_path):
        settings_file = tmp_path / "settings.yaml"
        _write_yaml(str(settings_file), {
            "usda_api_key": "test-key",
            "s3": {"bucket": "test-bucket"},
        })
        result = load_settings(str(settings_file))
        assert result["usda_api_key"] == "test-key"
        assert result["s3"]["bucket"] == "test-bucket"

    def test_raises_on_missing_file(self):
        with pytest.raises(FileNotFoundError):
            load_settings("/nonexistent/settings.yaml")


class TestLoadFoodMappings:
    def test_loads_existing_mappings(self, tmp_path):
        mappings_file = tmp_path / "food_mappings.yaml"
        _write_yaml(str(mappings_file), {
            "mappings": {"Haferflocken": "rolled oats", "Quick Add": "skip"},
        })
        result = load_food_mappings(str(mappings_file))
        assert result["Haferflocken"] == "rolled oats"
        assert result["Quick Add"] == "skip"

    def test_returns_empty_dict_when_file_missing(self, tmp_path):
        result = load_food_mappings(str(tmp_path / "nonexistent.yaml"))
        assert result == {}

    def test_mappings_without_any_food_are_empty(self, tmp_path):
        mappings_file = tmp_path / "food_mappings.yaml"
        mappings_file.write_text("mappings:\n")
        assert load_food_mappings(str(mappings_file)) == {}

    def test_a_number_is_no_food_name(self, tmp_path):
        mappings_file = tmp_path / "food_mappings.yaml"
        mappings_file.write_text("mappings:\n  123: beans\n  '456': rice\n  Test Tea: tea\n")
        assert load_food_mappings(str(mappings_file)) == {"456": "rice", "Test Tea": "tea"}


class TestResolvePath:
    def test_settings_yaml_takes_priority_over_default(self, tmp_path):
        from omni_pilot.config import resolve_path
        settings_db = str(tmp_path / "settings_db.json")
        settings = {"database_path": settings_db}
        result = resolve_path("database_path", "db/food_db.json", settings)
        assert result == settings_db

    def test_tilde_expansion_in_settings(self):
        from omni_pilot.config import resolve_path
        settings = {"database_path": "~/my_test_dir/food_db.json"}
        result = resolve_path("database_path", "db/food_db.json", settings)
        expected = os.path.expanduser("~/my_test_dir/food_db.json")
        assert result == expected

    def test_fallback_to_default_when_no_setting(self):
        from omni_pilot.config import resolve_path
        result = resolve_path("database_path", "db/food_db.json", settings={})
        assert result == "db/food_db.json"

    def test_fallback_to_default_when_settings_none(self):
        from omni_pilot.config import resolve_path
        result = resolve_path("database_path", "db/food_db.json", settings=None)
        assert result == "db/food_db.json"


FULL = {"bucket": "omni-pilot-data", "region": "eu-central-1", "access_key_id": "AKIA1", "secret_access_key": "s3cr3t"}
ENV = {"OMNI_PILOT_S3_BUCKET": "omni-pilot-data", "OMNI_PILOT_S3_REGION": "eu-central-1",
       "OMNI_PILOT_S3_ACCESS_KEY_ID": "AKIA2", "OMNI_PILOT_S3_SECRET_ACCESS_KEY": "envsecret"}


class TestLoadS3Config:
    def test_not_configured_without_section_or_env(self):
        assert load_s3_config({"usda_api_key": "k"}, environ={}) is None

    def test_empty_section_without_env_is_not_configured(self):
        assert load_s3_config({"s3": None}, environ={}) is None

    def test_no_settings_at_all_is_not_configured(self):
        assert load_s3_config(None, environ={}) is None

    def test_section_from_settings(self):
        cfg = load_s3_config({"s3": FULL}, environ={})
        assert (cfg.bucket, cfg.region, cfg.access_key_id, cfg.key_source) == (
            "omni-pilot-data", "eu-central-1", "AKIA1", "settings.yaml")

    def test_all_values_from_env_with_empty_section(self):
        cfg = load_s3_config({"s3": None}, environ=ENV)
        assert cfg.access_key_id == "AKIA2" and cfg.key_source == "OMNI_PILOT_S3_ACCESS_KEY_ID"

    def test_each_env_var_wins_over_settings(self):
        for name, var in S3_ENV_VARS.items():
            cfg = load_s3_config({"s3": FULL}, environ={var: "from-env"})
            assert getattr(cfg, name) == "from-env"

    def test_empty_env_var_counts_as_unset(self):
        cfg = load_s3_config({"s3": FULL}, environ={"OMNI_PILOT_S3_BUCKET": ""})
        assert cfg.bucket == "omni-pilot-data"

    def test_missing_value_stops_and_names_both_places(self):
        partial = {k: v for k, v in FULL.items() if k != "region"}
        with pytest.raises(S3ConfigError) as e:
            load_s3_config({"s3": partial}, environ={})
        assert "s3.region" in str(e.value) and "OMNI_PILOT_S3_REGION" in str(e.value)

    def test_one_env_var_alone_is_incomplete_not_unconfigured(self):
        with pytest.raises(S3ConfigError):
            load_s3_config({}, environ={"OMNI_PILOT_S3_BUCKET": "omni-pilot-data"})

    def test_placeholder_counts_as_missing(self):
        with pytest.raises(S3ConfigError):
            load_s3_config({"s3": {**FULL, "access_key_id": "YOUR_ACCESS_KEY_ID"}}, environ={})

    def test_no_secret_in_error_or_repr(self):
        with pytest.raises(S3ConfigError) as e:
            load_s3_config({"s3": {**FULL, "region": ""}}, environ={})
        assert "s3cr3t" not in str(e.value)
        assert "s3cr3t" not in repr(load_s3_config({"s3": FULL}, environ={}))

    def test_example_settings_are_not_configured(self):
        with open("config/settings.example.yaml") as f:
            assert load_s3_config(yaml.safe_load(f), environ={}) is None
