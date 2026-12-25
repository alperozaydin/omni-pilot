"""`make rebuild-index` and `make ingest-check`: what they print, and the exit code for every answer of the function."""
import io
import json

import pytest
from botocore.exceptions import ClientError, ConnectionClosedError, NoCredentialsError, ReadTimeoutError

from omni_pilot_cloud import commands


class FakeLambda:
    """Answers like Lambda's `invoke`, or raises."""

    def __init__(self, answer):
        self.answer = answer
        self.calls = []

    def invoke(self, **call):
        self.calls.append(call)
        if isinstance(self.answer, Exception):
            raise self.answer
        payload, extra = self.answer
        return {"StatusCode": 200, "Payload": io.BytesIO(json.dumps(payload).encode()), **extra}


def refused(code: str, message: str = "made-up message") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": message}}, "Invoke")


ENDPOINT = {"endpoint_url": "https://lambda.invalid"}


@pytest.mark.parametrize(("answer", "printed", "exit_code"), [
    (({"workouts": 3, "exports": 2, "failed": {}}, {}), ["Health Index rebuilt: 3 workouts, 2 exports"], 0),
    (({"workouts": 1, "exports": 1, "failed": {}}, {}), ["Health Index rebuilt: 1 workout, 1 export"], 0),
    (({"workouts": 0, "exports": 0, "failed": {}}, {}), ["Health Index rebuilt: 0 workouts, 0 exports"], 0),
    (
        ({"workouts": 2, "exports": 0, "failed": {"archive/workouts/A.json": "workout.start is missing"}}, {}),
        ["Health Index rebuilt: 2 workouts, 0 exports",
         "Not indexed: archive/workouts/A.json: workout.start is missing"],
        1,
    ),
    (
        ({"errorMessage": "the rebuild failed: ClientError SlowDown"}, {"FunctionError": "Unhandled"}),
        ["Rebuild failed: the rebuild failed: ClientError SlowDown"],
        1,
    ),
    (
        refused("TooManyRequestsException"),
        ["The function is busy with another file. Try again in a minute."],
        1,
    ),
    (
        ReadTimeoutError(**ENDPOINT),
        ["No answer after 15 minutes. See the function's log before you start it again."],
        1,
    ),
    (
        ConnectionClosedError(**ENDPOINT),
        ["The connection was lost, but the rebuild may still run. See the function's log before you start it again."],
        1,
    ),
    (NoCredentialsError(), ["Could not start the rebuild: Unable to locate credentials"], 1),
    (
        refused("ResourceNotFoundException", "Function not found"),
        ["Could not start the rebuild: An error occurred (ResourceNotFoundException) when calling the Invoke "
         "operation: Function not found"],
        1,
    ),
])
def test_rebuild_index(capsys, answer, printed, exit_code):
    client = FakeLambda(answer)
    assert commands.rebuild_index(client) == exit_code
    assert capsys.readouterr().out.splitlines() == printed
    [call] = client.calls
    assert json.loads(call.pop("Payload")) == {"command": "rebuild"}
    assert call == {"FunctionName": "omni-pilot-ingest", "InvocationType": "RequestResponse"}


NO_WORKOUT = {
    "text": "No Watch Workout has arrived since Mon 5 Jan 2026 (7 days).",
    "advice": "Nothing, if it was a rest week. Otherwise open My Workouts on the phone and check its upload.",
}
MISSING = {"text": "Nutrition is missing.", "advice": "Share an export.\nThis is the last reminder."}


@pytest.mark.parametrize(("answer", "printed", "exit_code"), [
    (
        ({"repaired": 2, "emailed": True, "problems": [NO_WORKOUT, MISSING]}, {}),
        ["Repaired: 2 files. Email sent: yes.",
         "No Watch Workout has arrived since Mon 5 Jan 2026 (7 days).",
         "  What to do: Nothing, if it was a rest week. Otherwise open My Workouts on the phone and check its upload.",
         "Nutrition is missing.", "  What to do: Share an export.", "  This is the last reminder."],
        0,
    ),
    (
        ({"repaired": 0, "emailed": False, "problems": []}, {}),
        ["Repaired: 0 files. Email sent: no.", "No open problems."],
        0,
    ),
    (
        ({"repaired": 1, "emailed": False, "problems": []}, {}),
        ["Repaired: 1 file. Email sent: no.", "No open problems."],
        0,
    ),
    (
        ({"errorMessage": "the check failed: ClientError SlowDown"}, {"FunctionError": "Unhandled"}),
        ["Check failed: the check failed: ClientError SlowDown"],
        1,
    ),
    (({}, {"FunctionError": "Unhandled"}), ["Check failed: see the log of the function"], 1),
    (refused("TooManyRequestsException"), ["The function is busy with another file. Try again in a minute."], 1),
    (
        ReadTimeoutError(**ENDPOINT),
        ["No answer after 15 minutes. See the function's log before you start it again."],
        1,
    ),
    (
        ConnectionClosedError(**ENDPOINT),
        ["The connection was lost, but the check may still run. See the function's log before you start it again."],
        1,
    ),
    (NoCredentialsError(), ["Could not start the check: Unable to locate credentials"], 1),
])
def test_ingest_check(capsys, answer, printed, exit_code):
    client = FakeLambda(answer)
    assert commands.ingest_check(client) == exit_code
    assert capsys.readouterr().out.splitlines() == printed
    [call] = client.calls
    assert json.loads(call.pop("Payload")) == {"command": "check"}
    assert call == {"FunctionName": "omni-pilot-ingest", "InvocationType": "RequestResponse"}


def test_main_runs_the_check(monkeypatch):
    client = FakeLambda(({"repaired": 0, "emailed": False, "problems": []}, {}))
    monkeypatch.setattr(commands, "lambda_client", lambda: client)
    assert commands.main(["ingest-check"]) == 0
    assert len(client.calls) == 1


def test_the_client_waits_for_the_whole_run_and_never_tries_twice():
    config = commands.lambda_client().meta.config
    assert config.read_timeout == 910
    assert config.retries["total_max_attempts"] == 1
    assert config.tcp_keepalive is True


def test_main_returns_the_exit_code(monkeypatch):
    client = FakeLambda(({"workouts": 0, "exports": 0, "failed": {"archive/workouts/A.json": "reason"}}, {}))
    monkeypatch.setattr(commands, "lambda_client", lambda: client)
    assert commands.main(["rebuild-index"]) == 1
    assert len(client.calls) == 1


def test_main_needs_a_known_command(capsys):
    with pytest.raises(SystemExit) as stopped:
        commands.main(["something-else"])
    assert stopped.value.code == 2


def test_the_token_commands_need_a_name(capsys):
    for command in ("mcp-token", "mcp-token-remove"):
        with pytest.raises(SystemExit) as stopped:
            commands.main([command])
        assert stopped.value.code == 2
