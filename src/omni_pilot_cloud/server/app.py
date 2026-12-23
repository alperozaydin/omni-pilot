"""The MCP server over HTTP: who may ask, one log line per request, and the start of an instance.

A log line never holds a token, a parameter, an answer or the text of an error. A client can send any text as the name
of a tool or method, so only tools that exist and names that look like a method are logged.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from mangum import Mangum
from mcp.server import transport_security
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from omni_pilot_cloud.logs import describe, write_line
from omni_pilot_cloud.server.index_copy import IndexCopy
from omni_pilot_cloud.server.login import LoginUnavailable, Tokens
from omni_pilot_cloud.server.tools import CRASHED, build_server, seen
from omni_pilot_cloud.store import Store

_METHOD = re.compile(r"[A-Za-z/_]{1,40}")


def start(store: Store, tokens: Tokens, hostname: str, *, folder: Path = Path("/tmp"),
          now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> Callable[[dict, object], dict]:
    """Start the MCP server for all requests of this Lambda instance, and return the Lambda handler."""
    for name in ("mcp", "mangum"):
        logging.getLogger(name).setLevel(logging.WARNING)
    logging.getLogger(transport_security.__name__).setLevel(logging.ERROR)  # warns with a refused header's full text
    server = build_server(store, IndexCopy(store, folder), now)
    security = transport_security.TransportSecuritySettings(allowed_hosts=[hostname])
    app = server.streamable_http_app(stateless_http=True, json_response=True, transport_security=security)
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    running = app.router.lifespan_context(app)
    loop.run_until_complete(running.__aenter__())
    answer = Mangum(_guarded(app, tokens), lifespan="off")

    def handle(event: dict, context: object) -> dict:
        asyncio.set_event_loop(loop)
        return answer(event, context)

    handle.running = running  # nothing else refers to it, and when Python cleans it up, every request fails
    return handle


def _guarded(app: ASGIApp, tokens: Tokens) -> ASGIApp:
    """Let only requests with a known token through to `app`, and log every request."""

    async def guarded(scope: Scope, receive: Receive, send: Send) -> None:
        started = time.monotonic()
        line: dict[str, object] = {}
        seen.set(line)
        body = bytearray()
        answer: list[Message] = []  # sent only when it's complete, so an error can still become a 500

        async def read() -> Message:
            message = await receive()
            body.extend(message.get("body", b""))
            return message

        async def keep(message: Message) -> None:
            answer.append(message)

        try:
            respond = _refusal(scope, tokens, line) or app
            await respond(scope, read, keep)
        except Exception as error:  # noqa: BLE001 - Mangum would log its full text
            line.update(outcome="crashed", **describe(error))
            answer.clear()
            await _json_error(500, CRASHED)(scope, receive, keep)
        for message in answer:
            await send(message)

        status = answer[0]["status"]
        if "client" in line and "tool" not in line:
            line["method"] = _method(bytes(body))
        line.setdefault("outcome", "answered" if status < 400 else "rejected")
        write_line(**line, status=status, bytes=sum(len(message.get("body", b"")) for message in answer),
                   duration_ms=round((time.monotonic() - started) * 1000))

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


def _method(body: bytes) -> str:
    """The protocol method of a request, or `unknown` when it doesn't look like one."""
    try:
        message = json.loads(body)
    except (ValueError, RecursionError):
        return "unknown"
    method = message.get("method") if isinstance(message, dict) else None
    return method if isinstance(method, str) and _METHOD.fullmatch(method) else "unknown"
