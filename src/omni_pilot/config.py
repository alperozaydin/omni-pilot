"""Configuration loading and validation."""
from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field

import yaml

from omni_pilot.analysis_inputs import UL_APPLIES_TO as UL_APPLIES_TO
from omni_pilot.analysis_inputs import get_nutrient_target as get_nutrient_target


def load_settings(path: str) -> dict:
    """Load settings.yaml and return as dict.

    Raises FileNotFoundError if file does not exist.
    """
    if not os.path.exists(path):
        raise FileNotFoundError(f"Settings file not found: {path}")
    with open(path) as f:
        return yaml.safe_load(f)


class ReferenceRangesError(Exception):
    """reference_ranges.yaml is invalid."""


def load_reference_ranges(path: str) -> dict:
    """Load reference_ranges.yaml and return as dict.

    Raises FileNotFoundError if file does not exist, ReferenceRangesError if a
    nutrient is not a mapping or its ul_applies_to is not one of UL_APPLIES_TO.
    """
    if not os.path.exists(path):
        raise FileNotFoundError(f"Reference ranges file not found: {path}")
    with open(path) as f:
        data = yaml.safe_load(f)
    for key, nutrient in ((data or {}).get("nutrients") or {}).items():
        if not isinstance(nutrient, dict):
            raise ReferenceRangesError(f"{key}: entry must be a mapping, not {nutrient!r}")
        applies_to = nutrient.get("ul_applies_to")
        if applies_to is not None and not isinstance(applies_to, str):
            raise ReferenceRangesError(f"{key}: ul_applies_to must be a string (supplements or retinol)")
        if applies_to is not None and applies_to not in UL_APPLIES_TO:
            raise ReferenceRangesError(
                f"{key}: unknown ul_applies_to '{applies_to}' (use supplements or retinol)"
            )
    return data


def load_food_mappings(path: str) -> dict[str, str]:
    """Load food_mappings.yaml and return the mappings dict.

    Returns empty dict if file does not exist (mappings not yet generated) or
    lists no food. A name that YAML reads as a number is left out, because the
    database takes only text as a food's name.
    """
    if not os.path.exists(path):
        return {}
    with open(path) as f:
        data = yaml.safe_load(f)
    if data is None or "mappings" not in data or data["mappings"] is None:
        return {}
    return {food: text for food, text in data["mappings"].items() if isinstance(food, str)}


def load_supplements(path: str) -> dict:
    """Load supplements.yaml and return the mapping dict.

    Returns empty dict if file does not exist.
    """
    if not os.path.exists(path):
        return {}
    with open(path) as f:
        data = yaml.safe_load(f)
    return data if data is not None else {}


def resolve_path(
    setting_key: str,
    default_path: str,
    settings: dict | None = None,
) -> str:
    """Resolve file path from settings dict with ~ and env expansion, falling back to default_path."""
    raw_path = settings.get(setting_key, default_path) if settings else default_path
    resolved = os.path.expanduser(os.path.expandvars(str(raw_path)))
    parent = os.path.dirname(resolved)
    if parent:
        os.makedirs(parent, exist_ok=True)
    return resolved


S3_ENV_VARS: dict[str, str] = {
    "bucket": "OMNI_PILOT_S3_BUCKET",
    "region": "OMNI_PILOT_S3_REGION",
    "access_key_id": "OMNI_PILOT_S3_ACCESS_KEY_ID",
    "secret_access_key": "OMNI_PILOT_S3_SECRET_ACCESS_KEY",
}


class S3ConfigError(Exception):
    """The S3 connection is partly configured: a value is missing."""


@dataclass(frozen=True)
class S3Config:
    bucket: str
    region: str
    # "settings.yaml" or "OMNI_PILOT_S3_ACCESS_KEY_ID": where the access key id came from.
    access_key_id: str
    secret_access_key: str = field(repr=False)
    key_source: str


def _set_value(value: object) -> str | None:
    """Return the stripped string, or None when the value is not set."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def load_s3_config(
    settings: dict | None,
    environ: Mapping[str, str] = os.environ,
) -> S3Config | None:
    """Read the S3 connection from settings.yaml's `s3` section and OMNI_PILOT_S3_* variables.

    An environment variable wins over settings.yaml; an empty one counts as unset.
    Returns None when none of the four values is set (S3 not configured).
    Raises S3ConfigError when some are set and others are missing.
    """
    section = (settings or {}).get("s3") or {}
    values: dict[str, str | None] = {}
    for name, var in S3_ENV_VARS.items():
        values[name] = _set_value(environ.get(var)) or _set_value(section.get(name))

    if all(v is None for v in values.values()):
        return None

    for name, value in values.items():
        if value is None or value.startswith("YOUR_"):
            raise S3ConfigError(
                f"S3 setting '{name}' is missing: set s3.{name} in settings.yaml "
                f"or {S3_ENV_VARS[name]}"
            )

    key_var = S3_ENV_VARS["access_key_id"]
    key_source = key_var if _set_value(environ.get(key_var)) else "settings.yaml"
    return S3Config(key_source=key_source, **values)
