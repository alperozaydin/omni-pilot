"""The private values of a deploy, from the gitignored infra/deploy.env. This repo is public."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

_PART = r"[a-z0-9]([a-z0-9-]*[a-z0-9])?"
_HOSTNAME = re.compile(rf"{_PART}(\.{_PART}){{2,}}")
_ISSUER_HOST = re.compile(rf"{_PART}(\.{_PART})+")
_ZONE_ID = re.compile(r"Z[A-Z0-9]+")


class DeployValueError(Exception):
    """A private value is missing or can't be right. The text says which one and where it belongs, never the value."""


@dataclass(frozen=True)
class DeployValues:
    alert_email: str
    mcp_hostname: str  # in lower case
    hosted_zone_id: str
    oauth_issuer: str  # https://<lower-case-host>/
    oauth_subject: str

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
        oauth_issuer=_oauth_issuer(_filled_in(values, "OMNI_PILOT_OAUTH_ISSUER")),
        oauth_subject=_oauth_subject(_filled_in(values, "OMNI_PILOT_OAUTH_SUBJECT")),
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


_OAUTH_ISSUER_ERROR = (
    "OMNI_PILOT_OAUTH_ISSUER in infra/deploy.env has to be an https issuer URL such as "
    "https://tenant.eu.auth0.com/, with a domain name and no path, query, fragment, port or credentials."
)


def _oauth_issuer(value: str) -> str:
    if any(ch.isspace() for ch in value):
        raise DeployValueError(_OAUTH_ISSUER_ERROR)
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise DeployValueError(_OAUTH_ISSUER_ERROR) from None
    host = parsed.hostname
    if (
        parsed.scheme != "https"
        or parsed.username is not None
        or parsed.password is not None
        or port is not None
        or parsed.query
        or parsed.fragment
        or "?" in value
        or "#" in value
        or parsed.path not in ("", "/")
        or host is None
        or parsed.netloc.lower() != host
        or not _ISSUER_HOST.fullmatch(host)
    ):
        raise DeployValueError(_OAUTH_ISSUER_ERROR)
    return f"https://{host.lower()}/"


def _oauth_subject(value: str) -> str:
    if any(ch.isspace() for ch in value):
        raise DeployValueError(
            "OMNI_PILOT_OAUTH_SUBJECT in infra/deploy.env has to be a single Auth0 user ID (JWT sub claim) "
            "such as auth0|0123456789abcdef, without whitespace."
        )
    return value


def _filled_in(values: dict[str, str], name: str) -> str:
    value = values.get(name, "")
    if not value or value.startswith("YOUR_"):
        raise DeployValueError(f"{name} is not set in infra/deploy.env. infra/deploy.env.example shows how.")
    return value
