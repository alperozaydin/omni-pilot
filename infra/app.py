import os
import sys
from pathlib import Path

INFRA = Path(__file__).resolve().parent
sys.path.insert(0, str(INFRA.parent / "src"))  # for the names shared with the function (omni_pilot_cloud)

from aws_cdk import App, Environment  # noqa: E402
from omni_pilot_infra.data_stack import BUCKET_NAME, OmniPilotDataStack  # noqa: E402
from omni_pilot_infra.deploy_values import DeployValueError, load_deploy_values  # noqa: E402
from omni_pilot_infra.ingest_stack import OmniPilotIngestStack  # noqa: E402
from omni_pilot_infra.server_stack import OmniPilotServerStack  # noqa: E402

from omni_pilot_cloud import REGION  # noqa: E402

# The daily Ingest Check and the emails of its alarm. After turning it on, deploy and run `make ingest-check` right
# away, or the alarm goes off before the first morning.
CHECK_SWITCHED_ON = True

# The tool get_micronutrients of the MCP server, and in the ingest function the lookups of new foods and the command
# behind `make analyze`.
MICRONUTRIENTS_SWITCHED_ON = True
# Translates new foods in the ingest function.
GEMINI_MODEL = "gemini-3.1-flash-lite"

try:
    values = load_deploy_values(INFRA / "deploy.env")
except DeployValueError as error:
    sys.exit(str(error))

app = App()
env = Environment(account=os.environ.get("CDK_DEFAULT_ACCOUNT"), region=REGION)
OmniPilotDataStack(app, "OmniPilotData", env=env)
OmniPilotIngestStack(
    app,
    "OmniPilotIngest",
    bucket_name=BUCKET_NAME,
    code_path=str(INFRA / "build" / "ingest"),
    alert_email=values.alert_email,
    check_switched_on=CHECK_SWITCHED_ON,
    micronutrients_switched_on=MICRONUTRIENTS_SWITCHED_ON,
    gemini_model=GEMINI_MODEL,
    env=env,
)
OmniPilotServerStack(
    app,
    "OmniPilotServer",
    bucket_name=BUCKET_NAME,
    code_path=str(INFRA / "build" / "server"),
    hostname=values.mcp_hostname,
    parent_domain=values.parent_domain,
    hosted_zone_id=values.hosted_zone_id,
    oauth_issuer=values.oauth_issuer,
    oauth_subject=values.oauth_subject,
    micronutrients_switched_on=MICRONUTRIENTS_SWITCHED_ON,
    env=env,
)
app.synth()
