"""The private values of a deploy, from the gitignored infra/deploy.env. This repo is public."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


class DeployValueError(Exception):
    """A private value is missing. The text says which one and where it belongs."""


@dataclass(frozen=True)
class DeployValues:
    alert_email: str


def load_deploy_values(path: Path) -> DeployValues:
    """Read the file's NAME=value lines. Raises DeployValueError for a value that isn't filled in."""
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
        name, equals, value = line.partition("=")
        if equals and not name.lstrip().startswith("#"):
            values[name.strip()] = value.strip().strip("\"'").strip()
    return DeployValues(alert_email=_filled_in(values, "OMNI_PILOT_ALERT_EMAIL"))


def _filled_in(values: dict[str, str], name: str) -> str:
    value = values.get(name, "")
    if not value or value.startswith("YOUR_"):
        raise DeployValueError(f"{name} is not set in infra/deploy.env. infra/deploy.env.example shows how.")
    return value
