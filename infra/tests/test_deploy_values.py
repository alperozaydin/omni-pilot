from pathlib import Path

import pytest
from omni_pilot_infra.deploy_values import DeployValueError, DeployValues, load_deploy_values

EXAMPLE = Path(__file__).parents[1] / "deploy.env.example"


def _file(tmp_path, text: str) -> Path:
    path = tmp_path / "deploy.env"
    path.write_text(text)
    return path


@pytest.mark.parametrize("text", [
    "OMNI_PILOT_ALERT_EMAIL=test@example.com",
    "# a comment\n\nOTHER=1\n OMNI_PILOT_ALERT_EMAIL = test@example.com \n",
    'OMNI_PILOT_ALERT_EMAIL="test@example.com"\n',
    "OMNI_PILOT_ALERT_EMAIL='test@example.com'\r\n",
])
def test_reads_the_values(tmp_path, text):
    assert load_deploy_values(_file(tmp_path, text)) == DeployValues(alert_email="test@example.com")


@pytest.mark.parametrize("text", [
    None,
    "",
    "OTHER=1\n",
    "# OMNI_PILOT_ALERT_EMAIL=test@example.com\n",
    "OMNI_PILOT_ALERT_EMAIL=\n",
    'OMNI_PILOT_ALERT_EMAIL=" "\n',
    "OMNI_PILOT_ALERT_EMAIL=YOUR_EMAIL_ADDRESS\n",
])
def test_names_a_value_that_is_not_set(tmp_path, text):
    path = tmp_path / "missing.env" if text is None else _file(tmp_path, text)
    with pytest.raises(DeployValueError, match=r"OMNI_PILOT_ALERT_EMAIL.*infra/deploy\.env"):
        load_deploy_values(path)


def test_the_example_must_be_filled_in():
    assert "OMNI_PILOT_ALERT_EMAIL=" in EXAMPLE.read_text()
    with pytest.raises(DeployValueError):
        load_deploy_values(EXAMPLE)
