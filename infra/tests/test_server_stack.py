import json
import re
from collections import Counter
from pathlib import Path

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template
from omni_pilot_infra.data_stack import BUCKET_NAME, OmniPilotDataStack
from omni_pilot_infra.ingest_stack import OmniPilotIngestStack
from omni_pilot_infra.server_stack import OmniPilotServerStack
from template_helpers import objects, only, resources

from omni_pilot_cloud import MICRONUTRIENTS_SETTING, REGION, SERVER_FUNCTION_NAME

ENV = Environment(account="123456789012", region=REGION)
HOSTNAME = "mcp.example.com"
ISSUER = "https://tenant.eu.auth0.com/"
SUBJECT = "auth0|test-owner"


def _server_stack(app: App, code: Path, *, micronutrients_switched_on: bool) -> OmniPilotServerStack:
    return OmniPilotServerStack(
        app, "OmniPilotServer", bucket_name=BUCKET_NAME, code_path=str(code), hostname=HOSTNAME,
        parent_domain="example.com", hosted_zone_id="Z0123456789EXAMPLE",
        oauth_issuer=ISSUER, oauth_subject=SUBJECT,
        micronutrients_switched_on=micronutrients_switched_on, env=ENV,
    )


@pytest.fixture(scope="module")
def stacks(tmp_path_factory):
    code = tmp_path_factory.mktemp("code")
    (code / "module.py").write_text("")
    app = App()
    data = OmniPilotDataStack(app, "OmniPilotData", env=ENV)
    ingest = OmniPilotIngestStack(
        app, "OmniPilotIngest", bucket_name=BUCKET_NAME, code_path=str(code), alert_email="test@example.com",
        check_switched_on=False, micronutrients_switched_on=False, gemini_model="test-model", env=ENV,
    )
    return data, ingest, _server_stack(app, code, micronutrients_switched_on=False)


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
        "Environment": {"Variables": {
            "BUCKET": BUCKET_NAME,
            "MCP_HOSTNAME": HOSTNAME,
            "MICRONUTRIENTS": "off",
            "OAUTH_ISSUER": ISSUER,
            "OAUTH_SUBJECT": SUBJECT,
        }},
    }
    assert {key: function[key] for key in expected} == expected


def test_the_switch_changes_only_its_variable(template, tmp_path):
    (tmp_path / "module.py").write_text("")
    on = Template.from_stack(_server_stack(App(), tmp_path, micronutrients_switched_on=True)).to_json()
    name, _ = _function(template)
    variables = on["Resources"][name]["Properties"]["Environment"]["Variables"]
    assert variables[MICRONUTRIENTS_SETTING] == "on"
    variables[MICRONUTRIENTS_SETTING] = "off"
    assert on == template.to_json()


def test_the_switch_is_on():
    app = (Path(__file__).parents[1] / "app.py").read_text()
    assert re.findall(r"^MICRONUTRIENTS_SWITCHED_ON = .*$", app, re.MULTILINE) == ["MICRONUTRIENTS_SWITCHED_ON = True"]
    assert "micronutrients_switched_on=MICRONUTRIENTS_SWITCHED_ON," in app


def test_role(template):
    # No s3:GetObjectVersion and no s3:ListBucket. Without the list permission S3 answers 403, not 404, for a missing
    # file: index_copy.read_object treats a 403 as "missing".
    role, properties = only(template, "AWS::IAM::Role")  # the function's only role, with nothing but its log
    assert properties["ManagedPolicyArns"] == [{"Fn::Join": ["", [
        "arn:", {"Ref": "AWS::Partition"}, ":iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
    ]]}]
    assert "Policies" not in properties
    [policy] = resources(template, "AWS::IAM::Policy").values()
    assert policy["Roles"] == [{"Ref": role}]
    assert policy["PolicyDocument"]["Statement"] == [
        {"Action": "s3:GetObject", "Effect": "Allow", "Resource": [objects("index/*"), objects("archive/workouts/*")]},
    ]


