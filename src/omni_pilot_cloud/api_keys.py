"""Store the keys of USDA and Gemini in SSM, on the Mac with the user's own AWS login.

No key is ever shown: not while it is typed, and not in an error, whose text can repeat it.
"""
from __future__ import annotations

import getpass
import warnings
from collections.abc import Callable

from botocore.exceptions import ClientError

from omni_pilot_cloud import GEMINI_KEY_PARAMETER, USDA_KEY_PARAMETER
from omni_pilot_cloud.food_lookup import usable_key

_PARAMETERS = {"USDA key": USDA_KEY_PARAMETER, "Gemini key": GEMINI_KEY_PARAMETER}


class CannotHide(Exception):
    """What is typed here would be visible."""


def ask_hidden(prompt: str) -> str:
    """Ask without showing what is typed. Raises CannotHide where getpass would only warn and show it."""
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            return getpass.getpass(prompt)
        except getpass.GetPassWarning:
            pass
    raise CannotHide


def set_api_keys(ssm, ask: Callable[[str], str] = ask_hidden) -> int:
    """Ask for both keys, check both, then store them. An empty answer keeps the stored key. Returns the exit code.

    Every error ends here, because its text or the error behind it could hold a key.
    """
    try:
        typed = {name: ask(f"{name} (empty keeps the stored one): ") for name in _PARAMETERS}
    except CannotHide:
        print("What you type can't be hidden here, so nothing was stored. Run the command in a terminal.")
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled. Nothing was stored.")
        return 1
    except Exception as error:
        print(f"\nThe input could not be read: {type(error).__name__}. Nothing was stored.")
        return 1

    given = {name: text for name, text in typed.items() if text.strip()}
    keys = {name: usable_key(text) for name, text in given.items()}
    refused = [name for name, key in keys.items() if key is None]
    if refused:
        print(f"Not a usable {' and '.join(refused)}: there is a space in it, or a character that no key has. "
              "Nothing was stored.")
        return 1
    if not keys:
        print("Nothing was changed.")
        return 0

    stored = "nothing"
    for name, key in keys.items():
        try:
            ssm.put_parameter(Name=_PARAMETERS[name], Value=key, Type="SecureString", Overwrite=True)
        except (Exception, KeyboardInterrupt) as error:
            reason = error.response["Error"]["Code"] if isinstance(error, ClientError) else type(error).__name__
            print(f"Storing the {name} failed: {reason}. Stored before that: {stored}.")
            return 1
        stored = f"the {name}"
        print(f"The {name} is stored.")
    return 0
