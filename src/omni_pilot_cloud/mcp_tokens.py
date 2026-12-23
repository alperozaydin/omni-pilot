"""Create and remove the token of an MCP client, on the Mac with the user's own AWS login.

SSM holds only the SHA-256 fingerprint. Neither the token nor its fingerprint is ever printed.
"""
from __future__ import annotations

import re
import secrets
import subprocess
from collections.abc import Callable

from botocore.exceptions import BotoCoreError, ClientError

from omni_pilot_cloud import TOKEN_PATH
from omni_pilot_cloud.server.login import fingerprint

NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,49}")


def to_clipboard(text: str) -> None:
    """Copy to the Mac's clipboard. The text goes in on stdin: arguments show up in the process list."""
    subprocess.run(["pbcopy"], input=text.encode(), check=True, timeout=10)


def _valid(name: str) -> bool:
    if NAME.fullmatch(name):
        return True
    print("A name has lowercase letters, digits and -, starts with a letter or digit and has at most 50 characters.")
    return False


def _code(error: ClientError) -> str:
    return error.response["Error"]["Code"]


def create_token(ssm, name: str, copy: Callable[[str], None] = to_clipboard) -> int:
    """Store a new token's fingerprint and copy the token. Returns the exit code."""
    if not _valid(name):
        return 1
    token = secrets.token_urlsafe(32)
    parameter = f"{TOKEN_PATH}/{name}"
    try:
        ssm.put_parameter(Name=parameter, Value=fingerprint(token), Type="SecureString", Overwrite=False)
    except ClientError as error:
        if _code(error) == "ParameterAlreadyExists":
            print(f"The name {name} is taken, and replacing its token would cut off the client that uses it.")
            print(f"A client may have several tokens: use another name, such as {name}-2, "
                  f"and remove the old one with: make mcp-token-remove NAME={name}")
            return 1
        print(f"Could not store the token: {error}")
        return 1
    except BotoCoreError as error:
        print(f"Could not store the token: {error}")
        return 1
    try:
        copy(token)
    except (OSError, subprocess.SubprocessError):  # no text of the error: it could hold the token
        print("The token could not be copied to the clipboard, so it was not copied.")
        try:
            ssm.delete_parameter(Name=parameter)
        except (BotoCoreError, ClientError) as error:
            if not (isinstance(error, ClientError) and _code(error) == "ParameterNotFound"):
                print(f"It could not be removed again either: an unusable token is still stored. "
                      f"Run: make mcp-token-remove NAME={name}")
                return 1
        print("The stored token was removed again.")
        return 1
    print(f"Token {name}: it is on the clipboard and isn't shown again. It works within 10 seconds.")
    return 0


def remove_token(ssm, name: str) -> int:
    """Remove a client's token. An unknown name is an error. Returns the exit code."""
    if not _valid(name):
        return 1
    try:
        ssm.delete_parameter(Name=f"{TOKEN_PATH}/{name}")
    except ClientError as error:
        if _code(error) == "ParameterNotFound":
            print(f"No token named {name}.")
        else:
            print(f"Could not remove the token: {error}")
        return 1
    except BotoCoreError as error:
        print(f"Could not remove the token: {error}")
        return 1
    print(f"Token {name} removed. The server refuses it within 5 minutes.")
    return 0
