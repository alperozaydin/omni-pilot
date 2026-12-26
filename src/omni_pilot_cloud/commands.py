"""Commands for the Mac, with the user's own AWS login. Some ask the function in AWS to do something."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError, ConnectionClosedError, ReadTimeoutError

from omni_pilot_cloud import BUCKET_NAME, FUNCTION_NAME, REGION, api_keys, mcp_tokens
from omni_pilot_cloud.edit_config import edit_config
from omni_pilot_cloud.email_text import paragraph
from omni_pilot_cloud.store import Store


def lambda_client():
    """A client that waits for a whole run (15 minutes) and never sends the same command twice."""
    config = Config(read_timeout=910, retries={"total_max_attempts": 1}, tcp_keepalive=True)
    return boto3.client("lambda", region_name=REGION, config=config)


def ssm_client():
    return boto3.client("ssm", region_name=REGION)


def s3_client():
    """A client that never sends the same write twice: after a lost answer, S3 would call the second one a conflict.

    Its session is its own, because the default one keeps an expired login.
    """
    return boto3.Session().client("s3", region_name=REGION, config=Config(retries={"total_max_attempts": 1}))


def rebuild_index(client) -> int:
    """Start a full rebuild, wait for it and print the result. Returns the exit code."""
    answer = _run(client, "rebuild")
    if answer is None:
        return 1
    print(f"Health Index rebuilt: {_count(answer['workouts'], 'workout')}, {_count(answer['exports'], 'export')}")
    for archive_key, reason in answer["failed"].items():
        print(f"Not indexed: {archive_key}: {reason}")
    return 1 if answer["failed"] else 0


def ingest_check(client) -> int:
    """Run the Ingest Check now, wait for it and print the result. Open problems are no failure of the command."""
    answer = _run(client, "check")
    if answer is None:
        return 1
    print(f"Repaired: {_count(answer['repaired'], 'file')}. Email sent: {'yes' if answer['emailed'] else 'no'}.")
    for problem in answer["problems"]:
        print(paragraph(problem["text"], problem["advice"]))
    if not answer["problems"]:
        print("No open problems.")
    return 0


def _run(client, command: str) -> dict | None:
    """Send the command to the function once and wait. Returns its answer, or prints why there is none."""
    try:
        response = client.invoke(
            FunctionName=FUNCTION_NAME,
            InvocationType="RequestResponse",
            Payload=json.dumps({"command": command}).encode(),
        )
        answer = json.loads(response["Payload"].read())
    except ReadTimeoutError:
        print("No answer after 15 minutes. See the function's log before you start it again.")
        return None
    except ConnectionClosedError:
        print(f"The connection was lost, but the {command} may still run. "
              "See the function's log before you start it again.")
        return None
    except (BotoCoreError, ClientError) as error:
        if isinstance(error, ClientError) and error.response["Error"]["Code"] == "TooManyRequestsException":
            print("The function is busy with another file. Try again in a minute.")
        else:
            print(f"Could not start the {command}: {error}")
        return None
    if "FunctionError" in response:
        print(f"{command.capitalize()} failed: {answer.get('errorMessage', 'see the log of the function')}")
        return None
    return answer


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="omni_pilot_cloud.commands")
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("rebuild-index", "ingest-check", "set-api-keys"):
        commands.add_parser(command)
    for command in ("mcp-token", "mcp-token-remove"):
        commands.add_parser(command).add_argument("name")
    edit = commands.add_parser("edit-config")
    edit.add_argument("--from", dest="start_from", type=Path)
    edit.add_argument("name")
    arguments = parser.parse_args(argv)
    if arguments.command == "edit-config":
        try:
            client = s3_client()
        except BotoCoreError as error:  # such as a profile that doesn't exist
            print(f"Could not log in to AWS: {error}")
            return 1
        return edit_config(Store(client, BUCKET_NAME), arguments.name, arguments.start_from,
                           log_in_again=lambda: Store(s3_client(), BUCKET_NAME))
    if arguments.command == "mcp-token":
        return mcp_tokens.create_token(ssm_client(), arguments.name)
    if arguments.command == "mcp-token-remove":
        return mcp_tokens.remove_token(ssm_client(), arguments.name)
    if arguments.command == "set-api-keys":
        try:
            client = ssm_client()
        except BotoCoreError as error:
            print(f"Could not log in to AWS: {type(error).__name__}")
            return 1
        except KeyboardInterrupt:
            print("\nCancelled. Nothing was stored.")
            return 1
        return api_keys.set_api_keys(client)
    if arguments.command == "ingest-check":
        return ingest_check(lambda_client())
    return rebuild_index(lambda_client())


if __name__ == "__main__":
    sys.exit(main())
