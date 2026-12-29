import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Match, Template
from omni_pilot_infra.data_stack import OmniPilotDataStack


@pytest.fixture(scope="module")
def template():
    stack = OmniPilotDataStack(
        App(), "OmniPilotData", env=Environment(account="123456789012", region="eu-central-1")
    )
    return Template.from_stack(stack)


def _as_list(value):
    return value if isinstance(value, list) else [value]


def test_bucket_is_private_versioned_encrypted_and_named(template):
    template.has_resource_properties("AWS::S3::Bucket", {
        "BucketName": "omni-pilot-data",
        "VersioningConfiguration": {"Status": "Enabled"},
        "PublicAccessBlockConfiguration": {
            "BlockPublicAcls": True, "BlockPublicPolicy": True,
            "IgnorePublicAcls": True, "RestrictPublicBuckets": True,
        },
        "BucketEncryption": Match.object_like({"ServerSideEncryptionConfiguration": [
            {"ServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]}),
    })


def test_lifecycle_rules(template):
    bucket = next(iter(template.find_resources("AWS::S3::Bucket").values()))
    rules = bucket["Properties"]["LifecycleConfiguration"]["Rules"]
    assert sorted(rules, key=lambda rule: rule.get("Prefix", "")) == [
        {"Status": "Enabled", "NoncurrentVersionExpiration": {"NoncurrentDays": 30}, "ExpiredObjectDeleteMarker": True},
        {"Status": "Enabled", "Prefix": "deleted/", "ExpirationInDays": 30},
        {"Status": "Enabled", "Prefix": "index/", "NoncurrentVersionExpiration": {"NoncurrentDays": 3}},
        {"Status": "Enabled", "Prefix": "manual/", "ExpirationInDays": 30},
        {"Status": "Enabled", "Prefix": "workouts/", "ExpirationInDays": 30},
    ]


def test_bucket_survives_stack_deletion(template):
    template.has_resource("AWS::S3::Bucket", {"DeletionPolicy": "Retain", "UpdateReplacePolicy": "Retain"})
    template.resource_count_is("Custom::S3AutoDeleteObjects", 0)


def test_bucket_requires_tls(template):
    template.has_resource_properties("AWS::S3::BucketPolicy", {"PolicyDocument": {"Statement": Match.array_with([
        Match.object_like({"Effect": "Deny", "Condition": {"Bool": {"aws:SecureTransport": "false"}}})])}})


def _rights(template, user_name):
    """Action -> the resources one user may use it on, from the only policy attached to that user."""
    [user_id] = template.find_resources("AWS::IAM::User", {"Properties": {"UserName": user_name}})
    [policy] = [p for p in template.find_resources("AWS::IAM::Policy").values()
                if {"Ref": user_id} in p["Properties"]["Users"]]
    assert policy["Properties"]["Users"] == [{"Ref": user_id}]
    statements = policy["Properties"]["PolicyDocument"]["Statement"]
    assert all(s["Effect"] == "Allow" for s in statements)
    rights = {}
    for statement in statements:
        for action in _as_list(statement["Action"]):
            rights.setdefault(action, []).extend(_as_list(statement["Resource"]))
    return rights


def _bucket_arn(template):
    return {"Fn::GetAtt": [next(iter(template.find_resources("AWS::S3::Bucket"))), "Arn"]}


def _objects(template, *names):
    return [{"Fn::Join": ["", [_bucket_arn(template), f"/{name}"]]} for name in names]


def test_there_are_two_users_with_one_policy_each(template):
    template.resource_count_is("AWS::IAM::User", 2)
    template.resource_count_is("AWS::IAM::Policy", 2)


def test_app_user_can_only_list_and_use_its_own_files(template):
    own_files = _objects(template, "food_db.json", "food_mappings.yaml", "custom_foods.yaml", "exports/*")
    assert _rights(template, "omni-pilot-app") == {
        "s3:ListBucket": [_bucket_arn(template)], "s3:GetObject": own_files, "s3:PutObject": own_files}


def test_phone_user_can_only_upload_and_delete_its_workouts(template):
    assert _rights(template, "omni-pilot-phone") == {
        "s3:PutObject": _objects(template, "workouts/*", "manual/*", "macrofactor/*", "deleted/*"),
        "s3:DeleteObject": _objects(template, "workouts/*"),
    }


def test_no_access_key_and_no_console_login(template):
    template.resource_count_is("AWS::IAM::AccessKey", 0)
    for user in template.find_resources("AWS::IAM::User").values():
        assert "LoginProfile" not in user["Properties"]


def test_outputs_bucket_and_user_names_only(template):
    assert set(template.find_outputs("*")) == {"BucketName", "UserName", "PhoneUserName"}
