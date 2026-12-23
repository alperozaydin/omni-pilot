"""The MCP server over HTTP, with requests as API Gateway sends them, in both protocol versions."""
import asyncio
import gc
import json
import logging
import runpy
from datetime import UTC, datetime
from unittest.mock import Mock

import boto3
import pytest

from omni_pilot_cloud import INDEX_KEY, TOKEN_PATH
from omni_pilot_cloud.server import get_workout as get_workout_module
from omni_pilot_cloud.server.app import _token, start
from omni_pilot_cloud.server.login import Tokens, fingerprint
from tests_cloud.helpers import archive, call, gateway_event, index_file_of, s3_error, sample_past, sample_run

HOST = "mcp.example.com"
VERSIONS = ["2025-11-25", "2026-07-28"]
CRASHED = "Something went wrong on the server."
LIST_TOOLS = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
LAST_WORKOUT = {
    "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "get_workout", "arguments": {}},
}


@pytest.fixture(params=VERSIONS)
def version(request):
    return request.param


def add_token(ssm, name, token):
    ssm.put_parameter(Name=f"{TOKEN_PATH}/{name}", Value=fingerprint(token), Type="SecureString")


def start_server(store, ssm, folder):
    return start(store, Tokens(ssm), HOST, folder=folder, now=lambda: datetime(2026, 1, 6, 23, 30, tzinfo=UTC))


@pytest.fixture
def app(store, ssm, tmp_path, keep_running):
    """A running server with a week of runs. The client `claude` has the token GOOD."""
    add_token(ssm, "claude", "GOOD")
    store.put(INDEX_KEY, index_file_of(tmp_path, sample_run(), *sample_past(3)))
    return keep_running(start_server(store, ssm, tmp_path / "server"))


@pytest.fixture
def s3_calls(store):
    calls = []
    store._client.meta.events.register("before-call.s3", lambda model, **kwargs: calls.append(model.name))
    return calls


@pytest.fixture
def log(capsys):
    """Return the lines logged since the last call."""
    return lambda: [json.loads(line) for line in capsys.readouterr().out.splitlines()]


def ask(app, tool, arguments, version):
    """Call a tool with a good token. Returns if the answer is an error, and its text."""
    status, body = call(app, tool, arguments, token="GOOD", version=version)
    assert status == 200
    [content] = body["result"]["content"]
    return body["result"]["isError"], content["text"]


def send(app, body=LIST_TOOLS, *, token="GOOD", version="2025-11-25", authorization=None, **options):
    """Send any request. `authorization` is the whole header."""
    event = gateway_event(body, token=token, version=version, **options)
    if authorization is not None:
        event["headers"]["authorization"] = authorization
    return app(event, None)


def crash(monkeypatch, error):
    """Let the next query of get_workout fail."""
    monkeypatch.setattr(get_workout_module, "newest", Mock(side_effect=error))


def test_answers_a_tool_call_once(app, version):
    status, body = call(app, "get_workout", {}, token="GOOD", version=version)
    assert status == 200
    result = body["result"]
    assert result["isError"] is False
    assert "structuredContent" not in result
    [content] = result["content"]
    assert content["type"] == "text"
    assert content["text"].startswith("Running (2 steps), Mon 5 Jan 2026, 07:00 to 07:41\nID: TEST-1")
    assert content["text"].endswith("Workouts have arrived up to Mon 5 Jan 2026.")


def test_every_tool_answers(app, store, version):
    document = sample_run(series={"heartRate": {"fields": ["t", "value"], "data": [[0, 101], [30, 102]]}})
    archive(store, document)
    is_error, text = ask(app, "list_workouts", {"type": "running", "end_date": "2026-01-03"}, version)
    assert not is_error and text.startswith("3 workouts from Sun 7 Dec 2025 to Sat 3 Jan 2026")
    is_error, text = ask(app, "list_workouts", {}, version)  # up to today, which has begun in Berlin
    assert not is_error and text.startswith("4 workouts from Thu 11 Dec 2025 to Wed 7 Jan 2026")
    arguments = {"workout_id": "TEST-1", "metrics": ["heart_rate"], "start_minute": 0, "end_minute": 1}
    is_error, text = ask(app, "get_workout_series", arguments, version)
    assert not is_error and "0:00 to 1:00 of 41:00" in text and "101" in text


