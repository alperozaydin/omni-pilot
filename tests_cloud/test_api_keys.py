"""`make set-api-keys`: what is stored, what is refused, and that no key is ever shown."""
import getpass
import io
import sys
import traceback
import warnings

import pytest
from botocore.exceptions import ClientError, HTTPClientError, ProfileNotFound, ReadTimeoutError

from omni_pilot_cloud import GEMINI_KEY_PARAMETER, USDA_KEY_PARAMETER, api_keys, commands
from omni_pilot_cloud.api_keys import CannotHide, ask_hidden, set_api_keys
from omni_pilot_cloud.food_lookup import Keys, Lookups

USDA, GEMINI = "MADE-UP-USDA", "MADE-UP-GEMINI"


def answers(*given):
    """An `ask` that returns these answers in order, and raises those that are exceptions."""
    left = iter(given)

    def ask(prompt: str) -> str:
        answer = next(left)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    return ask


def stored(ssm) -> dict[str, str]:
    found = ssm.get_parameters(Names=[USDA_KEY_PARAMETER, GEMINI_KEY_PARAMETER], WithDecryption=True)
    assert all(parameter["Type"] == "SecureString" for parameter in found["Parameters"])
    return {parameter["Name"]: parameter["Value"] for parameter in found["Parameters"]}


def printed(capsys) -> str:
    output = capsys.readouterr()
    return output.out + output.err


class FailingSsm:
    """Refuses to store the parameter with this name, and keeps the names of the others."""

    def __init__(self, name: str, error: BaseException):
        self.name, self.error = name, error
        self.stored: list[str] = []

    def put_parameter(self, *, Name, **_):
        if Name == self.name:
            raise self.error
        self.stored.append(Name)


def refused(message: str) -> ClientError:
    return ClientError({"Error": {"Code": "ValidationException", "Message": message}}, "PutParameter")


def test_both_keys_are_stored_and_none_is_printed(ssm, capsys):
    assert set_api_keys(ssm, answers(USDA, GEMINI)) == 0
    assert stored(ssm) == {USDA_KEY_PARAMETER: USDA, GEMINI_KEY_PARAMETER: GEMINI}
    output = printed(capsys)
    assert USDA not in output and GEMINI not in output
    assert "The USDA key is stored." in output and "The Gemini key is stored." in output


def test_an_empty_answer_keeps_the_stored_key(ssm, capsys):
    set_api_keys(ssm, answers(USDA, GEMINI))
    capsys.readouterr()
    assert set_api_keys(ssm, answers("", "MADE-UP-NEW")) == 0
    assert stored(ssm) == {USDA_KEY_PARAMETER: USDA, GEMINI_KEY_PARAMETER: "MADE-UP-NEW"}
    assert "USDA" not in printed(capsys)


def test_two_empty_answers_change_nothing(ssm, capsys):
    assert set_api_keys(ssm, answers("", " \n")) == 0
    assert stored(ssm) == {}
    assert "Nothing was changed" in printed(capsys)


def test_a_line_break_at_the_end_is_dropped(ssm):
    assert set_api_keys(ssm, answers("KEY\n", " KEY\r\n")) == 0
    assert stored(ssm) == {USDA_KEY_PARAMETER: "KEY", GEMINI_KEY_PARAMETER: "KEY"}


@pytest.mark.parametrize("key", ["MADE UP", "MADE\tUP", "MÄDE-UP", "MADE\x1bUP", "MADE\udce4UP"])
def test_a_key_that_cannot_be_right_is_refused(ssm, capsys, key):
    assert set_api_keys(ssm, answers(USDA, key)) == 1
    assert stored(ssm) == {}
    output = printed(capsys)
    assert "Gemini" in output and "Nothing was stored" in output
    assert key not in output and USDA not in output


def test_the_function_can_use_every_key_that_is_stored(ssm):
    set_api_keys(ssm, answers(" !KEY~ ", GEMINI))
    assert Lookups(ssm, "test-model").keys() == Keys("!KEY~", GEMINI)


def test_an_error_of_aws_shows_only_its_code(capsys):
    ssm = FailingSsm(USDA_KEY_PARAMETER, refused(f"Value {USDA} at 'value' failed"))
    assert set_api_keys(ssm, answers(USDA, GEMINI)) == 1
    assert printed(capsys) == "\nStoring the USDA key failed: ValidationException. Nothing was stored.\n"
    assert ssm.stored == []


def test_an_error_of_aws_without_a_code(capsys):
    assert set_api_keys(FailingSsm(USDA_KEY_PARAMETER, ClientError({}, "PutParameter")), answers(USDA, "")) == 1
    assert "Storing the USDA key failed: unknown error." in printed(capsys)


@pytest.mark.parametrize(("error", "shown"), [
    (ReadTimeoutError(endpoint_url=GEMINI), "Stopped by an error: ReadTimeoutError."),
    (HTTPClientError(error=GEMINI), "Stopped by an error: HTTPClientError."),
    (RuntimeError(GEMINI), "Stopped by an error: RuntimeError."),
    (KeyboardInterrupt(), "Cancelled."),
])
def test_without_an_answer_of_aws_the_key_may_be_stored_or_not(capsys, error, shown):
    assert set_api_keys(FailingSsm(GEMINI_KEY_PARAMETER, error), answers(USDA, GEMINI)) == 1
    output = printed(capsys)
    assert (f"{shown} The Gemini key may be stored or not, so run the command again. "
            "Stored before that: the USDA key.\n") in output
    assert "failed" not in output
    assert USDA not in output and GEMINI not in output


