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

    An error's text can hold a key, so only its code or its kind is shown. That is printed after the `except` blocks:
    if printing fails too, the first error would otherwise be in the traceback.
    """
    stored: list[str] = []
    storing = None  # the key that was sent without an answer so far
    try:
        typed = {name: ask(f"{name} (empty keeps the stored one): ") for name in _PARAMETERS}
        given = {name: text for name, text in typed.items() if text.strip()}
        keys = {name: usable_key(text) for name, text in given.items()}
        refused = [name for name, key in keys.items() if key is None]
        if refused:
            print(f"Not a usable {' and '.join(refused)}: there is a space in it, or a character that no key has. "
                  "Nothing was stored.")
            return 1
        for name, key in keys.items():
            storing = name
            ssm.put_parameter(Name=_PARAMETERS[name], Value=key, Type="SecureString", Overwrite=True)
            stored.append(name)
            storing = None
            print(f"The {name} is stored.")
        if not keys:
            print("Nothing was changed.")
        return 0
    except CannotHide:
        problem = "What you type can't be hidden here. Run the command in a terminal."
    except (KeyboardInterrupt, EOFError):
        problem = "Cancelled."
    except ClientError as error:
        problem = f"Storing the {storing} failed: {error.response.get('Error', {}).get('Code', 'unknown error')}."
        storing = None
    except Exception as error:
        problem = f"Stopped by an error: {type(error).__name__}."

    if storing:
        problem += f" The {storing} may be stored or not, so run the command again."
    if stored:
        problem += f" Stored before that: {' and '.join(f'the {name}' for name in stored)}."
    else:
        problem += " Nothing was stored before that." if storing else " Nothing was stored."
    print(f"\n{problem}")  # the cursor may still be behind a question
    return 1
