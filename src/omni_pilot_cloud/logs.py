"""What the cloud functions may write to their logs.

This file stays directly in the package folder: `describe` recognises our code by that folder's name.
"""
from __future__ import annotations

import json
import traceback
from pathlib import Path

from botocore.exceptions import ClientError

from omni_pilot_cloud.errors import IngestError


def describe(error: BaseException) -> dict[str, object]:
    """Return what may be logged about an error: our own texts, else only its kind, and the place in our code."""
    if isinstance(error, IngestError):
        text = str(error)
    elif isinstance(error, ClientError):
        text = f"ClientError {error.response.get('Error', {}).get('Code', '')}".strip()
    else:
        text = type(error).__name__
    package = Path(__file__).parent.name
    frames = traceback.extract_tb(error.__traceback__)
    at = [f"{Path(frame.filename).name}:{frame.lineno}" for frame in frames if package in Path(frame.filename).parts]
    return {"error": text, "at": at}


def write_line(**known: object) -> None:
    """Print one JSON line, without the values that are None."""
    print(json.dumps({key: value for key, value in known.items() if value is not None}, ensure_ascii=False))
