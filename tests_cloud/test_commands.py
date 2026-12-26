"""`make rebuild-index`, `make ingest-check` and `make analyze-cloud`: what they print, and the exit code for every
answer of the function. `test_analysis_table.py` has the table."""
import io
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError, ConnectionClosedError, NoCredentialsError, ReadTimeoutError

from omni_pilot_cloud import commands


class FakeLambda:
    """Answers like Lambda's `invoke`, or raises. With a list, each call has its own answer."""

    def __init__(self, answer):
        self.answer = answer
        self.calls = []

    def invoke(self, **call):
        self.calls.append(call)
        answer = self.answer.pop(0) if isinstance(self.answer, list) else self.answer
        if isinstance(answer, BaseException):
            raise answer
        payload, extra = answer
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


NOW = datetime(2026, 1, 5, 12, tzinfo=UTC)
FIRST_LINE = "Looking up new foods and working out the figures. This can take several minutes."
BUSY = "The function is busy. Trying again for up to 2 minutes."
STILL_BUSY = "The function is busy with another file. Try again in a minute."
REFUSED = ({"analysis": None, "refused": "There are no figures.", "lookups": None}, {})
SHOWN = ({"analysis": {
    "first": None, "last": "2026-01-05", "supplements": "ok", "nutrients": [{
        "category": "Minerals", "name": "Iron", "unit": "mg", "amount": 12.0, "at_least": False, "target": 11,
        "share": 109, "status": "ok", "counted": 1, "wanted": 1, "limit": 45, "limit_covers": None, "supplement": None,
        "usda_data": 100.0, "above": None, "needed": 1}],
    "periods": [{
        "wanted": 1, "counted": ["2026-01-05"], "searched": 1, "left_out": [], "no_data_before": None,
        "partly_logged": False, "not_counted": [], "not_counted_pct": 0, "uncertain_pct": 0, "uncertain": []}],
    "recipes": [], "skipped": [], "logged_fiber_pct": None}, "refused": None, "lookups": None}, {})


@pytest.fixture
def clock(monkeypatch):
    """Time that passes only while the command sleeps. Returns how long each sleep was."""
    slept = []
    monkeypatch.setattr(commands, "time", SimpleNamespace(sleep=slept.append, monotonic=lambda: 1000 + sum(slept)))
    return slept


def sent(client: FakeLambda) -> dict:
    [call] = client.calls
    return json.loads(call["Payload"])


def test_analyze(capsys):
    client = FakeLambda(SHOWN)
    assert commands.analyze(client, None, None, NOW) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[:2] == [FIRST_LINE, "1 nutrient from food and supplements, per day, up to Mon 5 Jan 2026"]
    assert any(line.startswith("Iron ") for line in lines)
    assert sent(client) == {"command": "analyze", "first": None, "last": "2026-01-05"}
    [call] = client.calls
    assert (call["FunctionName"], call["InvocationType"]) == ("omni-pilot-ingest", "RequestResponse")

    assert commands.analyze(FakeLambda(REFUSED), None, None, NOW) == 1
    assert capsys.readouterr().out.splitlines() == [FIRST_LINE, "There are no figures."]


@pytest.mark.parametrize(("start", "end", "first", "last"), [
    ("2026-01-01", "2026-01-03", "2026-01-01", "2026-01-03"), ("2026-01-01", None, "2026-01-01", "2026-01-05"),
    (None, "2026-01-03", None, "2026-01-03"), ("2026-01-05", "2026-01-05", "2026-01-05", "2026-01-05"),
    ("2026-01-01", "2026-02-01", "2026-01-01", "2026-01-05"), (None, "2026-02-01", None, "2026-01-05"),
    ("", "", None, "2026-01-05"), ("  ", " ", None, "2026-01-05"), ("", "2026-01-03", None, "2026-01-03"),
    (" 2026-01-01 ", "", "2026-01-01", "2026-01-05"),
])
def test_the_dates(start, end, first, last):
    client = FakeLambda(REFUSED)
    commands.analyze(client, start, end, NOW)
    assert sent(client) == {"command": "analyze", "first": first, "last": last}


