"""The MCP server over HTTP, with requests as API Gateway sends them, in both protocol versions."""
import asyncio
import base64
import contextvars
import gc
import io
import json
import logging
import runpy
import urllib.error
from datetime import UTC, datetime
from unittest.mock import Mock

import boto3
import pytest
from mcp.server import MCPServer
from mcp.types import METHOD_NOT_FOUND

from omni_pilot_cloud import INDEX_KEY, MICRONUTRIENTS_SETTING
from omni_pilot_cloud.server import get_micronutrients as get_micronutrients_module
from omni_pilot_cloud.server import get_workout as get_workout_module
from omni_pilot_cloud.server import tools
from omni_pilot_cloud.server.app import _token, start
from omni_pilot_cloud.server.login import OAuthVerifier
from tests_cloud.helpers import (
    TestOAuth,
    archive,
    call,
    export_file,
    food,
    food_files,
    gateway_event,
    index_file_of,
    lift,
    quick_day,
    s3_error,
    sample_past,
    sample_run,
    sample_week,
    strength_set,
    trainings,
)

HOST = "mcp.example.com"
OAUTH = TestOAuth()
GOOD = OAUTH.token()
CLIENT = OAUTH.CLIENT_ID
METADATA_URL = f"https://{HOST}/.well-known/oauth-protected-resource/mcp"
VERSIONS = ["2025-11-25", "2026-07-28"]
CRASHED = "Something went wrong on the server."
LIBRARIES = ("mcp", "mangum", "opentelemetry", "asyncio")
LIST_TOOLS = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
LAST_WORKOUT = {
    "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "get_workout", "arguments": {}},
}


@pytest.fixture(params=VERSIONS)
def version(request):
    return request.param


def start_server(store, folder, *, verifier=None, **options):
    return start(store, verifier or OAUTH.verifier(), HOST, folder=folder,
                 now=lambda: datetime(2026, 1, 6, 23, 30, tzinfo=UTC), **options)


@pytest.fixture
def app(store, tmp_path, keep_running):
    """A running server with a week of runs. The client `CLIENT` has the token `GOOD`."""
    store.put(INDEX_KEY, index_file_of(tmp_path, sample_run(), *sample_past(3)))
    return keep_running(start_server(store, tmp_path / "server"))


@pytest.fixture
def switched_on(app, store, tmp_path, keep_running):
    """The same server with get_micronutrients, and a day of food in the index."""
    export = export_file(foods=[food("2026-01-05", "PRIVATE-FOOD", grams=100), food("2026-01-05", "PRIVATE-CAKE")])
    files = food_files({"PRIVATE-FOOD": {"nutrients": {"vitamin_c_mg": 55}}})
    store.put(INDEX_KEY, index_file_of(tmp_path, sample_run(), *sample_past(3), export, food=files))
    return keep_running(start_server(store, tmp_path / "switched-on", micronutrients=True))


@pytest.fixture
def s3_calls(store):
    calls = []
    store._client.meta.events.register("before-call.s3", lambda model, **kwargs: calls.append(model.name))
    return calls


@pytest.fixture
def log(capsys):
    """Return the lines logged since the last call."""
    return lambda: [json.loads(line) for line in capsys.readouterr().out.splitlines()]


@pytest.fixture
def log_of_everything(capsys):
    """Like `log`, and make sure that nothing else is logged and that the lines hold nothing private.

    The handler stands for Lambda's. pytest's `caplog` also takes what never gets to that one.
    """
    others = io.StringIO()
    handler = logging.StreamHandler(others)
    logging.getLogger().addHandler(handler)

    def lines():
        output = capsys.readouterr()
        assert (others.getvalue(), output.err) == ("", "")
        assert "PRIVATE" not in output.out
        return [json.loads(line) for line in output.out.splitlines()]

    yield lines
    logging.getLogger().removeHandler(handler)


def assert_crashed(answer, log):
    """Our own 500, and one line that says so. Returns the line."""
    assert (answer["statusCode"], json.loads(answer["body"])) == (500, {"error": CRASHED})
    [line] = log()
    assert (line["outcome"], line["status"], line["bytes"]) == ("crashed", 500, len(answer["body"]))
    assert "error" in line and "at" in line and isinstance(line["duration_ms"], int)
    return line


def ask(app, tool, arguments, version):
    """Call a tool with a good token. Returns if the answer is an error, and its text."""
    status, body = call(app, tool, arguments, token=GOOD, version=version)
    assert status == 200
    [content] = body["result"]["content"]
    return body["result"]["isError"], content["text"]


def send(app, body=LIST_TOOLS, *, token=GOOD, version="2025-11-25", authorization=None, **options):
    """Send any request. `authorization` is the whole header."""
    event = gateway_event(body, token=token, version=version, **options)
    if authorization is not None:
        event["headers"]["authorization"] = authorization
    return app(event, None)


def crash(monkeypatch, error):
    """Let the next query of get_workout fail."""
    monkeypatch.setattr(get_workout_module, "newest", Mock(side_effect=error))


