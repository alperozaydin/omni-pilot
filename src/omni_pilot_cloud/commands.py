"""Commands for the Mac that ask the function in AWS to do something, with the user's own AWS login."""
from __future__ import annotations

import argparse
import json
import sys

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError, ConnectionClosedError, ReadTimeoutError

from omni_pilot_cloud import FUNCTION_NAME, REGION


def lambda_client():
    """A client that waits for a whole run (15 minutes) and never sends the same command twice."""
    config = Config(read_timeout=910, retries={"total_max_attempts": 1}, tcp_keepalive=True)
    return boto3.client("lambda", region_name=REGION, config=config)


def rebuild_index(client) -> int:
    """Start a full rebuild, wait for it and print the result. Returns the exit code."""
    try:
        response = client.invoke(
            FunctionName=FUNCTION_NAME,
            InvocationType="RequestResponse",
            Payload=json.dumps({"command": "rebuild"}).encode(),
        )
        answer = json.loads(response["Payload"].read())
    except ReadTimeoutError:
        print("No answer after 15 minutes. See the function's log before you start it again.")
        return 1
    except ConnectionClosedError:
        print("The connection was lost, but the rebuild may still run. "
              "See the function's log before you start it again.")
        return 1
    except (BotoCoreError, ClientError) as error:
        if isinstance(error, ClientError) and error.response["Error"]["Code"] == "TooManyRequestsException":
            print("The function is busy with another file. Try again in a minute.")
        else:
            print(f"Could not start the rebuild: {error}")
        return 1
    if "FunctionError" in response:
        print(f"Rebuild failed: {answer.get('errorMessage', 'see the log of the function')}")
        return 1
    print(f"Health Index rebuilt: {answer['indexed']} workout{'' if answer['indexed'] == 1 else 's'}")
    for archive_key, reason in answer["failed"].items():
        print(f"Not indexed: {archive_key}: {reason}")
    return 1 if answer["failed"] else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="omni_pilot_cloud.commands")
    parser.add_argument("command", choices=["rebuild-index"])
    parser.parse_args(argv)
    return rebuild_index(lambda_client())


if __name__ == "__main__":
    sys.exit(main())
