from pathlib import Path

import pytest
from omni_pilot_infra.deploy_values import DeployValueError, DeployValues, load_deploy_values

EXAMPLE = Path(__file__).parents[1] / "deploy.env.example"
ALERT = "OMNI_PILOT_ALERT_EMAIL=test@example.com"
HOST = "OMNI_PILOT_MCP_HOSTNAME=mcp.example.com"
ZONE = "OMNI_PILOT_HOSTED_ZONE_ID=Z0123456789EXAMPLE"
ISSUER = "OMNI_PILOT_OAUTH_ISSUER=https://tenant.eu.auth0.com/"
SUBJECT = "OMNI_PILOT_OAUTH_SUBJECT=auth0|test-owner"
VALUES = DeployValues(
    alert_email="test@example.com",
    mcp_hostname="mcp.example.com",
    hosted_zone_id="Z0123456789EXAMPLE",
    oauth_issuer="https://tenant.eu.auth0.com/",
    oauth_subject="auth0|test-owner",
)


def _file(tmp_path, text: str) -> Path:
    path = tmp_path / "deploy.env"
    path.write_text(text)
    return path


@pytest.mark.parametrize("text", [
    f"{ALERT}\n{HOST}\n{ZONE}\n{ISSUER}\n{SUBJECT}",
    f"# a comment\n\nOTHER=1\n OMNI_PILOT_ALERT_EMAIL = test@example.com \n{HOST}\n{ZONE}\n{ISSUER}\n{SUBJECT}\n",
    f'OMNI_PILOT_ALERT_EMAIL="test@example.com"\n{HOST}\n{ZONE}\n{ISSUER}\n{SUBJECT}\n',
    f"OMNI_PILOT_ALERT_EMAIL='test@example.com'\r\n{HOST}\r\n{ZONE}\r\n{ISSUER}\r\n{SUBJECT}\r\n",
])
def test_reads_the_values(tmp_path, text):
    assert load_deploy_values(_file(tmp_path, text)) == VALUES


def test_the_hostname_is_lower_case_and_the_parent_domain_is_one_level_up(tmp_path):
    text = f"{ALERT}\n{ZONE}\n{ISSUER}\n{SUBJECT}\nOMNI_PILOT_MCP_HOSTNAME=MCP.Example.com\n"
    values = load_deploy_values(_file(tmp_path, text))
    assert values.mcp_hostname == "mcp.example.com"
    assert values.parent_domain == "example.com"


def test_the_oauth_issuer_is_normalized(tmp_path):
    text = f"{ALERT}\n{HOST}\n{ZONE}\n{SUBJECT}\nOMNI_PILOT_OAUTH_ISSUER=https://Tenant.EU.Auth0.com\n"
    values = load_deploy_values(_file(tmp_path, text))
    assert values.oauth_issuer == "https://tenant.eu.auth0.com/"


@pytest.mark.parametrize("name", [
    "OMNI_PILOT_ALERT_EMAIL",
    "OMNI_PILOT_MCP_HOSTNAME",
    "OMNI_PILOT_HOSTED_ZONE_ID",
    "OMNI_PILOT_OAUTH_ISSUER",
    "OMNI_PILOT_OAUTH_SUBJECT",
])
@pytest.mark.parametrize("instead", [
    None, "OTHER=1", "# {name}=x", "{name}=", '{name}=" "', "{name}=YOUR_VALUE",
])
def test_names_a_value_that_is_not_set(tmp_path, name, instead):
    lines = [line for line in (ALERT, HOST, ZONE, ISSUER, SUBJECT) if not line.startswith(name)]
    if instead:
        lines.append(instead.format(name=name))
    with pytest.raises(DeployValueError, match=rf"{name}.*infra/deploy\.env"):
        load_deploy_values(_file(tmp_path, "\n".join(lines) + "\n"))


def test_names_the_first_value_when_there_is_no_file(tmp_path):
    with pytest.raises(DeployValueError, match=r"OMNI_PILOT_ALERT_EMAIL.*infra/deploy\.env"):
        load_deploy_values(tmp_path / "missing.env")