def test_only_these_resources_exist(template):
    """Nothing else, such as a function URL, a second role or a record, can come in unseen."""
    kinds = Counter(item["Type"] for item in template.to_json()["Resources"].values())
    assert kinds == {
        "AWS::ApiGatewayV2::Api": 1, "AWS::ApiGatewayV2::ApiMapping": 1, "AWS::ApiGatewayV2::DomainName": 1,
        "AWS::ApiGatewayV2::Integration": 1, "AWS::ApiGatewayV2::Route": 5, "AWS::ApiGatewayV2::Stage": 1,
        "AWS::CertificateManager::Certificate": 1, "AWS::IAM::Policy": 1, "AWS::IAM::Role": 1,
        "AWS::Lambda::Function": 1, "AWS::Lambda::Permission": 5, "AWS::Logs::LogGroup": 2,
        "AWS::Route53::RecordSet": 1,
    }


def test_only_the_api_may_call_the_function(template):
    function, _ = _function(template)
    api, _ = only(template, "AWS::ApiGatewayV2::Api")
    permissions = list(resources(template, "AWS::Lambda::Permission").values())
    expected_suffixes = [
        "/*/*/mcp",
        "/*/*/.well-known/oauth-protected-resource",
        "/*/*/.well-known/oauth-protected-resource",
        "/*/*/.well-known/oauth-protected-resource/mcp",
        "/*/*/.well-known/oauth-protected-resource/mcp",
    ]
    actual_suffixes = []
    for permission in permissions:
        assert set(permission) == {"Action", "FunctionName", "Principal", "SourceArn"}
        assert permission["Action"] == "lambda:InvokeFunction"
        assert permission["FunctionName"] == {"Fn::GetAtt": [function, "Arn"]}
        assert permission["Principal"] == "apigateway.amazonaws.com"
        assert permission["SourceArn"]["Fn::Join"][0] == ""
        assert permission["SourceArn"]["Fn::Join"][1][:-1] == [
            "arn:", {"Ref": "AWS::Partition"}, f":execute-api:{REGION}:123456789012:", {"Ref": api},
        ]
        actual_suffixes.append(permission["SourceArn"]["Fn::Join"][1][-1])
    assert sorted(actual_suffixes) == sorted(expected_suffixes)


def test_api(template):
    template.resource_count_is("AWS::ApiGatewayV2::Api", 1)
    _, api = only(template, "AWS::ApiGatewayV2::Api")
    assert (api["Name"], api["ProtocolType"]) == (SERVER_FUNCTION_NAME, "HTTP")
    assert api["DisableExecuteApiEndpoint"] is True
    assert sorted(route["RouteKey"] for route in resources(template, "AWS::ApiGatewayV2::Route").values()) == [
        "ANY /mcp",
        "GET /.well-known/oauth-protected-resource",
        "GET /.well-known/oauth-protected-resource/mcp",
        "OPTIONS /.well-known/oauth-protected-resource",
        "OPTIONS /.well-known/oauth-protected-resource/mcp",
    ]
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
    _, record = only(template, "AWS::Route53::RecordSet")
    assert record == {
        "Name": f"{HOSTNAME}.", "Type": "A", "HostedZoneId": "Z0123456789EXAMPLE",
        "AliasTarget": {
            "DNSName": {"Fn::GetAtt": [domain, "RegionalDomainName"]},
            "HostedZoneId": {"Fn::GetAtt": [domain, "RegionalHostedZoneId"]},
        },
    }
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
    rendered = json.dumps(outputs)
    for forbidden in ("example.com", "auth0", "test-owner"):
        assert forbidden not in rendered


def test_no_stack_needs_the_other(stacks):
    for stack in stacks:
        assert stack.dependencies == []
        assert "Fn::ImportValue" not in json.dumps(Template.from_stack(stack).to_json())