@pytest.mark.parametrize(("start", "end", "text"), [
    ("5.1.2026", None, "START has to be a day in the form 2026-01-05."),
    (None, "2026-02-30", "END has to be a day in the form 2026-01-05."),
    ("2026-01-06", None, "START 2026-01-06 is in the future. Use an earlier day."),
    ("2026-01-04", "2026-01-03",
     "START 2026-01-04 is after END 2026-01-03. Change one of them, or leave END out for up to today."),
])
def test_wrong_dates_call_nothing(capsys, start, end, text):
    client = FakeLambda(SHOWN)
    assert commands.analyze(client, start, end, NOW) == 1
    assert (capsys.readouterr().out.splitlines(), client.calls) == ([text], [])


def test_today_is_the_day_in_berlin():
    client = FakeLambda(REFUSED)
    commands.analyze(client, None, None, datetime(2026, 1, 4, 23, 30, tzinfo=UTC))
    assert sent(client)["last"] == "2026-01-05"


def test_a_busy_function_is_tried_again(capsys, clock):
    client = FakeLambda([refused("TooManyRequestsException"), refused("TooManyRequestsException"), SHOWN])
    assert commands.analyze(client, None, None, NOW) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[:2] == [FIRST_LINE, BUSY] and lines[2].startswith("1 nutrient ")
    assert (len(client.calls), clock) == (3, [5, 5])


def test_a_function_that_stays_busy(capsys, clock):
    client = FakeLambda(refused("TooManyRequestsException"))
    assert commands.analyze(client, None, None, NOW) == 1
    assert capsys.readouterr().out.splitlines() == [FIRST_LINE, BUSY, STILL_BUSY]
    assert (len(client.calls), sum(clock)) == (25, 120)


@pytest.mark.parametrize(("answer", "text"), [
    (ReadTimeoutError(**ENDPOINT), "No answer after 15 minutes. See the function's log before you start it again."),
    (ConnectionClosedError(**ENDPOINT), "The connection was lost, but the analysis may still run. "
     "See the function's log before you start it again."),
    (refused("ResourceNotFoundException", "Function not found"),
     "Could not start the analysis: An error occurred (ResourceNotFoundException) when calling the Invoke operation: "
     "Function not found"),
    (NoCredentialsError(), "Could not start the analysis: Unable to locate credentials"),
    (({"errorMessage": "the analysis failed: KeyError"}, {"FunctionError": "Unhandled"}),
     "Analysis failed: the analysis failed: KeyError"),
])
def test_only_a_busy_function_is_tried_again(capsys, clock, answer, text):
    """Anything else may have started already."""
    client = FakeLambda([refused("TooManyRequestsException"), answer])
    assert commands.analyze(client, None, None, NOW) == 1
    assert capsys.readouterr().out.splitlines() == [FIRST_LINE, BUSY, text]
    assert len(client.calls) == 2


@pytest.mark.parametrize("command", [commands.rebuild_index, commands.ingest_check])
def test_the_other_commands_do_not_wait(capsys, clock, command):
    client = FakeLambda(refused("TooManyRequestsException"))
    assert command(client) == 1
    assert capsys.readouterr().out.splitlines() == [STILL_BUSY]
    assert (len(client.calls), clock) == (1, [])


@pytest.mark.parametrize("where", ["the call", "the waiting"])
def test_ctrl_c(capsys, clock, monkeypatch, where):
    def stop(seconds: float) -> None:
        raise KeyboardInterrupt

    client = FakeLambda(KeyboardInterrupt() if where == "the call" else refused("TooManyRequestsException"))
    monkeypatch.setattr(commands.time, "sleep", stop)
    assert commands.analyze(client, None, None, NOW) == 1
    assert capsys.readouterr().out.splitlines()[-1] == (
        "Stopped waiting. If the function has started, it goes on, and what it finds is saved.")
    assert len(client.calls) == 1


def test_main_analyzes(monkeypatch):
    client = FakeLambda(REFUSED)
    monkeypatch.setattr(commands, "lambda_client", lambda: client)
    assert commands.main(["analyze", "--start=2026-01-01", "--end=2026-01-03"]) == 1
    assert sent(client) == {"command": "analyze", "first": "2026-01-01", "last": "2026-01-03"}
    client.calls.clear()
    assert commands.main(["analyze"]) == 1
    assert sent(client)["first"] is None
