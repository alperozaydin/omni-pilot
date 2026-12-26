"""Commands for the Mac, with the user's own AWS login. Some ask the function in AWS to do something."""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError, ConnectionClosedError, ReadTimeoutError

from omni_pilot_cloud import BUCKET_NAME, FUNCTION_NAME, REGION, api_keys, mcp_tokens
from omni_pilot_cloud.analysis_table import print_answer
from omni_pilot_cloud.days import today_in_berlin
from omni_pilot_cloud.edit_config import edit_config
from omni_pilot_cloud.email_text import paragraph
from omni_pilot_cloud.server.answer import ReadableError
from omni_pilot_cloud.server.periods import whole_period
from omni_pilot_cloud.store import Store

# How `make analyze-cloud` waits for a function that is busy with a new file or the Ingest Check
BUSY_RETRY_S = 5
BUSY_WAIT_S = 120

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


def analyze(client, start: str | None, end: str | None, now: datetime) -> int:
    """Look up new foods, analyze the archived history and print it. A `start` gives exactly the named days."""
    start, end = ((text or "").strip() or None for text in (start, end))
    try:
        first, last = whole_period(start, end, today_in_berlin(now), "day", 1)
    except ReadableError as error:
        print(str(error).replace("start_date", "START").replace("end_date", "END"))
        return 1
    print("Looking up new foods and working out the figures. This can take several minutes.", flush=True)
    try:
        answer = _run(client, "analyze", wait_s=BUSY_WAIT_S, first=first.isoformat() if start else None,
                      last=last.isoformat())
    except KeyboardInterrupt:
        print("\nStopped waiting. If the function has started, it goes on, and what it finds is saved.")
        return 1
    return 1 if answer is None else print_answer(answer)


def _run(client, command: str, *, wait_s: int = 0, **event: object) -> dict | None:
    """Send the command to the function once and wait. Returns its answer, or prints why there is none.

    Only a busy function is asked again, for `wait_s` seconds: nothing has started then. After any other error, the
    command may be running.
    """
    name = "analysis" if command == "analyze" else command
    payload = json.dumps({"command": command, **event}).encode()
    began = time.monotonic()
    said_busy = False
    while True:
        try:
            response = client.invoke(FunctionName=FUNCTION_NAME, InvocationType="RequestResponse", Payload=payload)
            answer = json.loads(response["Payload"].read())
            break
        except ReadTimeoutError:
            print("No answer after 15 minutes. See the function's log before you start it again.")
            return None
        except ConnectionClosedError:
            print(f"The connection was lost, but the {name} may still run. "
                  "See the function's log before you start it again.")
            return None
        except (BotoCoreError, ClientError) as error:
            if not isinstance(error, ClientError) or error.response["Error"]["Code"] != "TooManyRequestsException":
                print(f"Could not start the {name}: {error}")
                return None
        if time.monotonic() - began >= wait_s:
            print("The function is busy with another file. Try again in a minute.")
            return None
        if not said_busy:
            print(f"The function is busy. Trying again for up to {wait_s // 60} minutes.", flush=True)
            said_busy = True
        time.sleep(BUSY_RETRY_S)
    if "FunctionError" in response:
        print(f"{name.capitalize()} failed: {answer.get('errorMessage', 'see the log of the function')}")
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
    analysis = commands.add_parser("analyze")
    analysis.add_argument("--start")
    analysis.add_argument("--end")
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
    if arguments.command == "analyze":
        return analyze(lambda_client(), arguments.start, arguments.end, datetime.now(UTC))
    if arguments.command == "ingest-check":
        return ingest_check(lambda_client())
    return rebuild_index(lambda_client())


if __name__ == "__main__":
    sys.exit(main())
