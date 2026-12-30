import json
import re
from pathlib import Path

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template
from omni_pilot_infra.data_stack import BUCKET_NAME, OmniPilotDataStack
from omni_pilot_infra.ingest_stack import OmniPilotIngestStack
from template_helpers import as_list, objects, only, resources

from omni_pilot_cloud import FUNCTION_NAME, GEMINI_KEY_PARAMETER, MICRONUTRIENTS_SETTING, USDA_KEY_PARAMETER

ENV = Environment(account="123456789012", region="eu-central-1")
BUCKET_ARN = {"Fn::Join": ["", ["arn:", {"Ref": "AWS::Partition"}, f":s3:::{BUCKET_NAME}"]]}


@pytest.fixture(scope="module")
def code(tmp_path_factory):
    folder = tmp_path_factory.mktemp("code")
    (folder / "module.py").write_text("")
    return str(folder)


def ingest_stack(app: App, code: str, switched_on: bool, lookups_on: bool = False) -> OmniPilotIngestStack:
    return OmniPilotIngestStack(app, "OmniPilotIngest", bucket_name=BUCKET_NAME, code_path=code,
                                alert_email="test@example.com", check_switched_on=switched_on,
                                micronutrients_switched_on=lookups_on, gemini_model="test-model", env=ENV)


@pytest.fixture(scope="module")
def stacks(code):
    app = App()
    return OmniPilotDataStack(app, "OmniPilotData", env=ENV), ingest_stack(app, code, switched_on=False)


@pytest.fixture(scope="module")
def template(stacks):
    return Template.from_stack(stacks[1])


@pytest.fixture(scope="module")
def by_switch(template, code):
    """The template with the check switched off, as now, and on."""
    return {False: template, True: Template.from_stack(ingest_stack(App(), code, switched_on=True))}


def test_function(template):
    functions = resources(template, "AWS::Lambda::Function")
    [helper] = [name for name in functions if name.startswith("BucketNotificationsHandler")]
    [function] = [item for name, item in functions.items() if name != helper]
    settings = {"BUCKET": BUCKET_NAME, "TOPIC_ARN": {"Ref": only(template, "AWS::SNS::Topic")[0]},
                "MICRONUTRIENTS": "off", "GEMINI_MODEL": "test-model"}
    expected = {
        "FunctionName": FUNCTION_NAME, "Runtime": "python3.14", "Architectures": ["arm64"],
        "Handler": "omni_pilot_cloud.handler.handler", "Timeout": 900, "MemorySize": 512,
        "ReservedConcurrentExecutions": 1, "Environment": {"Variables": settings},
    }
    assert {key: function[key] for key in expected} == expected


def test_the_switch_changes_only_its_variable(template, code):
    on = Template.from_stack(ingest_stack(App(), code, switched_on=False, lookups_on=True)).to_json()
    [name] = [name for name, item in on["Resources"].items()
              if item.get("Properties", {}).get("FunctionName") == FUNCTION_NAME]
    variables = on["Resources"][name]["Properties"]["Environment"]["Variables"]
    assert variables[MICRONUTRIENTS_SETTING] == "on"
    variables[MICRONUTRIENTS_SETTING] = "off"
    assert on == template.to_json()


def test_the_switch_is_on():
    app = (Path(__file__).parents[1] / "app.py").read_text()
    assert re.findall(r"^MICRONUTRIENTS_SWITCHED_ON = .*$", app, re.MULTILINE) == ["MICRONUTRIENTS_SWITCHED_ON = True"]
    assert re.findall(r"^GEMINI_MODEL = .*$", app, re.MULTILINE) == ['GEMINI_MODEL = "gemini-3.1-flash-lite"']
    assert "micronutrients_switched_on=MICRONUTRIENTS_SWITCHED_ON," in app
    assert "gemini_model=GEMINI_MODEL," in app
    assert app.count("micronutrients_switched_on=MICRONUTRIENTS_SWITCHED_ON,") == 2


def test_logs_are_kept_for_30_days(template):
    name, group = only(template, "AWS::Logs::LogGroup")
    assert group["RetentionInDays"] == 30
    [function] = [
        item for item in resources(template, "AWS::Lambda::Function").values()
        if item.get("FunctionName") == FUNCTION_NAME
    ]
    assert function["LoggingConfig"] == {"LogGroup": {"Ref": name}}


def test_new_files_start_the_function(template):
    _, notifications = only(template, "Custom::S3BucketNotifications")
    assert notifications["BucketName"] == BUCKET_NAME
    assert notifications["Managed"] is False  # other notifications of the bucket stay
    triggers = notifications["NotificationConfiguration"]["LambdaFunctionConfigurations"]
    assert [trigger["Events"] for trigger in triggers] == [["s3:ObjectCreated:*"]] * 11
    rules = [trigger["Filter"]["Key"]["FilterRules"] for trigger in triggers]
    assert rules == [[{"Name": "prefix", "Value": prefix}] for prefix in (
        "workouts/", "manual/", "macrofactor/", "deleted/", "archive/workouts/", "exports/", "exercise_aliases.yaml",
        "supplements.yaml", "reference_ranges.yaml", "food_mappings.yaml", "custom_foods.yaml")]


