import json

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template
from omni_pilot_infra.data_stack import BUCKET_NAME, OmniPilotDataStack
from omni_pilot_infra.ingest_stack import OmniPilotIngestStack

from omni_pilot_cloud import FUNCTION_NAME, TRIGGER_PREFIXES

ENV = Environment(account="123456789012", region="eu-central-1")
BUCKET_ARN = {"Fn::Join": ["", ["arn:", {"Ref": "AWS::Partition"}, f":s3:::{BUCKET_NAME}"]]}


def _objects(name: str) -> dict:
    return {"Fn::Join": ["", ["arn:", {"Ref": "AWS::Partition"}, f":s3:::{BUCKET_NAME}/{name}"]]}


def _as_list(value):
    return value if isinstance(value, list) else [value]


@pytest.fixture(scope="module")
def stacks(tmp_path_factory):
    code = tmp_path_factory.mktemp("code")
    (code / "module.py").write_text("")
    app = App()
    data = OmniPilotDataStack(app, "OmniPilotData", env=ENV)
    ingest = OmniPilotIngestStack(
        app, "OmniPilotIngest", bucket_name=BUCKET_NAME, code_path=str(code), alert_email="test@example.com", env=ENV
    )
    return data, ingest


@pytest.fixture(scope="module")
def template(stacks):
    return Template.from_stack(stacks[1])


def _resources(template, kind: str) -> dict[str, dict]:
    return {name: item["Properties"] for name, item in template.find_resources(kind).items()}


def _only(template, kind: str) -> tuple[str, dict]:
    [found] = _resources(template, kind).items()
    return found


def test_function(template):
    functions = _resources(template, "AWS::Lambda::Function")
    [helper] = [name for name in functions if name.startswith("BucketNotificationsHandler")]
    [function] = [item for name, item in functions.items() if name != helper]
    expected = {
        "FunctionName": FUNCTION_NAME, "Runtime": "python3.14", "Architectures": ["arm64"],
        "Handler": "omni_pilot_cloud.handler.handler", "Timeout": 900, "MemorySize": 512,
        "ReservedConcurrentExecutions": 1, "Environment": {"Variables": {"BUCKET": BUCKET_NAME}},
    }
    assert {key: function[key] for key in expected} == expected


def test_logs_are_kept_for_30_days(template):
    name, group = _only(template, "AWS::Logs::LogGroup")
    assert group["RetentionInDays"] == 30
    [function] = [
        item for item in _resources(template, "AWS::Lambda::Function").values()
        if item.get("FunctionName") == FUNCTION_NAME
    ]
    assert function["LoggingConfig"] == {"LogGroup": {"Ref": name}}


def test_new_files_start_the_function(template):
    _, notifications = _only(template, "Custom::S3BucketNotifications")
    assert notifications["BucketName"] == BUCKET_NAME
    assert notifications["Managed"] is False  # other notifications of the bucket stay
    triggers = notifications["NotificationConfiguration"]["LambdaFunctionConfigurations"]
    assert [trigger["Events"] for trigger in triggers] == [["s3:ObjectCreated:*"]] * len(TRIGGER_PREFIXES)
    rules = [trigger["Filter"]["Key"]["FilterRules"] for trigger in triggers]
    assert rules == [[{"Name": "prefix", "Value": prefix}] for prefix in TRIGGER_PREFIXES]


def test_role_reads_and_writes_only_what_it_needs(template):
    statements = [
        policy["PolicyDocument"]["Statement"] for policy in _resources(template, "AWS::IAM::Policy").values()
        if "s3:PutObject" in str(policy)
    ]
    [allowed] = statements
    assert all(statement["Effect"] == "Allow" for statement in allowed)
    assert {
        action: _as_list(statement["Resource"]) for statement in allowed for action in _as_list(statement["Action"])
    } == {
        "s3:ListBucket": [BUCKET_ARN],
        **dict.fromkeys(["s3:GetObject", "s3:GetObjectVersion"], [_objects(name) for name in (
            "workouts/*", "manual/*", "macrofactor/*", "archive/*", "exports/*", "index/*", "exercise_aliases.yaml",
        )]),
        "s3:PutObject": [_objects(name) for name in ("archive/*", "exports/*", "index/*")],
    }


def test_nothing_may_delete(template):
    actions = [
        action
        for policy in _resources(template, "AWS::IAM::Policy").values()
        for statement in policy["PolicyDocument"]["Statement"]
        for action in _as_list(statement["Action"])
    ]
    assert actions
    assert not [action for action in actions if "Delete" in action or action in ("*", "s3:*")]


def test_budget(template):
    _, budget = _only(template, "AWS::Budgets::Budget")
    data = budget["Budget"]
    assert (data["BudgetType"], data["TimeUnit"]) == ("COST", "MONTHLY")
    assert data["BudgetLimit"] == {"Amount": 5, "Unit": "USD"}
    assert not {"CostFilters", "FilterExpression"} & set(data)  # the whole account
    found = []
    for item in budget["NotificationsWithSubscribers"]:
        assert item["Subscribers"] == [{"SubscriptionType": "EMAIL", "Address": "test@example.com"}]
        rule = item["Notification"]
        assert (rule["ThresholdType"], rule["ComparisonOperator"]) == ("ABSOLUTE_VALUE", "GREATER_THAN")
        found.append((rule["NotificationType"], rule["Threshold"]))
    assert found == [("ACTUAL", 3), ("ACTUAL", 5), ("FORECASTED", 5)]


def test_outputs(template):
    assert set(template.find_outputs("*")) == {"FunctionName", "LogGroupName"}


def test_no_stack_needs_the_other(stacks):
    for stack in stacks:
        assert stack.dependencies == []
        assert "Fn::ImportValue" not in json.dumps(Template.from_stack(stack).to_json())
