"""Fixtures that apply to every test of the cloud package."""
import boto3
import pytest
from moto import mock_aws

from omni_pilot_cloud.store import Store

BUCKET = "omni-pilot-data"


@pytest.fixture(autouse=True)
def _no_real_aws(monkeypatch, tmp_path):
    """Made-up credentials and no AWS profile: a call that slips past moto can't reach the real account."""
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(name, "made-up")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-central-1")
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "no-config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "no-credentials"))
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    with mock_aws():
        yield


@pytest.fixture
def store(_no_real_aws) -> Store:
    """The app's bucket as moto fakes it: empty, versioned, with conditional writes."""
    client = boto3.client("s3", region_name="eu-central-1")
    client.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": "eu-central-1"})
    client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
    return Store(client, BUCKET)


@pytest.fixture
def ssm(_no_real_aws):
    """SSM as moto fakes it, in the app's region."""
    return boto3.client("ssm", region_name="eu-central-1")
