import json

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template
from omni_pilot_infra.data_stack import BUCKET_NAME, OmniPilotDataStack
from omni_pilot_infra.ingest_stack import OmniPilotIngestStack
from omni_pilot_infra.server_stack import OmniPilotServerStack
from template_helpers import as_list, objects, only, resources

from omni_pilot_cloud import REGION, SERVER_FUNCTION_NAME, TOKEN_PATH

ENV = Environment(account="123456789012", region=REGION)
HOSTNAME = "mcp.example.com"


@pytest.fixture(scope="module")
def stacks(tmp_path_factory):
    code = tmp_path_factory.mktemp("code")
    (code / "module.py").write_text("")
    app = App()
    data = OmniPilotDataStack(app, "OmniPilotData", env=ENV)
    ingest = OmniPilotIngestStack(
        app, "OmniPilotIngest", bucket_name=BUCKET_NAME, code_path=str(code), alert_email="test@example.com", env=ENV
    )
    server = OmniPilotServerStack(
        app, "OmniPilotServer", bucket_name=BUCKET_NAME, code_path=str(code), hostname=HOSTNAME,
        parent_domain="example.com", hosted_zone_id="Z0123456789EXAMPLE", env=ENV,
    )
    return data, ingest, server


@pytest.fixture(scope="module")
def template(stacks):
    return Template.from_stack(stacks[2])


def _function(template) -> tuple[str, dict]:
    [found] = [(name, item) for name, item in resources(template, "AWS::Lambda::Function").items()
               if item.get("FunctionName") == SERVER_FUNCTION_NAME]
    return found


def _groups(template) -> dict[str, dict]:
    return {item["LogGroupName"]: item for item in resources(template, "AWS::Logs::LogGroup").values()}


def test_function(template):
    _, function = _function(template)
    expected = {
        "FunctionName": SERVER_FUNCTION_NAME, "Runtime": "python3.14", "Architectures": ["arm64"],
        "Handler": "omni_pilot_cloud.server.handler.handler", "MemorySize": 512, "Timeout": 30,
        "ReservedConcurrentExecutions": 10,
        "Environment": {"Variables": {"BUCKET": BUCKET_NAME, "MCP_HOSTNAME": HOSTNAME}},
    }
    assert {key: function[key] for key in expected} == expected


def test_role(template):
    # No s3:GetObjectVersion and no s3:ListBucket. Without the list permission S3 answers 403, not 404, for a missing
    # file: index_copy.read_object treats a 403 as "missing".
    [policy] = resources(template, "AWS::IAM::Policy").values()
    statements = policy["PolicyDocument"]["Statement"]
    assert all(statement["Effect"] == "Allow" for statement in statements)
    assert {
        action: as_list(statement["Resource"]) for statement in statements for action in as_list(statement["Action"])
    } == {
        "s3:GetObject": [objects("index/*"), objects("archive/workouts/*")],
        "ssm:GetParametersByPath": [{"Fn::Join": ["", [
            "arn:", {"Ref": "AWS::Partition"}, f":ssm:{REGION}:123456789012:parameter{TOKEN_PATH}",
        ]]}],
    }


def test_api(template):
    template.resource_count_is("AWS::ApiGatewayV2::Api", 1)
    _, api = only(template, "AWS::ApiGatewayV2::Api")
    assert api["ProtocolType"] == "HTTP"
    assert api["DisableExecuteApiEndpoint"] is True
    assert [route["RouteKey"] for route in resources(template, "AWS::ApiGatewayV2::Route").values()] == ["ANY /mcp"]
    _, stage = only(template, "AWS::ApiGatewayV2::Stage")
    assert stage["StageName"] == "$default"
    assert stage["DefaultRouteSettings"] == {"ThrottlingRateLimit": 2, "ThrottlingBurstLimit": 20}


def test_access_log(template):
    _, stage = only(template, "AWS::ApiGatewayV2::Stage")
    log_format = stage["AccessLogSettings"]["Format"]
    assert "$context.requestId" in log_format  # API Gateway refuses the stage without it
    assert set(json.loads(log_format)) == {"request_id", "time", "method", "status", "latency_ms"}
    for forbidden in ("ip", "path", "user", "error", "agent"):
        assert forbidden not in log_format.lower()
    [group] = [name for name, item in resources(template, "AWS::Logs::LogGroup").items()
               if item["LogGroupName"] == f"/aws/apigateway/{SERVER_FUNCTION_NAME}"]
    assert stage["AccessLogSettings"]["DestinationArn"] == {"Fn::GetAtt": [group, "Arn"]}


def test_domain(template):
    _, certificate = only(template, "AWS::CertificateManager::Certificate")
    assert certificate["DomainName"] == "*.example.com"
    assert certificate["ValidationMethod"] == "DNS"
    assert [option["HostedZoneId"] for option in certificate["DomainValidationOptions"]] == ["Z0123456789EXAMPLE"]
    domain, properties = only(template, "AWS::ApiGatewayV2::DomainName")
    assert properties["DomainName"] == HOSTNAME
    _, mapping = only(template, "AWS::ApiGatewayV2::ApiMapping")
    assert mapping["DomainName"] == {"Ref": domain}
    records = [item for item in resources(template, "AWS::Route53::RecordSet").values() if item["Type"] == "A"]
    assert [(item["Name"], item["HostedZoneId"]) for item in records] == [(f"{HOSTNAME}.", "Z0123456789EXAMPLE")]
    template.resource_count_is("AWS::Route53::HostedZone", 0)  # the zone is referenced, not made or looked up


def test_logs_are_kept_30_days(template):
    groups = _groups(template)
    assert set(groups) == {f"/aws/lambda/{SERVER_FUNCTION_NAME}", f"/aws/apigateway/{SERVER_FUNCTION_NAME}"}
    assert {item["RetentionInDays"] for item in groups.values()} == {30}
    _, function = _function(template)
    [function_group] = [key for key, item in resources(template, "AWS::Logs::LogGroup").items()
                        if item["LogGroupName"] == f"/aws/lambda/{SERVER_FUNCTION_NAME}"]
    assert function["LoggingConfig"] == {"LogGroup": {"Ref": function_group}}


def test_outputs_have_no_hostname(template):
    outputs = template.find_outputs("*")
    assert set(outputs) == {"FunctionName", "LogGroupName", "AccessLogGroupName"}
    assert "example.com" not in json.dumps(outputs)


def test_nothing_may_write_or_delete(template):
    actions = [
        action for policy in resources(template, "AWS::IAM::Policy").values()
        for statement in policy["PolicyDocument"]["Statement"] for action in as_list(statement["Action"])
    ]
    assert not [action for action in actions if "Put" in action or "Delete" in action or "*" in action]


def test_no_stack_needs_the_other(stacks):
    for stack in stacks:
        assert stack.dependencies == []
        assert "Fn::ImportValue" not in json.dumps(Template.from_stack(stack).to_json())