@pytest.mark.parametrize("hostname", [
    "https://mcp.example.net", "example.net", "mcp.example.net/mcp", "mcp..net", "mcp.example.net.", ".mcp.example.net",
    "-mcp.example.net", "mcp-.example.net", "mcp.exa_mple.net", "mcp.example.net:443", "mcp example.net",
])  # not example.com, which the error itself has as its example
def test_refuses_a_hostname_that_cannot_be_right_without_repeating_it(tmp_path, hostname):
    path = _file(tmp_path, f"{ALERT}\n{ZONE}\n{ISSUER}\n{SUBJECT}\nOMNI_PILOT_MCP_HOSTNAME={hostname}\n")
    with pytest.raises(DeployValueError, match=r"OMNI_PILOT_MCP_HOSTNAME.*mcp\.example\.com") as error:
        load_deploy_values(path)
    assert hostname not in str(error.value)


@pytest.mark.parametrize("zone_id", ["/hostedzone/Z123", "z0123456789example", "Z!", "Z123 456", "Z123-456", "ABC123"])
def test_refuses_a_zone_id_that_cannot_be_right_without_repeating_it(tmp_path, zone_id):
    path = _file(tmp_path, f"{ALERT}\n{HOST}\n{ISSUER}\n{SUBJECT}\nOMNI_PILOT_HOSTED_ZONE_ID={zone_id}\n")
    with pytest.raises(DeployValueError, match=r"OMNI_PILOT_HOSTED_ZONE_ID") as error:
        load_deploy_values(path)
    assert zone_id not in str(error.value)


@pytest.mark.parametrize("issuer", [
    "http://tenant.eu.auth0.net/",
    "https://localhost/",
    "https://tenant.eu.auth0.net/?a=1",
    "https://tenant.eu.auth0.net/#frag",
    "https://user@tenant.eu.auth0.net/",
    "https://tenant.eu.auth0.net/extra/path",
    "tenant.eu.auth0.net",
    "https://bad host.net/",
    "https://tenant.eu.auth0.net:8443/",
    "https://tenant.\teu.auth0.net/",
    "https://tenant.eu.auth0.net/?",
    "https://tenant.eu.auth0.net/#",
    "https://tenant.eu.auth0.net:/",
    "https://tenant.eu.auth0.net:abc/",
    "https://[bad/",
])  # not auth0.com, which the error itself has as its example
def test_refuses_an_oauth_issuer_that_cannot_be_right_without_repeating_it(tmp_path, issuer):
    path = _file(tmp_path, f"{ALERT}\n{HOST}\n{ZONE}\n{SUBJECT}\nOMNI_PILOT_OAUTH_ISSUER={issuer}\n")
    with pytest.raises(DeployValueError, match=r"OMNI_PILOT_OAUTH_ISSUER.*https://tenant\.eu\.auth0\.com/") as error:
        load_deploy_values(path)
    assert issuer not in str(error.value)


@pytest.mark.parametrize("subject", ["auth0|has space", "auth0|tab\there"])
def test_refuses_an_oauth_subject_with_whitespace_without_repeating_it(tmp_path, subject):
    path = _file(tmp_path, f"{ALERT}\n{HOST}\n{ZONE}\n{ISSUER}\nOMNI_PILOT_OAUTH_SUBJECT={subject}\n")
    with pytest.raises(DeployValueError, match=r"OMNI_PILOT_OAUTH_SUBJECT") as error:
        load_deploy_values(path)
    assert subject not in str(error.value)


def test_the_example_must_be_filled_in():
    for name in (
        "OMNI_PILOT_ALERT_EMAIL",
        "OMNI_PILOT_MCP_HOSTNAME",
        "OMNI_PILOT_HOSTED_ZONE_ID",
        "OMNI_PILOT_OAUTH_ISSUER",
        "OMNI_PILOT_OAUTH_SUBJECT",
    ):
        assert f"{name}=YOUR_" in EXAMPLE.read_text()
    with pytest.raises(DeployValueError):
        load_deploy_values(EXAMPLE)
