"""The MCP server over HTTP: who may ask, one log line per request, and the start of an instance.

A log line never holds a token, a parameter, an answer or the text of an error. A client can send any text as the name
of a tool or method, so only tools that exist and names that look like a method are logged.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from mangum import Mangum
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import INTERNAL_ERROR
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from omni_pilot_cloud.logs import describe, write_line
from omni_pilot_cloud.server.index_copy import IndexCopy
from omni_pilot_cloud.server.login import LoginUnavailable, Tokens
from omni_pilot_cloud.server.open_problems_copy import OpenProblems
from omni_pilot_cloud.server.tools import CRASHED, build_server, seen
from omni_pilot_cloud.store import Store

_METHOD = re.compile(r"[A-Za-z/_]{1,40}")
_LIBRARIES = ("mcp", "mangum", "opentelemetry", "asyncio")  # what runs around our code, by the names of the loggers


def start(store: Store, tokens: Tokens, hostname: str, *, folder: Path = Path("/tmp"),
          now: Callable[[], datetime] = lambda: datetime.now(UTC),
          micronutrients: bool = False) -> Callable[[dict, object], dict]:
    """Start the MCP server for all requests of this Lambda instance, and return the Lambda handler.

    `micronutrients` says whether it offers get_micronutrients.
    """
    for name in _LIBRARIES:
        logger = logging.getLogger(name)
        logger.handlers, logger.propagate = [_LibraryLog(logging.ERROR)], False
    server = build_server(store, IndexCopy(store, folder, OpenProblems(store, now).current), now, micronutrients)
    app = server.streamable_http_app(stateless_http=True, json_response=True,
                                     transport_security=TransportSecuritySettings(allowed_hosts=[hostname]))
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    running = app.router.lifespan_context(app)
    loop.run_until_complete(running.__aenter__())
    respond = Mangum(_guarded(app, tokens), lifespan="off")

    def handle(event: dict, context: object) -> dict:
        started = time.monotonic()
        line: dict[str, object] = {}
        seen.set(line)
        asyncio.set_event_loop(loop)
        try:
            answer = _judged(respond(event, context), line)
        except Exception as error:  # noqa: BLE001 - Mangum can't read the event, and Lambda would log what is in it
            line.update(describe(error))
            answer = _crash(line)
        if "client" in line and "tool" not in line:
            line["method"] = _method(event)
        line.update(status=answer["statusCode"], bytes=len(answer["body"].encode()),
                    duration_ms=round((time.monotonic() - started) * 1000))
        write_line(**line)
        return answer

    handle.running = running  # nothing else refers to it, and when Python cleans it up, every request fails
    return handle


class _LibraryLog(logging.Handler):
    """Keeps the texts of the libraries out of the log: they can hold anything a client sent or a tool answered.

    Of an error, only what `describe` allows stays: in the line of its request, or in a line of its own when that line
    is already written or there was no request. Everything else is dropped. So are errors logged below the level ERROR,
    because they are about what a client sent.
    """

    def emit(self, record: logging.LogRecord) -> None:
        error = record.exc_info[1] if record.exc_info else None
        if error is None:
            return
        line = seen.get(None)
        if line is None or "status" in line:
            write_line(**describe(error))
        else:
            line.update(describe(error))


def _judged(answer: dict, line: dict[str, object]) -> dict:
    """Complete the outcome in `line`, and return the answer to send: our own when something failed on the server.

    The status isn't enough for that, because the MCP library sends most errors of the protocol with a 200.
    """
    status, error = answer["statusCode"], _json_object(answer["body"]).get("error")
    if line.get("outcome") in ("refused", "unavailable"):
        return answer
    if status >= 500 or (isinstance(error, dict) and error.get("code") == INTERNAL_ERROR):
        return _crash(line)
    if status >= 400 or error is not None:
        line["outcome"] = "rejected"
    line.setdefault("outcome", "answered")
    return answer


def _crash(line: dict[str, object]) -> dict:
    line["outcome"] = "crashed"
    return {"statusCode": 500, "headers": {"content-type": "application/json"},
            "body": json.dumps({"error": CRASHED}), "isBase64Encoded": False}


def _guarded(app: ASGIApp, tokens: Tokens) -> ASGIApp:
    """Let only requests with a known token through to `app`. An error in here reaches `_LibraryLog` through Mangum."""

    async def guarded(scope: Scope, receive: Receive, send: Send) -> None:
        respond = _refusal(scope, tokens, seen.get()) or app
        await respond(scope, receive, send)

    return guarded


def _refusal(scope: Scope, tokens: Tokens, line: dict[str, object]) -> JSONResponse | None:
    """The answer for a request that may not go on. None for a known client, whose name goes into `line`."""
    token = _token(scope)
    try:
        client = None if token is None else tokens.client_of(token)
    except LoginUnavailable as error:
        line.update(outcome="unavailable", **describe(error.__cause__))
        return _json_error(503, "The token can't be checked right now. Try again.")
    if client is not None:
        line["client"] = client
        return None
    line.update(outcome="refused", reason="missing" if token is None else "unknown")
    text = "Send a token: 'Authorization: Bearer <token>'." if token is None else "Unknown token."
    return _json_error(401, text, {"www-authenticate": "Bearer"})


def _token(scope: Scope) -> str | None:
    """The bearer token, when there is exactly one `Authorization` header and it has one."""
    headers = Headers(scope=scope).getlist("authorization")
    scheme, _, token = headers[0].strip().partition(" ") if len(headers) == 1 else ("", "", "")
    return (token.strip() or None) if scheme.lower() == "bearer" else None


def _json_error(status: int, text: str, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse({"error": text}, status, headers)


def _method(event: dict) -> str:
    """The protocol method of a request, or `unknown` when it doesn't look like one."""
    body = event.get("body") or ""
    method = _json_object(base64.b64decode(body) if event.get("isBase64Encoded") else body).get("method")
    return method if isinstance(method, str) and _METHOD.fullmatch(method) else "unknown"


def _json_object(text: str | bytes) -> dict:
    """The JSON object in `text`. Empty when there is none, because a client can send anything."""
    try:
        found = json.loads(text)
    except (ValueError, RecursionError):
        return {}
    return found if isinstance(found, dict) else {}
