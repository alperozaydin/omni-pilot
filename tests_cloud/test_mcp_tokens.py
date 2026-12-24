"""`make mcp-token` and `make mcp-token-remove`: what is stored, what is printed, what is left behind."""
import subprocess

import pytest
from botocore.exceptions import ClientError

from omni_pilot_cloud import TOKEN_PATH, commands, mcp_tokens
from omni_pilot_cloud.server.login import Tokens, fingerprint


class Clipboard:
    """Takes the token like `copy` does, or fails like pbcopy."""

    def __init__(self, error: BaseException | None = None):
        self.error = error
        self.tokens: list[str] = []

    def __call__(self, text: str) -> None:
        if self.error:
            raise self.error
        self.tokens.append(text)


def stored(ssm) -> dict[str, dict]:
    parameters = ssm.get_parameters_by_path(Path=TOKEN_PATH, WithDecryption=True)["Parameters"]
    return {parameter["Name"].rsplit("/", 1)[-1]: parameter for parameter in parameters}


def refused(code: str, operation: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": "made-up message"}}, operation)


def test_stores_only_the_fingerprint(ssm, capsys):
    clipboard = Clipboard()
    assert mcp_tokens.create_token(ssm, "claude", clipboard) == 0
    [token] = clipboard.tokens
    parameter = stored(ssm)["claude"]
    assert parameter["Value"] == fingerprint(token)
    assert parameter["Type"] == "SecureString"
    assert token not in parameter["Value"]
    assert Tokens(ssm).client_of(token) == "claude"
    output = capsys.readouterr()
    assert token not in output.out + output.err
    assert fingerprint(token) not in output.out + output.err
    assert "clipboard" in output.out
    assert "10 seconds" in output.out


def test_every_token_is_new(ssm):
    clipboard = Clipboard()
    mcp_tokens.create_token(ssm, "one", clipboard)
    mcp_tokens.create_token(ssm, "two", clipboard)
    assert len(set(clipboard.tokens)) == 2
    assert all(len(token) >= 43 for token in clipboard.tokens)


def test_an_existing_name_is_refused(ssm, capsys):
    first = Clipboard()
    mcp_tokens.create_token(ssm, "claude", first)
    old_value = stored(ssm)["claude"]["Value"]
    capsys.readouterr()
    second = Clipboard()
    assert mcp_tokens.create_token(ssm, "claude", second) == 1
    assert second.tokens == []
    assert stored(ssm)["claude"]["Value"] == old_value
    output = capsys.readouterr().out
    assert "claude-2" in output
    assert "make mcp-token-remove NAME=claude" in output
    assert first.tokens[0] not in output


def test_a_failed_copy_leaves_nothing_behind(ssm, capsys):
    broken = Clipboard(subprocess.CalledProcessError(1, "pbcopy", stderr="made-up secret text"))
    assert mcp_tokens.create_token(ssm, "claude", broken) == 1
    assert stored(ssm) == {}
    output = capsys.readouterr().out
    assert "The token could not be copied to the clipboard, so it can't be used.\n" in output
    assert "removed again" in output
    assert "made-up secret text" not in output


@pytest.mark.parametrize("error", [FileNotFoundError("pbcopy"), OSError("made-up"), subprocess.TimeoutExpired("x", 1)])
def test_any_failure_of_the_copy_counts(ssm, error):
    assert mcp_tokens.create_token(ssm, "claude", Clipboard(error)) == 1
    assert stored(ssm) == {}


def test_a_failed_undo_is_named(ssm, capsys, monkeypatch):
    monkeypatch.setattr(ssm, "delete_parameter", lambda **_: (_ for _ in ()).throw(refused("InternalServerError", "x")))
    assert mcp_tokens.create_token(ssm, "claude", Clipboard(OSError("made-up"))) == 1
    assert "claude" in stored(ssm)
    output = capsys.readouterr().out
    assert "still stored" in output
    assert "make mcp-token-remove NAME=claude" in output
    assert stored(ssm)["claude"]["Value"] not in output


@pytest.mark.parametrize("name", ["", "Claude", "a b", "-x", "a/b", "ä", "a" * 51, "a\n"])
def test_names(ssm, name, capsys):
    clipboard = Clipboard()
    assert mcp_tokens.create_token(ssm, name, clipboard) == 1
    assert stored(ssm) == {}
    assert clipboard.tokens == []
    assert "lowercase" in capsys.readouterr().out


@pytest.mark.parametrize("name", ["a", "claude-2", "0", "a" * 50])
def test_good_names(ssm, name):
    assert mcp_tokens.create_token(ssm, name, Clipboard()) == 0
    assert name in stored(ssm)


def test_remove(ssm, capsys):
    clipboard = Clipboard()
    mcp_tokens.create_token(ssm, "claude", clipboard)
    capsys.readouterr()
    assert mcp_tokens.remove_token(ssm, "claude") == 0
    assert stored(ssm) == {}
    assert "5 minutes" in capsys.readouterr().out
    assert mcp_tokens.remove_token(ssm, "claude") == 1
    assert "No token named claude" in capsys.readouterr().out
    assert Tokens(ssm).client_of(clipboard.tokens[0]) is None


def test_remove_checks_the_name(ssm, capsys):
    assert mcp_tokens.remove_token(ssm, "a/b") == 1
    assert "lowercase" in capsys.readouterr().out


class BrokenSsm:
    def put_parameter(self, **_):
        raise refused("AccessDeniedException", "PutParameter")

    def delete_parameter(self, **_):
        raise refused("AccessDeniedException", "DeleteParameter")


def test_an_aws_error_is_one_line(capsys):
    assert mcp_tokens.create_token(BrokenSsm(), "claude", Clipboard()) == 1
    assert mcp_tokens.remove_token(BrokenSsm(), "claude") == 1
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2
    assert lines[0].startswith("Could not store the token: An error occurred (AccessDeniedException)")
    assert lines[1].startswith("Could not remove the token: An error occurred (AccessDeniedException)")


def test_the_token_goes_to_pbcopy_on_stdin(monkeypatch):
    calls = []

    def run(*args, **kwargs):
        calls.append((args, kwargs))

    monkeypatch.setattr(subprocess, "run", run)
    mcp_tokens.to_clipboard("made-up-token")
    [(args, kwargs)] = calls
    assert args[0] == ["pbcopy"]
    assert kwargs["input"] == b"made-up-token"
    assert kwargs["check"] is True
    assert "made-up-token" not in str(args)


def test_the_copy_fails_when_pbcopy_does(monkeypatch):
    def run(*args, **kwargs):
        raise subprocess.CalledProcessError(1, args[0])

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(subprocess.CalledProcessError):
        mcp_tokens.to_clipboard("made-up-token")


def test_the_command_reaches_the_name_check_for_a_name_with_a_dash(ssm, monkeypatch, capsys):
    monkeypatch.setattr(commands, "ssm_client", lambda: ssm)
    assert commands.main(["mcp-token", "--", "-x"]) == 1
    assert commands.main(["mcp-token-remove", "--", "-x"]) == 1
    assert stored(ssm) == {}
    assert capsys.readouterr().out.count("lowercase") == 2


def test_main_runs_both_commands(ssm, monkeypatch):
    monkeypatch.setattr(commands, "ssm_client", lambda: ssm)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: None)  # never the real pbcopy
    assert commands.main(["mcp-token", "claude"]) == 0
    assert "claude" in stored(ssm)
    assert commands.main(["mcp-token-remove", "claude"]) == 0
    assert stored(ssm) == {}


def test_the_ssm_client_uses_the_apps_region():
    assert commands.ssm_client().meta.region_name == "eu-central-1"
