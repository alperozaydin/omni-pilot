"""The private values of a deploy, from the gitignored infra/deploy.env. This repo is public."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

_PART = r"[a-z0-9]([a-z0-9-]*[a-z0-9])?"
_HOSTNAME = re.compile(rf"{_PART}(\.{_PART}){{2,}}")
_ZONE_ID = re.compile(r"Z[A-Z0-9]+")


class DeployValueError(Exception):
    """A private value is missing or can't be right. The text says which one and where it belongs, never the value."""


@dataclass(frozen=True)
class DeployValues:
    alert_email: str
    mcp_hostname: str  # in lower case
    hosted_zone_id: str

    @property
    def parent_domain(self) -> str:
        """The hostname without its first part, which is the domain of the hosted zone."""
        return self.mcp_hostname.partition(".")[2]


def load_deploy_values(path: Path) -> DeployValues:
    """Read the file's NAME=value lines. Raises DeployValueError for one that is missing or can't be right."""
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
        name, equals, value = line.partition("=")
        if equals and not name.lstrip().startswith("#"):
            values[name.strip()] = value.strip().strip("\"'").strip()
    return DeployValues(
        alert_email=_filled_in(values, "OMNI_PILOT_ALERT_EMAIL"),
        mcp_hostname=_hostname(_filled_in(values, "OMNI_PILOT_MCP_HOSTNAME")),
        hosted_zone_id=_zone_id(_filled_in(values, "OMNI_PILOT_HOSTED_ZONE_ID")),
    )


def _hostname(value: str) -> str:
    """Lower case, at least three parts of letters, digits and `-`, none empty or starting or ending with `-`."""
    name = value.lower()
    if not _HOSTNAME.fullmatch(name):
        raise DeployValueError(
            "OMNI_PILOT_MCP_HOSTNAME in infra/deploy.env has to be a hostname such as mcp.example.com: at least "
            "three parts of letters, digits and -, without https:// or a path."
        )
    return name


def _zone_id(value: str) -> str:
    if not _ZONE_ID.fullmatch(value):
        raise DeployValueError(
            "OMNI_PILOT_HOSTED_ZONE_ID in infra/deploy.env has to be the ID of the hosted zone, "
            "such as Z0123456789EXAMPLE (a Z, then capital letters and digits), not a path."
        )
    return value


def _filled_in(values: dict[str, str], name: str) -> str:
    value = values.get(name, "")
    if not value or value.startswith("YOUR_"):
        raise DeployValueError(f"{name} is not set in infra/deploy.env. infra/deploy.env.example shows how.")
    return value
