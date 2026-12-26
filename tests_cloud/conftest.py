"""Fixtures that apply to every test of the cloud package."""
import asyncio
import logging
import sqlite3
from contextlib import closing
from datetime import UTC, datetime

import boto3
import pytest
import requests
from moto import mock_aws

from omni_pilot.translator import translate_new_foods
from omni_pilot_cloud import GEMINI_KEY_PARAMETER, USDA_KEY_PARAMETER, health_index
from omni_pilot_cloud.export_file import read_export_file
from omni_pilot_cloud.export_index import add_export
from omni_pilot_cloud.food_lookup import Lookups
from omni_pilot_cloud.store import Store
from tests_cloud.food_services import FoodServices

BUCKET = "omni-pilot-data"
UPLOADED = datetime(2026, 1, 10, tzinfo=UTC)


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


@pytest.fixture(autouse=True)
def _logging_on_again():
    """The function's entry point switches off Python's logging for its whole process."""
    yield
    logging.disable(logging.NOTSET)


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


@pytest.fixture
def services(_no_real_aws):
    """USDA and Gemini, both empty and working. No wait between two tries.

    moto replaces the same method, so this one comes after it and goes before it, which `monkeypatch` wouldn't.
    """
    adapter = requests.adapters.HTTPAdapter
    moto_send = adapter.send
    fake = FoodServices(send_to_aws=lambda request, **options: moto_send(adapter(), request, **options))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(adapter, "send", lambda self, request, **options: fake.send(request, **options))
        patch.setattr(translate_new_foods.retry, "sleep", lambda seconds: None)
        yield fake


@pytest.fixture
def lookups(ssm, services) -> Lookups:
    """What `run` gets with the switch on: both keys are stored, and `services` answers."""
    for name in (USDA_KEY_PARAMETER, GEMINI_KEY_PARAMETER):
        ssm.put_parameter(Name=name, Value="SECRET-KEY", Type="SecureString")
    return Lookups(ssm, "test-model")


@pytest.fixture
def keep_running():
    """Keep a server that was just started until the end of the test, and close its event loop then.

    An instance of the function ends with its process. In a test, Python would clean up a server while its loop is
    still open, and warn.
    """
    running = []

    def keep(handle):
        running.append((handle, asyncio.get_event_loop()))
        return handle

    yield keep
    for _, loop in running:
        loop.close()
    asyncio.set_event_loop(None)


@pytest.fixture
def tables(tmp_path):
    """tables(export, …) → every table after merging the exports in this order. One is its bytes, or
    (bytes, time of the upload)."""

    def build(*exports) -> dict[str, list[dict]]:
        with closing(health_index.create(tmp_path / "health.sqlite")) as connection:
            connection.row_factory = sqlite3.Row
            for given in exports:
                body, uploaded_at = given if isinstance(given, tuple) else (given, UPLOADED)
                export = read_export_file(body)
                add_export(connection, export, export.key, '"e"', uploaded_at)
            names = [row["name"] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
            return {name: sorted((dict(row) for row in connection.execute(f"SELECT * FROM {name}")), key=str)
                    for name in names}

    return build