def test_the_first_key_may_be_stored_or_not(capsys):
    assert set_api_keys(FailingSsm(USDA_KEY_PARAMETER, KeyboardInterrupt()), answers(USDA, GEMINI)) == 1
    assert "The USDA key may be stored or not, so run the command again. Nothing was stored before that." \
        in printed(capsys)


@pytest.mark.parametrize("stop", [KeyboardInterrupt, OSError])
@pytest.mark.parametrize(("ssm_error", "second"), [
    (refused(USDA), GEMINI), (RuntimeError(USDA), GEMINI), (None, RuntimeError(USDA)),
])
def test_no_key_is_in_a_traceback_when_the_output_fails(monkeypatch, stop, ssm_error, second):
    class Closed(io.StringIO):
        def write(self, text):
            raise stop

    monkeypatch.setattr(sys, "stdout", Closed())
    with pytest.raises(stop) as raised:
        set_api_keys(FailingSsm(USDA_KEY_PARAMETER, ssm_error), answers(USDA, second))
    assert USDA not in "".join(traceback.format_exception(raised.value))


def test_cancelling_between_the_two_keys_says_what_is_stored(ssm, monkeypatch, capsys):
    def cancelled_once(text):
        monkeypatch.delattr(api_keys, "print")
        raise KeyboardInterrupt

    monkeypatch.setattr(api_keys, "print", cancelled_once, raising=False)
    assert set_api_keys(ssm, answers(USDA, GEMINI)) == 1
    assert stored(ssm) == {USDA_KEY_PARAMETER: USDA}
    assert "Cancelled. Stored before that: the USDA key.\n" in printed(capsys)


def test_the_second_key_fails(capsys):
    ssm = FailingSsm(GEMINI_KEY_PARAMETER, refused(GEMINI))
    assert set_api_keys(ssm, answers(USDA, GEMINI)) == 1
    assert ssm.stored == [USDA_KEY_PARAMETER]
    output = printed(capsys)
    assert "Storing the Gemini key failed: ValidationException. Stored before that: the USDA key." in output
    assert GEMINI not in output


def test_input_that_cannot_be_hidden_is_refused(ssm, monkeypatch, capsys):
    monkeypatch.setattr(getpass, "getpass", getpass.fallback_getpass)  # what getpass does without a terminal
    monkeypatch.setattr(sys, "stdin", io.StringIO(f"{USDA}\n{GEMINI}\n"))
    with pytest.raises(CannotHide):
        ask_hidden("Key: ")
    assert set_api_keys(ssm) == 1
    assert sys.stdin.read() == f"{USDA}\n{GEMINI}\n"
    assert stored(ssm) == {}
    assert "can't be hidden" in printed(capsys)


def test_the_warning_is_an_error_only_while_we_ask(monkeypatch):
    monkeypatch.setattr(getpass, "getpass", lambda prompt: USDA)
    before = list(warnings.filters)
    assert ask_hidden("Key: ") == USDA
    assert warnings.filters == before


@pytest.mark.parametrize("stop", [KeyboardInterrupt(), EOFError()])
def test_cancelling_stores_nothing(ssm, capsys, stop):
    assert set_api_keys(ssm, answers(USDA, stop)) == 1
    assert stored(ssm) == {}
    output = printed(capsys)
    assert "Cancelled. Nothing was stored." in output
    assert USDA not in output


def test_input_that_cannot_be_read_stores_nothing(ssm, capsys):
    broken = UnicodeDecodeError("utf-8", GEMINI.encode(), 0, 1, GEMINI)
    assert set_api_keys(ssm, answers(USDA, broken)) == 1
    assert stored(ssm) == {}
    output = printed(capsys)
    assert "UnicodeDecodeError" in output
    assert GEMINI not in output


def test_main_runs_the_command(ssm, monkeypatch):
    monkeypatch.setattr(commands, "ssm_client", lambda: ssm)
    monkeypatch.setattr(getpass, "getpass", lambda prompt: USDA if "USDA" in prompt else GEMINI)
    assert commands.main(["set-api-keys"]) == 0
    assert stored(ssm) == {USDA_KEY_PARAMETER: USDA, GEMINI_KEY_PARAMETER: GEMINI}


@pytest.mark.parametrize(("error", "shown"), [
    (ProfileNotFound(profile="made-up-profile"), "Could not log in to AWS: ProfileNotFound\n"),
    (KeyboardInterrupt(), "\nCancelled. Nothing was stored.\n"),
])
def test_without_a_client_nothing_is_asked(monkeypatch, capsys, error, shown):
    def no_client():
        raise error

    monkeypatch.setattr(commands, "ssm_client", no_client)
    monkeypatch.setattr(getpass, "getpass", lambda prompt: pytest.fail("asked for a key"))
    assert commands.main(["set-api-keys"]) == 1
    assert printed(capsys) == shown