def test_answers_a_tool_call_once(app, version):
    status, body = call(app, "get_workout", {}, token=GOOD, version=version)
    assert status == 200
    result = body["result"]
    assert result["isError"] is False
    assert "structuredContent" not in result
    [content] = result["content"]
    assert content["type"] == "text"
    assert content["text"].startswith("Running (2 steps), Mon 5 Jan 2026, 07:00 to 07:41\nID: TEST-1")
    assert content["text"].endswith("Data has arrived up to: workouts Mon 5 Jan 2026, no nutrition data yet, "
                                    "no strength sessions yet.")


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


def test_get_nutrition_answers(app, store, tmp_path, version):
    store.put(INDEX_KEY, index_file_of(tmp_path, sample_run(), sample_week()))
    is_error, text = ask(app, "get_nutrition", {"start_date": "2025-12-30", "end_date": "2026-01-04"}, version)
    assert not is_error and text.startswith("Nutrition from Tue 30 Dec 2025 to Sun 4 Jan 2026, by day.")
    is_error, text = ask(app, "get_nutrition", {"group_by": "week"}, version)  # Wed 7 Jan has begun in Berlin
    assert not is_error and "Mon 5 Jan 2026 (so far) | 0 of 3" in text
    is_error, text = ask(app, "get_nutrition", {"group_by": "year"}, version)
    assert is_error and text.startswith("group_by") and all(name in text for name in ("day", "week", "month"))


def test_list_meals_answers(app, store, tmp_path, version):
    store.put(INDEX_KEY, index_file_of(tmp_path, sample_run(), sample_week()))
    is_error, text = ask(app, "list_meals", {}, version)
    assert not is_error and text.startswith("Sun 4 Jan 2026, partly logged\n") and "Test Lasagne" in text
    is_error, text = ask(app, "list_meals", {"start_date": "2026-01-01"}, version)
    assert is_error and text.startswith("Thu 1 Jan 2026: no food logged\n")


def test_get_fitness_trend_answers(app, store, tmp_path, version):
    store.put(INDEX_KEY, index_file_of(tmp_path, sample_run(athlete={"vo2Max": 41.2}), sample_week()))
    is_error, text = ask(app, "get_fitness_trend", {}, version)
    assert not is_error and text.startswith("Fitness trend from Mon 29 Dec 2025 to Wed 7 Jan 2026, averages by week\n")
    is_error, text = ask(app, "get_fitness_trend", {"metrics": ["vo2max"], "group_by": "month"}, version)
    assert not is_error and "Jan 2026 (so far) | 41.2" in text
    for wrong in ({"metrics": ["SECRET"]}, {"group_by": "day"}):
        is_error, text = ask(app, "get_fitness_trend", wrong, version)
        assert is_error and text.startswith(next(iter(wrong))) and "SECRET" not in text
        assert all(name in text for name in (("vo2max", "trend_weight") if "metrics" in wrong else ("week", "month")))


def test_the_strength_tools_answer(app, store, tmp_path, version):
    documents = trainings({"2025-11-01": [("Test Row", 20, 10, 2)], "2026-01-04": [("Test Row", 22.5, 9, 2)]})
    store.put(INDEX_KEY, index_file_of(tmp_path, *documents))
    is_error, text = ask(app, "get_strength_progress", {}, version)
    assert not is_error and "+2.5 kg, −1 rep, e1RM +2.8 kg (+10%)" in text
    is_error, text = ask(app, "get_exercise_history", {"exercise": "test row", "start_date": "2026-01-01"}, version)
    assert not is_error and text.startswith("Test Row, 1 session on Sun 4 Jan 2026.")
    is_error, text = ask(app, "get_exercise_history", {"exercise": "row"}, version)
    assert is_error and text.startswith('No exercise is called "row". Closest: Test Row')
    is_error, text = ask(app, "get_exercise_history", {}, version)
    assert is_error and text.startswith("exercise: ")
    is_error, text = ask(app, "get_training_summary", {}, version)
    assert not is_error and "Mon 5 Jan 2026 (so far) | 0 " in text and "Strength training 1" in text
    is_error, text = ask(app, "get_training_summary", {"group_by": "day"}, version)
    assert is_error and text.startswith("group_by") and "week" in text and "month" in text


def test_lists_nine_read_only_tools(app, version):
    answer = send(app, version=version)
    assert answer["statusCode"] == 200
    tools = {tool["name"]: tool for tool in json.loads(answer["body"])["result"]["tools"]}
    assert {name: list(tool["inputSchema"]["properties"]) for name, tool in tools.items()} == {
        "get_workout": ["workout_id", "date", "type"],
        "list_workouts": ["start_date", "end_date", "type", "cursor"],
        "get_workout_series": ["workout_id", "metrics", "start_minute", "end_minute"],
        "get_nutrition": ["start_date", "end_date", "group_by"],
        "list_meals": ["start_date", "end_date"],
        "get_fitness_trend": ["metrics", "start_date", "end_date", "group_by"],
        "get_strength_progress": ["start_date", "end_date"],
        "get_exercise_history": ["exercise", "start_date", "end_date"],
        "get_training_summary": ["start_date", "end_date", "group_by"],
    }
    assert {name: tool["inputSchema"].get("required", []) for name, tool in tools.items()} == {
        "get_workout": [], "list_workouts": [], "get_workout_series": ["workout_id"], "get_nutrition": [],
        "list_meals": [], "get_fitness_trend": [], "get_strength_progress": [], "get_exercise_history": ["exercise"],
        "get_training_summary": [],
    }
    for tool in tools.values():
        assert tool["annotations"] == {
            "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False,
        }
        assert "outputSchema" not in tool
        for parameter in tool["inputSchema"]["properties"]:
            assert parameter in tool["description"]