def test_role_reads_and_writes_only_what_it_needs(template):
    statements = [
        policy["PolicyDocument"]["Statement"] for policy in resources(template, "AWS::IAM::Policy").values()
        if "s3:PutObject" in str(policy)
    ]
    [allowed] = statements
    assert all(statement["Effect"] == "Allow" for statement in allowed)
    assert {
        action: as_list(statement["Resource"]) for statement in allowed for action in as_list(statement["Action"])
    } == {
        **dict.fromkeys(["s3:ListBucket", "s3:ListBucketVersions"], [BUCKET_ARN]),
        **dict.fromkeys(["sns:Publish", "sns:GetTopicAttributes"], [{"Ref": only(template, "AWS::SNS::Topic")[0]}]),
        **dict.fromkeys(["s3:GetObject", "s3:GetObjectVersion"], [objects(name) for name in (
            "workouts/*", "manual/*", "macrofactor/*", "deleted/*", "archive/*", "exports/*", "index/*",
            "exercise_aliases.yaml", "supplements.yaml", "reference_ranges.yaml",
            "custom_foods.yaml", "food_mappings.yaml", "food_db.json",
        )]),
        "s3:PutObject": [objects(name) for name in (
            "archive/*", "exports/*", "index/*", "food_db.json", "food_mappings.yaml")],
        "s3:DeleteObject": [objects("archive/workouts/*")],
        "ssm:GetParameters": [
            {"Fn::Join": ["", ["arn:", {"Ref": "AWS::Partition"}, f":ssm:eu-central-1:123456789012:parameter{name}"]]}
            for name in (USDA_KEY_PARAMETER, GEMINI_KEY_PARAMETER)
        ],
    }


def test_only_archived_workouts_may_be_deleted(template):
    """And no old version of them, which is what a mistake is undone from."""
    actions = [
        (action, as_list(statement["Resource"]))
        for policy in resources(template, "AWS::IAM::Policy").values()
        for statement in policy["PolicyDocument"]["Statement"]
        for action in as_list(statement["Action"])
    ]
    assert [(action, on) for action, on in actions if "Delete" in action or "*" in action] == [
        ("s3:DeleteObject", [objects("archive/workouts/*")])]


def test_emails(template):
    name, topic = only(template, "AWS::SNS::Topic")
    assert "KmsMasterKeyId" not in topic  # CloudWatch couldn't publish to an encrypted one
    _, subscription = only(template, "AWS::SNS::Subscription")
    assert subscription == {"Protocol": "email", "Endpoint": "test@example.com", "TopicArn": {"Ref": name}}
    assert resources(template, "AWS::SNS::TopicPolicy") == {}  # the default one lets the account's alarms publish


@pytest.mark.parametrize(("switched_on", "state"), [(False, "DISABLED"), (True, "ENABLED")])
def test_the_check_runs_at_8_in_berlin(by_switch, switched_on, state):
    _, schedule = only(by_switch[switched_on], "AWS::Scheduler::Schedule")
    assert schedule["ScheduleExpression"] == "cron(0 8 * * ? *)"
    assert schedule["ScheduleExpressionTimezone"] == "Europe/Berlin"
    assert schedule["FlexibleTimeWindow"] == {"Mode": "OFF"}
    assert schedule["State"] == state
    target = schedule["Target"]
    assert json.loads(target["Input"]) == {"command": "check"}
    assert target["RetryPolicy"]["MaximumRetryAttempts"] == 2
    [function] = [name for name, item in resources(by_switch[switched_on], "AWS::Lambda::Function").items()
                  if item.get("FunctionName") == FUNCTION_NAME]
    assert target["Arn"] == {"Fn::GetAtt": [function, "Arn"]}


@pytest.mark.parametrize("switched_on", [False, True])
def test_an_alarm_when_no_check_finished(by_switch, switched_on):
    template = by_switch[switched_on]
    _, metric_filter = only(template, "AWS::Logs::MetricFilter")
    assert metric_filter["LogGroupName"] == {"Ref": only(template, "AWS::Logs::LogGroup")[0]}
    assert metric_filter["FilterPattern"] == '{ ($.job = "check") && ($.outcome = "finished") }'
    [metric] = metric_filter["MetricTransformations"]
    assert metric["MetricValue"] == "1" and "DefaultValue" not in metric

    _, alarm = only(template, "AWS::CloudWatch::Alarm")
    expected = {
        "AlarmName": "omni-pilot-ingest-check", "MetricName": metric["MetricName"],
        "Namespace": metric["MetricNamespace"], "Statistic": "Sum", "Period": 3600, "EvaluationPeriods": 26,
        "DatapointsToAlarm": 26, "ComparisonOperator": "LessThanThreshold", "Threshold": 1,
        "TreatMissingData": "breaching", "ActionsEnabled": switched_on,
        "AlarmActions": [{"Ref": only(template, "AWS::SNS::Topic")[0]}],
    }
    assert {key: alarm[key] for key in expected} == expected


def test_it_is_on_since_the_go_live():
    app = (Path(__file__).parents[1] / "app.py").read_text()
    assert re.findall(r"^CHECK_SWITCHED_ON = .*$", app, re.MULTILINE) == ["CHECK_SWITCHED_ON = True"]
    assert "check_switched_on=CHECK_SWITCHED_ON," in app


def test_budget(template):
    _, budget = only(template, "AWS::Budgets::Budget")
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
