"""Entry point of the server function. Lambda imports it once per instance, so everything starts here."""
from __future__ import annotations

import os

import boto3
from botocore.config import Config

from omni_pilot_cloud import MICRONUTRIENTS_SETTING
from omni_pilot_cloud.server.app import start
from omni_pilot_cloud.server.login import Tokens
from omni_pilot_cloud.store import Store


def _client(service: str, read_timeout: int):
    """A client that gives up early enough for an answer within Lambda's 30 seconds."""
    config = Config(connect_timeout=2, read_timeout=read_timeout, retries={"total_max_attempts": 2})
    return boto3.client(service, config=config)


handler = start(Store(_client("s3", 5), os.environ["BUCKET"]), Tokens(_client("ssm", 3)), os.environ["MCP_HOSTNAME"],
                micronutrients=os.environ.get(MICRONUTRIENTS_SETTING) == "on")