def tools_of(app, version="2025-11-25") -> dict[str, dict]:
    return {tool["name"]: tool for tool in json.loads(send(app, version=version)["body"])["result"]["tools"]}


def instructions_of(app) -> str:
    params = {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}
    answer = send(app, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": params})
    return json.loads(answer["body"])["result"]["instructions"]


def test_the_switch_adds_one_tool_and_changes_no_other(app, switched_on, version):
    before, after = tools_of(app, version), tools_of(switched_on, version)
    assert "get_micronutrients" not in before
    added = after.pop("get_micronutrients")
    assert (len(before), after) == (9, before)
    assert list(added["inputSchema"]["properties"]) == ["nutrients", "start_date", "end_date"]
    assert "outputSchema" not in added
    assert "required" not in added["inputSchema"]
    assert added["annotations"] == before["get_nutrition"]["annotations"]
    description = " ".join(added["description"].split())
    for part in (
        "What the user gets too little or too much of: all vitamins, minerals, omega-3 fats, fiber and amino acids per "
        "day, from food and supplements, each compared with the user's own target and limit.",
        "It also says what is missing from the figures: days that weren't fully logged and foods that couldn't be "
        "counted.",
        'Leave the dates out for "What am I low in?" and "Do I get enough …?", also with "today": one day says little, '
        "so each nutrient is averaged over its own number of fully logged days up to today.",
        'Pass dates only for the amount on certain days, such as "How much … did I eat today?": then the answer covers '
        "exactly those days, and a nutrient has a status only when there are enough of them.",
        "To compare two periods, call it once for each.",
        "When the user asks for the overview, show every row.",
        'The status is about intake: "below target" shows no deficiency.',
        "Past days count with the supplements the user takes today.",
        "Without parameters: all nutrients, up to today.",
        "Only start_date: exactly the days from then to today.",
        "Only end_date: as without dates, but up to that day.",
        "Both days belong to the period.",
        'nutrients: a list of names, such as ["Vitamin B12", "Iron"]. Each comes with the 3 foods it mostly comes '
        "from. Case and spaces don't matter.",
        "start_date, end_date: days in the form 2026-01-05.",
    ):
        assert part in description


def test_the_instructions_change_only_with_the_switch(app, switched_on):
    before, after = instructions_of(app), instructions_of(switched_on)
    assert before == tools.INSTRUCTIONS
    assert "micronutrients" not in before and "vitamins" not in before
    changed = [(old, new) for old, new in zip(before.splitlines(), after.splitlines(), strict=True) if old != new]
    [(_, first), (verdict, exception)] = changed
    assert after.splitlines()[0] == first
    for part in ("vitamins", "minerals", "omega-3 fats", "fiber", "amino acids", "Read-only."):
        assert part in first
    assert verdict == "Answers hold figures without a verdict on them."
    assert exception == (
        "Answers hold figures without a verdict on them. Only get_micronutrients compares them with the user's own "
        'targets and limits. Its status is about intake: "below target" shows no deficiency.')


def test_get_micronutrients_answers_only_when_switched_on(app, switched_on, version):
    assert ask(app, "get_micronutrients", {}, version) == (True, "Unknown tool.")
    is_error, text = ask(switched_on, "get_micronutrients", {}, version)
    assert not is_error  # up to today, which has begun in Berlin
    assert text.startswith("35 nutrients from food and supplements, per day, up to Wed 7 Jan 2026.\n")
    assert "PRIVATE-CAKE (not translated)" in text


def test_an_unknown_parameter_of_get_micronutrients(switched_on, version):
    assert ask(switched_on, "get_micronutrients", {"x": 1}, version) == (
        True, "get_micronutrients has no parameter 'x'. It has: nutrients, start_date, end_date.")
    assert not ask(switched_on, "get_micronutrients", {"x": ""}, version)[0]


def test_get_micronutrients_for_single_nutrients(switched_on, version):
    is_error, text = ask(switched_on, "get_micronutrients", {"nutrients": ["iron"]}, version)
    assert not is_error and text.startswith("1 nutrient from food and supplements, ")
    [_, _, _, row] = text.split("\n\n")[0].splitlines()
    assert row.startswith("Iron ")
    is_error, text = ask(switched_on, "get_micronutrients", {"nutrients": "iron"}, version)
    assert is_error and text.startswith("nutrients")


def test_get_micronutrients_for_certain_days(switched_on, version):
    def title(**arguments) -> str:
        is_error, text = ask(switched_on, "get_micronutrients", arguments, version)
        assert not is_error
        return text.splitlines()[0]

    day = "2026-01-05"  # the only one with food
    assert title(start_date=day) == ("35 nutrients from food and supplements, per day, average of 1 fully logged day "
                                     "from Mon 5 Jan 2026 to Wed 7 Jan 2026.")
    assert title(end_date=day) == "35 nutrients from food and supplements, per day, up to Mon 5 Jan 2026."
    assert title(nutrients=["vitamin c"], start_date=day, end_date=day) == (
        "1 nutrient from food and supplements, per day, on Mon 5 Jan 2026.")
    assert ask(switched_on, "get_micronutrients", {"start_date": "today"}, version) == (
        True, "start_date has to be a day in the form 2026-01-05.")


def test_an_unknown_nutrient_is_not_logged(switched_on, log_of_everything, version):
    is_error, text = ask(switched_on, "get_micronutrients", {"nutrients": ["PRIVATE"]}, version)
    assert is_error and text.startswith('There is no nutrient "PRIVATE". There are: ')
    [line] = log_of_everything()  # which looks for PRIVATE
    assert (line["outcome"], line["reason"]) == ("error", "unknown_nutrient")


def test_get_micronutrients_logs_no_food(switched_on, log_of_everything, version):
    assert not ask(switched_on, "get_micronutrients", {}, version)[0]
    assert ask(switched_on, "get_micronutrients", {"PRIVATE": "PRIVATE"}, version)[0]
    answered, refused = log_of_everything()  # which looks for PRIVATE
    assert (answered["tool"], answered["outcome"]) == ("get_micronutrients", "answered")
    assert (refused["tool"], refused["outcome"]) == ("get_micronutrients", "error")


def test_a_crash_in_get_micronutrients_names_no_food(switched_on, log_of_everything, monkeypatch, version):
    crashing = Mock(side_effect=ValueError("PRIVATE-FOOD 55.5 mg"))
    monkeypatch.setattr(get_micronutrients_module, "analyze_periods", crashing)
    assert ask(switched_on, "get_micronutrients", {}, version) == (True, CRASHED)
    [line] = log_of_everything()  # which looks for PRIVATE
    assert (line["tool"], line["outcome"], line["error"]) == ("get_micronutrients", "crashed", "ValueError")
    assert any(place.startswith("get_micronutrients.py:") for place in line["at"])
    assert "55.5" not in json.dumps(line)


def test_get_micronutrients_without_figures_or_a_current_index(switched_on, store, tmp_path, log, version):
    store.put(INDEX_KEY, index_file_of(tmp_path, sample_run()))
    is_error, text = ask(switched_on, "get_micronutrients", {}, version)
    assert is_error and text.startswith("There is no nutrition data in the Health Index yet.\nData has arrived up to: ")
    store.put(INDEX_KEY, b"made for other tables")
    is_error, text = ask(switched_on, "get_micronutrients", {}, version)
    assert is_error and "make rebuild-index" in text
    assert [line["reason"] for line in log()] == ["no_data", "outdated"]


def test_says_that_start_minute_is_the_start_of_a_step(app):
    tools = {tool["name"]: tool for tool in json.loads(send(app)["body"])["result"]["tools"]}
    assert "Start" in tools["get_workout_series"]["description"].partition("start_minute, end_minute:")[2]


def test_says_that_strength_workouts_have_sets(app):
    tools = {tool["name"]: tool for tool in json.loads(send(app)["body"])["result"]["tools"]}
    assert "every set with load, reps and RIR" in " ".join(tools["get_workout"]["description"].split())
    assert "why its sets are missing" in " ".join(tools["list_workouts"]["description"].split())


def test_says_how_to_read_the_answers(app):
    params = {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}
    answer = send(app, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": params})
    instructions = json.loads(answer["body"])["result"]["instructions"]
    for part in ("Read-only", "Zone 3+ Time", "h:min:s", "not recorded", "MacroFactor", "no food logged",
                 "no data", "partly logged", "up to which day workouts, nutrition and strength sessions have arrived",
                 "keep every row that has a figure", "Working Sets", "e1RM", "Share a new export", "by their exercises",
                 "sets, load, reps, RIR", 'starts with "Open problem"', "still answer the question"):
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


MISSING_CHALLENGE = f'Bearer resource_metadata="{METADATA_URL}", scope="mcp:read"'
INVALID_CHALLENGE = f'Bearer error="invalid_token", resource_metadata="{METADATA_URL}", scope="mcp:read"'
SCOPE_CHALLENGE = f'Bearer error="insufficient_scope", scope="mcp:read", resource_metadata="{METADATA_URL}"'


@pytest.mark.parametrize(("header", "status", "reason", "challenge"), [
    (None, 401, "missing", MISSING_CHALLENGE),
    ("Bearer", 401, "missing", MISSING_CHALLENGE),
    ("Bearer  ", 401, "missing", MISSING_CHALLENGE),
    ("Basic x", 401, "missing", MISSING_CHALLENGE),
    (GOOD, 401, "missing", MISSING_CHALLENGE),
    ("Bearer wrong", 401, "invalid", INVALID_CHALLENGE),
    (f"Bearer {GOOD},Bearer {GOOD}", 401, "invalid", INVALID_CHALLENGE),
    (f"Bearer {OAUTH.token(iss='https://other.example.com/')}", 401, "invalid", INVALID_CHALLENGE),
    (f"Bearer {TestOAuth().token()}", 401, "invalid", INVALID_CHALLENGE),
    (f"Bearer {OAUTH.token(exp_offset=-60)}", 401, "expired", INVALID_CHALLENGE),
    (f"Bearer {OAUTH.token(sub='auth0|other')}", 403, "wrong_user", None),
    (f"Bearer {OAUTH.token(scope='openid')}", 403, "missing_scope", SCOPE_CHALLENGE),
    (f"Bearer {GOOD}", 200, None, None),
    (f"bearer {GOOD}", 200, None, None),
])
def test_login(app, s3_calls, log, header, status, reason, challenge):
    s3_calls.clear()
    answer = send(app, LAST_WORKOUT, token=None, authorization=header)
    assert answer["statusCode"] == status
    [line] = log()
    assert line.get("reason") == reason
    if status in (401, 403):
        if challenge is None:
            assert "www-authenticate" not in answer["headers"]
        else:
            assert answer["headers"]["www-authenticate"] == challenge
        expected_error = {
            "missing": "Authentication required.",
            "invalid": "Invalid token.",
            "expired": "Token expired.",
            "wrong_user": "Forbidden.",
            "missing_scope": "Missing required scope: mcp:read.",
        }[reason]
        assert json.loads(answer["body"]) == {"error": expected_error}
        assert line["outcome"] == "refused"
        assert s3_calls == []
        # The MCP code would answer 421 and 405, and the challenge URL stays on HOST even with another Host header.
        wrong_host = send(app, token=None, authorization=header, host="other.example.com")
        assert wrong_host["statusCode"] == status
        if challenge is not None:
            assert wrong_host["headers"]["www-authenticate"] == challenge
        assert send(app, None, token=None, authorization=header, method="GET")["statusCode"] == status
    else:
        assert line["client"] == CLIENT
        assert s3_calls != []


@pytest.mark.parametrize("path", [
    "/.well-known/oauth-protected-resource",
    "/.well-known/oauth-protected-resource/mcp",
])
def test_protected_resource_metadata(app, s3_calls, log, path):
    s3_calls.clear()
    answer = send(app, None, token=None, host="other.example.com", method="GET", path=path)
    assert answer["statusCode"] == 200
    assert json.loads(answer["body"]) == {
        "resource": f"https://{HOST}/mcp",
        "authorization_servers": [OAUTH.ISSUER],
        "scopes_supported": ["mcp:read"],
        "bearer_methods_supported": ["header"],
    }
    headers = answer["headers"]
    assert headers["cache-control"] == "public, max-age=3600"
    assert headers["access-control-allow-origin"] == "*"
    assert headers["access-control-allow-methods"] == "GET, OPTIONS"
    assert headers["access-control-allow-headers"] == "MCP-Protocol-Version"
    assert s3_calls == []
    [line] = log()
    assert (line["endpoint"], line["outcome"], line["status"]) == ("metadata", "answered", 200)
    assert "client" not in line and "method" not in line and "tool" not in line

    preflight = send(app, None, token=None, method="OPTIONS", path=path)
    assert preflight["statusCode"] == 204
    assert preflight.get("body", "") == ""
    assert preflight["headers"]["access-control-allow-origin"] == "*"
    assert preflight["headers"]["access-control-allow-methods"] == "GET, OPTIONS"
    assert preflight["headers"]["access-control-allow-headers"] == "MCP-Protocol-Version"
    [line] = log()
    assert (line["endpoint"], line["outcome"], line["status"], line["bytes"]) == ("metadata", "answered", 204, 0)
    assert "client" not in line and "method" not in line and "tool" not in line

    posted = send(app, LIST_TOOLS, token=None, method="POST", path=path)
    assert posted["statusCode"] == 405
    assert posted["headers"]["allow"] == "GET, OPTIONS"
    assert list(json.loads(posted["body"])) == ["error"]
    [line] = log()
    assert (line["endpoint"], line["outcome"], line["status"]) == ("metadata", "rejected", 405)
    assert "client" not in line and "method" not in line and "tool" not in line


def test_the_token_comes_from_exactly_one_header():
    good, other = (b"authorization", b"Bearer GOOD"), (b"authorization", b"Bearer OTHER")
    assert _token({"headers": [good]}) == "GOOD"
    assert _token({"headers": [good, other]}) is None  # API Gateway joins them, but nobody promises that


def test_login_unavailable_is_a_503(store, tmp_path, keep_running, s3_calls, log_of_everything):
    verifier = OAUTH.verifier(fetch=Mock(side_effect=urllib.error.URLError("PRIVATE-URL")))
    unavailable = keep_running(start_server(store, tmp_path / "unavailable", verifier=verifier))
    s3_calls.clear()
    answer = send(unavailable, LAST_WORKOUT)
    assert answer["statusCode"] == 503
    assert "www-authenticate" not in answer["headers"]
    assert json.loads(answer["body"]) == {"error": "The login keys can't be checked right now. Try again."}
    assert s3_calls == []
    [line] = log_of_everything()  # also checks PRIVATE is absent
    assert (line["outcome"], line["error"]) == ("unavailable", "URLError")
    assert any(place.startswith("login.py:") for place in line["at"])


def test_an_error_outside_of_a_tool_is_a_500(app, log_of_everything, monkeypatch):
    monkeypatch.setattr(OAuthVerifier, "verify", Mock(side_effect=ValueError("PRIVATE 150")))
    line = assert_crashed(send(app, LAST_WORKOUT), log_of_everything)
    assert line["error"] == "ValueError"
    assert any(place.startswith("app.py:") for place in line["at"])


@pytest.mark.parametrize("change", [
    {"headers": {"host": HOST, "x-forwarded-port": "PRIVATE"}}, {"headers": {"host": f"{HOST}:PRIVATE"}},
    {"headers": None}, {"body": "\ud800"}, {"body": "PRIVATE", "isBase64Encoded": True},
])
def test_an_unreadable_request_is_a_500(app, log_of_everything, change):
    event = {**gateway_event(LIST_TOOLS, token=None, version="2025-11-25"), **change}
    assert_crashed(app(event, None), log_of_everything)


FROM_CLOUDFRONT = {"uri": "/PRIVATE", "method": "GET", "querystring": "", "headers": {}, "clientIp": "192.0.2.1"}


@pytest.mark.parametrize("event", [
    {}, {"command": "PRIVATE"}, None, {"Records": [{"cf": {"request": FROM_CLOUDFRONT}}]},
])
def test_an_event_of_another_kind_is_a_500(app, log_of_everything, event):
    assert_crashed(app(event, None), log_of_everything)


def test_an_error_inside_the_mcp_library_is_a_500(app, log_of_everything, monkeypatch, version):
    monkeypatch.setattr(MCPServer, "list_tools", Mock(side_effect=ValueError("PRIVATE 150 bpm")))
    line = assert_crashed(send(app, version=version), log_of_everything)
    assert (line["client"], line["method"], line["error"]) == (CLIENT, "tools/list", "ValueError")


def test_an_answer_that_cannot_be_sent_is_a_500(app, log_of_everything, monkeypatch):
    monkeypatch.setattr(tools, "workout_answer", Mock(return_value="PRIVATE \ud800"))  # no text in UTF-8
    line = assert_crashed(send(app, LAST_WORKOUT), log_of_everything)
    assert (line["client"], line["tool"]) == (CLIENT, "get_workout")


@pytest.mark.parametrize("body", ["PRIVATE", "[]"])
def test_a_wrong_request_that_the_library_logs_with_an_error_is_no_crash(app, log_of_everything, caplog, body):
    caplog.set_level(logging.DEBUG, "mcp")
    assert send(app, body)["statusCode"] == 400
    assert any(record.exc_info for record in caplog.records)
    [line] = log_of_everything()
    assert line["outcome"] == "rejected" and "error" not in line


@pytest.mark.parametrize("library", LIBRARIES)
def test_an_error_outside_of_a_request_has_its_own_line(app, log_of_everything, library):
    def log_an_error():
        logging.getLogger(f"{library}.part").error("PRIVATE", exc_info=ValueError("PRIVATE"))

    contextvars.Context().run(log_an_error)  # no request so far
    assert send(app)["statusCode"] == 200
    log_an_error()  # left over from the request before, whose line is written
    first, request, second = log_of_everything()
    assert first == second == {"error": "ValueError", "at": []}
    assert request["outcome"] == "answered" and "error" not in request


@pytest.mark.parametrize("meta", [
    {"baggage": "PRIVATE x"}, {"baggage": [["PRIVATE"]]},
    {"traceparent": f"00-{'a' * 32}-{'b' * 16}-01", "tracestate": "PRIVATE x"},
    {"traceparent": f"00-{'a' * 32}-{'b' * 16}-01", "tracestate": [["PRIVATE"]]},
])
def test_trace_data_of_a_client_is_not_read(app, log_of_everything, version, meta):
    """The MCP library hands it to OpenTelemetry, which logs what it can't parse, or fails."""
    event = gateway_event(LIST_TOOLS, token=GOOD, version=version)
    message = json.loads(event["body"])
    message["params"]["_meta"] = {**message["params"].get("_meta", {}), **meta}
    event["body"] = json.dumps(message)
    answer = app(event, None)
    assert answer["statusCode"] == 200 and "result" in json.loads(answer["body"])
    [line] = log_of_everything()
    assert line["outcome"] == "answered" and "error" not in line


def test_wrong_host_and_get(app, version):
    assert send(app, version=version, host="other.example.com")["statusCode"] == 421
    assert send(app, None, version=version, method="GET")["statusCode"] == 405


def test_many_requests_to_one_instance(app, version):
    gc.collect()  # would clean up the running MCP server if nothing referred to it
    assert [send(app, LAST_WORKOUT, version=version)["statusCode"] for _ in range(5)] == [200] * 5


def test_a_subscription_is_refused_at_once(app, version):
    """Otherwise the request stays open until Lambda's 30 seconds are over. Here it ends with a 500 after 5."""
    limit = asyncio.get_event_loop().call_later(5, asyncio.get_event_loop().stop)
    listen = {"jsonrpc": "2.0", "id": 1, "method": "subscriptions/listen", "params": {"notifications": {}}}
    answer = send(app, listen, version=version)
    limit.cancel()
    assert answer["statusCode"] < 500
    assert json.loads(answer["body"])["error"]["code"] == METHOD_NOT_FOUND


def test_two_servers_in_one_process(app, store, tmp_path, keep_running, version):
    other = keep_running(start_server(store, tmp_path / "other"))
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

    answered = {"client": CLIENT, "tool": "get_workout", "outcome": "answered"}
    error = {**answered, "outcome": "error"}
    answered_list = {"client": CLIENT, "method": "tools/list", "outcome": "answered"}
    rejected = {**answered_list, "outcome": "rejected"}
    assert line_of(LAST_WORKOUT) == answered
    assert line_of(LIST_TOOLS) == answered_list
    assert line_of(tool_call("get_workout", date="2026-01-04")) == error
    assert line_of(tool_call("get_workout", day="2026-01-05")) == error
    assert line_of(tool_call("get_workout", date=5)) == error
    # The index has no nutrition, no such figures and no strength data.
    for tool in ("get_nutrition", "list_meals", "get_fitness_trend", "get_strength_progress"):
        assert line_of(tool_call(tool, start_date="2026-01-04")) == {**error, "tool": tool}
    assert line_of(tool_call("get_exercise_history", exercise="SECRET")) == {**error, "tool": "get_exercise_history"}
    assert line_of(tool_call("get_training_summary")) == {**answered, "tool": "get_training_summary"}
    assert line_of(tool_call("drop_workout")) == {**error, "tool": "unknown"}
    assert line_of(LIST_TOOLS, host="other.example.com") == rejected
    assert line_of(None, method="GET") == {**rejected, "method": "unknown"}
    assert line_of("not JSON") == {**rejected, "method": "unknown"}
    assert line_of('{"a":' * 1_000_000) == {**rejected, "method": "unknown"}  # too deep for Python's JSON parser
    assert line_of("[]") == {**rejected, "method": "unknown"}
    wrong_call = {**rejected, "method": "tools/call"}
    assert line_of({**LAST_WORKOUT, "params": {"arguments": {}}}) == wrong_call
    assert line_of({**LAST_WORKOUT, "params": {"name": "get_workout", "arguments": ["date"]}}) == wrong_call
    assert line_of({**LAST_WORKOUT, "params": {"name": "get_workout", "requestState": "x"}}) == wrong_call
    assert line_of({**LIST_TOOLS, "method": "tools/drop"}) == {**rejected, "method": "tools/drop"}
    initialized = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    assert line_of(initialized) == {**answered_list, "method": "notifications/initialized"}
    assert line_of(LIST_TOOLS, token=None) == {"outcome": "refused", "reason": "missing"}
    assert line_of(LIST_TOOLS, token="wrong") == {"outcome": "refused", "reason": "invalid"}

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


def test_the_method_is_read_from_a_body_in_base64(app, log):
    event = gateway_event(LIST_TOOLS, token=GOOD, version="2025-11-25")
    event.update(body=base64.b64encode(event["body"].encode()).decode(), isBase64Encoded=True)
    assert app(event, None)["statusCode"] == 200
    [line] = log()
    assert (line["method"], line["outcome"]) == ("tools/list", "answered")


def test_logs_hold_nothing_private(app, store, tmp_path, log_of_everything, monkeypatch, version):
    export = export_file([quick_day("2026-01-03", 2000, trend=77.7)], [food("2026-01-03", "PRIVATE-FOOD", 2000)], [
        strength_set("2026-01-02", "PRIVATE-LIFT", 43.25, 9, workout="PRIVATE-PROGRAM (PRIVATE-NAME)")])
    lifted = lift("LIFT", "2026-01-02T09:00:00+01:00")
    store.put(INDEX_KEY, index_file_of(tmp_path, sample_run(), *sample_past(3), lifted, export))
    for tool, figure in (("get_nutrition", "2000"), ("list_meals", "PRIVATE-FOOD"), ("get_fitness_trend", "77.7 kg")):
        is_error, text = ask(app, tool, {"end_date": "2026-01-03"}, version)
        assert not is_error and figure in text
        assert ask(app, tool, {"start_date": "PRIVATE-DATE"}, version)[0]
    for tool, arguments in (("get_strength_progress", {}), ("get_exercise_history", {"exercise": "PRIVATE-LIFT"}),
                            ("get_training_summary", {"end_date": "2026-01-03"})):
        is_error, text = ask(app, tool, arguments, version)
        assert not is_error and ("PRIVATE-LIFT" in text or "PRIVATE-NAME" in text or "Strength training 1" in text)
        assert ask(app, tool, {**arguments, "start_date": "PRIVATE-DATE"}, version)[0]
    is_error, text = ask(app, "get_exercise_history", {"exercise": "SECRET"}, version)
    assert is_error and "SECRET" in text and "PRIVATE-LIFT" in text
    is_error, text = ask(app, "get_workout", {"workout_id": "TEST-1"}, version)
    assert not is_error and "150 bpm" in text
    assert ask(app, "get_workout", {"date": "2026-01-04"}, version)[0]
    assert ask(app, "get_workout", {"workout_id": "PRIVATE-ID"}, version)[0]
    assert ask(app, "get_workout", {"PRIVATE-NAME": "PRIVATE-VALUE"}, version)[0]
    assert ask(app, "get_workout_series", {"workout_id": "TEST-1", "metrics": ["PRIVATE-METRIC"]}, version)[0]
    assert ask(app, "PRIVATE-TOOL", {}, version)[0]
    assert send(app, token="PRIVATE-TOKEN", version=version)["statusCode"] == 401
    assert send(app, token=OAUTH.token(sub="auth0|PRIVATE-SUB"), version=version)["statusCode"] == 403
    metadata = send(app, None, token=None, method="GET", path="/.well-known/oauth-protected-resource/mcp")
    assert metadata["statusCode"] == 200
    assert send(app, {**LIST_TOOLS, "method": "PRIVATE METHOD"}, version=version)["statusCode"] in (200, 404)
    assert send(app, "PRIVATE BODY", version=version)["statusCode"] == 400
    assert send(app, host="PRIVATE-HOST", version=version)["statusCode"] == 421
    event = gateway_event(LIST_TOOLS, token=GOOD, version=version)
    event["headers"]["origin"] = "https://PRIVATE-ORIGIN"
    assert app(event, None)["statusCode"] == 403
    state = {**LAST_WORKOUT, "params": {"name": "get_workout", "requestState": "PRIVATE-STATE"}}
    assert send(app, state, version=version)["statusCode"] == 200
    cancelled = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": ["PRIVATE"]}}
    assert send(app, cancelled, version=version)["statusCode"] == 202
    crash(monkeypatch, ValueError("PRIVATE 150"))
    assert ask(app, "get_workout", {}, version) == (True, CRASHED)

    lines = log_of_everything()
    assert len(lines) == 29
    written = json.dumps(lines).upper()
    for private in ("PRIVATE", GOOD.upper(), OAUTH.SUBJECT.upper(), OAUTH.ISSUER.upper(), "TEST-1", "BPM",
                    "2026-01-0", "NO WORKOUT", "JAN", "2000", "77.7", "43.25", "SECRET"):
        assert private not in written


def test_starting_leaves_the_log_setup_alone(store, tmp_path, keep_running, monkeypatch):
    monkeypatch.setattr(logging.getLogger(), "handlers", [])  # with a handler there, the SDK would change nothing
    keep_running(start_server(store, tmp_path))
    assert logging.getLogger().handlers == []


@pytest.mark.parametrize(("value", "switched_on"), [("on", True), ("off", False), ("ON", False), (None, False)])
def test_the_switch_comes_from_the_environment(monkeypatch, store, keep_running, value, switched_on):
    monkeypatch.setenv("BUCKET", "omni-pilot-data")
    monkeypatch.setenv("MCP_HOSTNAME", HOST)
    monkeypatch.setenv("OAUTH_ISSUER", OAUTH.ISSUER)
    monkeypatch.setenv("OAUTH_SUBJECT", OAUTH.SUBJECT)
    monkeypatch.delenv(MICRONUTRIENTS_SETTING, raising=False)
    if value is not None:
        monkeypatch.setenv(MICRONUTRIENTS_SETTING, value)
    monkeypatch.setattr("omni_pilot_cloud.server.login.fetch_jwks", lambda _url: OAUTH.jwks())
    handler = keep_running(runpy.run_module("omni_pilot_cloud.server.handler")["handler"])
    assert ("get_micronutrients" in tools_of(handler)) is switched_on


def test_the_entry_starts_from_the_environment(monkeypatch, store, keep_running):
    monkeypatch.setenv("BUCKET", "omni-pilot-data")
    monkeypatch.setenv("MCP_HOSTNAME", HOST)
    monkeypatch.setenv("OAUTH_ISSUER", OAUTH.ISSUER)
    monkeypatch.setenv("OAUTH_SUBJECT", OAUTH.SUBJECT)
    clients = Mock(wraps=boto3.client)
    monkeypatch.setattr(boto3, "client", clients)
    handler = runpy.run_module("omni_pilot_cloud.server.handler")["handler"]
    assert send(keep_running(handler), token=None)["statusCode"] == 401
    limits = {made.args[0]: made.kwargs["config"] for made in clients.call_args_list}
    assert {name: (limit.connect_timeout, limit.read_timeout) for name, limit in limits.items()} == {"s3": (2, 5)}
    assert [limit.retries["total_max_attempts"] for limit in limits.values()] == [2]