def test_lists_three_read_only_tools(app, version):
    answer = send(app, version=version)
    assert answer["statusCode"] == 200
    tools = {tool["name"]: tool for tool in json.loads(answer["body"])["result"]["tools"]}
    assert {name: list(tool["inputSchema"]["properties"]) for name, tool in tools.items()} == {
        "get_workout": ["workout_id", "date", "type"],
        "list_workouts": ["start_date", "end_date", "type", "cursor"],
        "get_workout_series": ["workout_id", "metrics", "start_minute", "end_minute"],
    }
    assert {name: tool["inputSchema"].get("required", []) for name, tool in tools.items()} == {
        "get_workout": [], "list_workouts": [], "get_workout_series": ["workout_id"],
    }
    for tool in tools.values():
        assert tool["annotations"] == {
            "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False,
        }
        assert "outputSchema" not in tool
        for parameter in tool["inputSchema"]["properties"]:
            assert parameter in tool["description"]


def test_says_how_to_read_the_answers(app):
    params = {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}
    answer = send(app, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": params})
    instructions = json.loads(answer["body"])["result"]["instructions"]
    for part in ("Read-only", "Zone 3+ Time", "h:min:s", "not recorded", "newest workout"):
        assert part in instructions


def test_unknown_parameters_are_refused_by_name(app, version):
    is_error, text = ask(app, "get_workout", {"day": "2026-01-05"}, version)
    assert is_error
    assert text == "get_workout has no parameter 'day'. It has: workout_id, date, type."
    is_error, text = ask(app, "get_workout", {"x" * 10_000: 1}, version)
    assert is_error and len(text) < 200


def test_unknown_tools_are_refused(app, version):
    assert ask(app, "drop_workout", {"day": 1}, version) == (True, "Unknown tool.")


def test_empty_parameters_count_as_not_given(app, version):
    is_error, text = ask(app, "get_workout", {"date": "", "type": None}, version)
    assert not is_error and "ID: TEST-1" in text


def test_readable_errors_have_no_prefix(app, version):
    is_error, text = ask(app, "get_workout", {"date": "2026-01-04"}, version)
    assert is_error and text.startswith("No workout on Sun 4 Jan 2026.")


def test_wrong_metric_names_the_choices(app, version):
    is_error, text = ask(app, "get_workout_series", {"workout_id": "TEST-1", "metrics": ["SECRET"]}, version)
    assert is_error and text.startswith("metrics")
    assert "heart_rate" in text and "cadence" in text
    assert "SECRET" not in text


def test_wrong_input_gives_one_line_per_parameter(app, version):
    arguments = {"workout_id": "", "start_minute": "SECRET"}
    is_error, text = ask(app, "get_workout_series", arguments, version)
    assert is_error and "SECRET" not in text
    assert [line.partition(":")[0] for line in text.splitlines()] == ["workout_id", "start_minute"]


def test_a_crash_is_hidden_from_the_client_and_named_in_the_log(app, version, capsys, monkeypatch):
    crash(monkeypatch, ValueError("SECRET 150"))
    assert ask(app, "get_workout", {}, version) == (True, CRASHED)
    output = capsys.readouterr()
    [line] = [json.loads(text) for text in output.out.splitlines()]
    assert (line["tool"], line["outcome"], line["error"]) == ("get_workout", "crashed", "ValueError")
    assert any(place.startswith("get_workout.py:") for place in line["at"])
    assert "SECRET" not in output.out + output.err


@pytest.mark.parametrize(("header", "status", "reason"), [
    (None, 401, "missing"), ("Bearer", 401, "missing"), ("Bearer  ", 401, "missing"), ("Basic x", 401, "missing"),
    ("GOOD", 401, "missing"), ("Bearer wrong", 401, "unknown"), ("Bearer GOOD,Bearer GOOD", 401, "unknown"),
    ("Bearer good", 401, "unknown"), ("Bearer GOOD", 200, None), ("bearer GOOD", 200, None),
])
def test_login(app, s3_calls, log, header, status, reason):
    s3_calls.clear()
    answer = send(app, LAST_WORKOUT, token=None, authorization=header)
    assert answer["statusCode"] == status
    [line] = log()
    assert line.get("reason") == reason
    if status == 401:
        assert answer["headers"]["www-authenticate"] == "Bearer"
        assert list(json.loads(answer["body"])) == ["error"]
        assert line["outcome"] == "refused"
        assert s3_calls == []
        # The MCP code would answer 421 and 405.
        assert send(app, token=None, authorization=header, host="other.example.com")["statusCode"] == 401
        assert send(app, None, token=None, authorization=header, method="GET")["statusCode"] == 401
    else:
        assert s3_calls != []


def test_the_token_comes_from_exactly_one_header():
    good, other = (b"authorization", b"Bearer GOOD"), (b"authorization", b"Bearer OTHER")
    assert _token({"headers": [good]}) == "GOOD"
    assert _token({"headers": [good, other]}) is None  # API Gateway joins them, but nobody promises that


def test_login_unavailable_is_a_503(app, ssm, s3_calls, log):
    def fail(**kwargs):
        raise s3_error("ThrottlingException")

    ssm.meta.events.register("before-call.ssm.GetParametersByPath", fail)
    s3_calls.clear()
    answer = send(app, LAST_WORKOUT)
    assert answer["statusCode"] == 503
    assert list(json.loads(answer["body"])) == ["error"]
    assert s3_calls == []
    [line] = log()
    assert (line["outcome"], line["error"]) == ("unavailable", "ClientError ThrottlingException")
    assert any(place.startswith("login.py:") for place in line["at"])


def test_an_error_outside_of_a_tool_is_a_500(app, monkeypatch, capsys, caplog):
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(Tokens, "client_of", Mock(side_effect=ValueError("SECRET 150")))
    answer = send(app, LAST_WORKOUT)
    assert answer["statusCode"] == 500
    assert CRASHED in answer["body"]
    output = capsys.readouterr()
    [line] = [json.loads(text) for text in output.out.splitlines()]
    assert (line["outcome"], line["error"], line["status"]) == ("crashed", "ValueError", 500)
    assert any(place.startswith("app.py:") for place in line["at"])
    assert "SECRET" not in answer["body"] + output.out + output.err + caplog.text


def test_wrong_host_and_get(app, version):
    assert send(app, version=version, host="other.example.com")["statusCode"] == 421
    assert send(app, None, version=version, method="GET")["statusCode"] == 405


def test_many_requests_to_one_instance(app, version):
    gc.collect()  # would clean up the running MCP server if nothing referred to it
    assert [send(app, LAST_WORKOUT, version=version)["statusCode"] for _ in range(5)] == [200] * 5


def test_two_servers_in_one_process(app, store, ssm, tmp_path, keep_running, version):
    other = keep_running(start_server(store, ssm, tmp_path / "other"))
    assert [send(handle, LAST_WORKOUT, version=version)["statusCode"] for handle in (app, other, app)] == [200] * 3
    send(other)
    asyncio.get_event_loop().close()  # the other server's
    assert send(app, LAST_WORKOUT, version=version)["statusCode"] == 200


def test_log_lines(app, log, store, monkeypatch, version):
    def line_of(*args, **options):
        answer = send(app, *args, **{"version": version, **options})
        [line] = log()
        assert line["status"] == answer["statusCode"]
        assert line["bytes"] == len(answer.get("body", "").encode())
        assert isinstance(line["duration_ms"], int)
        return {key: value for key, value in line.items() if key not in ("status", "bytes", "duration_ms")}

    def tool_call(name, **arguments):
        return {**LAST_WORKOUT, "params": {"name": name, "arguments": arguments}}

    answered = {"client": "claude", "tool": "get_workout", "outcome": "answered"}
    error = {**answered, "outcome": "error"}
    rejected = {"client": "claude", "method": "tools/list", "outcome": "rejected"}
    assert line_of(LAST_WORKOUT) == answered
    assert line_of(LIST_TOOLS) == {"client": "claude", "method": "tools/list", "outcome": "answered"}
    assert line_of(tool_call("get_workout", date="2026-01-04")) == error
    assert line_of(tool_call("get_workout", day="2026-01-05")) == error
    assert line_of(tool_call("get_workout", date=5)) == error
    assert line_of(tool_call("drop_workout")) == {**error, "tool": "unknown"}
    assert line_of(LIST_TOOLS, host="other.example.com") == rejected
    assert line_of(None, method="GET") == {**rejected, "method": "unknown"}
    assert line_of("not JSON") == {**rejected, "method": "unknown"}
    assert line_of("[" * 100_000) == {**rejected, "method": "unknown"}
    assert line_of("[]") == {**rejected, "method": "unknown"}
    assert line_of(LIST_TOOLS, token=None) == {"outcome": "refused", "reason": "missing"}
    assert line_of(LIST_TOOLS, token="wrong") == {"outcome": "refused", "reason": "unknown"}

    with monkeypatch.context() as patch:
        crash(patch, s3_error("SlowDown"))
        line = line_of(LAST_WORKOUT)
        assert line.pop("at")
        assert line == {**answered, "outcome": "crashed", "error": "ClientError SlowDown"}
    store.put(INDEX_KEY, b"broken")
    assert line_of(LAST_WORKOUT) == {**error, "reason": "outdated"}


@pytest.mark.parametrize(("method", "logged"), [
    ("prompts/list", "prompts/list"), ("notifications/roots/list_changed", "notifications/roots/list_changed"),
    ("a" * 40, "a" * 40), ("a" * 41, "unknown"), ("tools/list 150", "unknown"), ("tools/list\n", "unknown"),
    ("", "unknown"), (5, "unknown"), (None, "unknown"),
])
def test_only_what_looks_like_a_method_is_logged(app, log, method, logged):
    send(app, {"jsonrpc": "2.0", "id": 1, "method": method})
    [line] = log()
    assert line["method"] == logged


def test_logs_hold_nothing_private(app, capsys, caplog, monkeypatch, version):
    caplog.set_level(logging.INFO)  # Lambda writes only warnings and errors
    is_error, text = ask(app, "get_workout", {"workout_id": "TEST-1"}, version)
    assert not is_error and "150 bpm" in text
    assert ask(app, "get_workout", {"date": "2026-01-04"}, version)[0]
    assert ask(app, "get_workout", {"workout_id": "PRIVATE-ID"}, version)[0]
    assert ask(app, "get_workout", {"PRIVATE-NAME": "PRIVATE-VALUE"}, version)[0]
    assert ask(app, "get_workout_series", {"workout_id": "TEST-1", "metrics": ["PRIVATE-METRIC"]}, version)[0]
    assert ask(app, "PRIVATE-TOOL", {}, version)[0]
    assert send(app, token="PRIVATE-TOKEN", version=version)["statusCode"] == 401
    assert send(app, {**LIST_TOOLS, "method": "PRIVATE METHOD"}, version=version)["statusCode"] in (200, 404)
    assert send(app, "PRIVATE BODY", version=version)["statusCode"] == 400
    assert send(app, host="PRIVATE-HOST", version=version)["statusCode"] == 421
    event = gateway_event(LIST_TOOLS, token="GOOD", version=version)
    event["headers"]["origin"] = "https://PRIVATE-ORIGIN"
    assert app(event, None)["statusCode"] == 403
    crash(monkeypatch, ValueError("PRIVATE 150"))
    assert ask(app, "get_workout", {}, version) == (True, CRASHED)

    output = capsys.readouterr()
    assert len(output.out.splitlines()) == 12
    assert not [record for record in caplog.records if record.name.startswith(("mcp", "mangum"))]
    written = (output.out + output.err + caplog.text).upper()
    for private in ("PRIVATE", "GOOD", fingerprint("GOOD").upper(), "TEST-1", "BPM", "2026-01-0", "NO WORKOUT", "JAN"):
        assert private not in written


def test_starting_leaves_the_log_setup_alone(store, ssm, tmp_path, keep_running, monkeypatch):
    monkeypatch.setattr(logging.getLogger(), "handlers", [])  # with a handler there, the SDK would change nothing
    keep_running(start_server(store, ssm, tmp_path))
    assert logging.getLogger().handlers == []


def test_the_entry_starts_from_the_environment(monkeypatch, store, keep_running):
    monkeypatch.setenv("BUCKET", "omni-pilot-data")
    monkeypatch.setenv("MCP_HOSTNAME", HOST)
    clients = Mock(wraps=boto3.client)
    monkeypatch.setattr(boto3, "client", clients)
    handler = runpy.run_module("omni_pilot_cloud.server.handler")["handler"]
    assert send(keep_running(handler), token=None)["statusCode"] == 401
    limits = {made.args[0]: made.kwargs["config"] for made in clients.call_args_list}
    assert {name: (limit.connect_timeout, limit.read_timeout) for name, limit in limits.items()} == {
        "s3": (2, 10), "ssm": (2, 3),
    }
    assert [limit.retries["total_max_attempts"] for limit in limits.values()] == [2, 2]
