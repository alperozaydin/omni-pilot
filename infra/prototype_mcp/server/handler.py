"""PROTOTYPE, throwaway: a stub remote MCP server on Lambda. Synthetic data only."""

import asyncio
import contextvars
import hashlib
import json
import os
import time
import uuid

T0 = time.perf_counter()

import boto3  # noqa: E402
from mangum import Mangum  # noqa: E402
from mcp.server import MCPServer  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402
from mcp.server.transport_security import TransportSecuritySettings  # noqa: E402
from mcp.types import ToolAnnotations  # noqa: E402

HOST = os.environ["MCP_HOST"]
TOKEN_PATH = os.environ["TOKEN_PATH"]  # SSM path; each parameter is <client name> = SHA-256 of its token
TOKEN_TTL_S = 300
UNKNOWN_TOKEN_TTL_S = 10  # an unknown token may be brand new, so look again, but not on every request
INSTANCE = uuid.uuid4().hex[:8]

client_name = contextvars.ContextVar("client_name", default="?")
calls = 0
ssm = boto3.client("ssm")
_tokens: dict[str, str] = {}
_tokens_at = float("-inf")


def token_fingerprints(max_age_s: float = TOKEN_TTL_S) -> dict[str, str]:
    global _tokens, _tokens_at
    if time.monotonic() - _tokens_at > max_age_s:
        params = ssm.get_parameters_by_path(Path=TOKEN_PATH, WithDecryption=True)["Parameters"]
        _tokens = {p["Value"]: p["Name"].rsplit("/", 1)[1] for p in params}
        _tokens_at = time.monotonic()
    return _tokens


# subscriptions=False: otherwise every client session holds a subscriptions/listen request open until Lambda
# times out after 30 seconds, which blocks a parallel run and kills the warm instance.
mcp = MCPServer(
    "omni-pilot-prototype", instructions="Prototype with made-up data. Not real health data.", subscriptions=False
)
READ_ONLY = {"read_only_hint": True, "destructive_hint": False, "idempotent_hint": True, "open_world_hint": False}


@mcp.tool(annotations=ToolAnnotations(title="Server status", **READ_ONLY))
async def server_status(label: str = "", delay_seconds: float = 0) -> dict:
    """Show which server instance answered, and for which client. delay_seconds (0-25) makes the answer slow."""
    started = time.time()
    await asyncio.sleep(min(max(delay_seconds, 0), 25))
    return {
        "label": label,
        "client": client_name.get(),
        "instance": INSTANCE,
        "calls_on_this_instance": calls,
        "started_at": started,
        "finished_at": time.time(),
    }


@mcp.tool()
async def unmarked_status() -> dict:
    """Show which server instance answered. Has no annotations, to compare how clients ask for approval."""
    return {"client": client_name.get(), "instance": INSTANCE}


@mcp.tool(annotations=ToolAnnotations(title="Sample strength sessions", **READ_ONLY))
async def sample_strength_sessions(count: int = 3, fail: bool = False) -> dict:
    """List made-up strength sessions (1-500). fail=true returns an error on purpose."""
    if fail:
        # Only a ToolError keeps its text: the SDK hides any other exception from the client and logs a traceback.
        raise ToolError("Prototype error on purpose: no sessions between 2020-01-01 and 2020-01-31.")
    return {
        "synthetic": True,
        "sessions": [
            {
                "date": f"2020-{i // 28 % 12 + 1:02d}-{i % 28 + 1:02d}",
                "name": f"Example Day {'AB'[i % 2]}",
                "sets": [{"exercise": "Example Lift", "reps": 8, "load_kg": 20 + i % 10, "rir": 2}] * 3,
            }
            for i in range(min(max(count, 1), 500))
        ],
    }


mcp_app = mcp.streamable_http_app(
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(allowed_hosts=[HOST]),
)


async def app(scope, receive, send):
    """Check the token before anything else, and log one line per request (never the token)."""
    global calls
    calls += 1
    started = time.perf_counter()
    headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
    scheme, _, token = headers.get("authorization", "").partition(" ")
    fingerprint = hashlib.sha256(token.encode()).hexdigest()
    client = None
    if scheme.lower() == "bearer" and token:
        client = token_fingerprints().get(fingerprint) or token_fingerprints(UNKNOWN_TOKEN_TTL_S).get(fingerprint)
    seen = {"status": None, "bytes": 0}

    async def logged_send(message):
        if message["type"] == "http.response.start":
            seen["status"] = message["status"]
        seen["bytes"] += len(message.get("body", b""))
        await send(message)

    body = b""

    async def logged_receive():
        nonlocal body
        message = await receive()
        body += message.get("body", b"")
        return message

    if client is None:
        payload = json.dumps({"error": "invalid_token", "error_description": "Missing or unknown token."}).encode()
        response_headers = [(b"content-type", b"application/json"), (b"www-authenticate", b"Bearer")]
        await logged_send({"type": "http.response.start", "status": 401, "headers": response_headers})
        await logged_send({"type": "http.response.body", "body": payload})
    else:
        client_name.set(client)
        await mcp_app(scope, logged_receive, logged_send)

    try:
        rpc = json.loads(body) if body else {}
    except ValueError:
        rpc = {}
    params = rpc.get("params") or {}
    print(
        json.dumps(
            {
                "proto": "request",
                "client": client,
                "had_auth_header": "authorization" in headers,
                "http": scope["method"],
                "rpc": rpc.get("method"),
                "tool": params.get("name"),
                "protocol": headers.get("mcp-protocol-version") or params.get("protocolVersion"),
                "client_info": params.get("clientInfo"),
                "user_agent": headers.get("user-agent"),
                "status": seen["status"],
                "bytes": seen["bytes"],
                "ms": round((time.perf_counter() - started) * 1000, 1),
                "instance": INSTANCE,
                "call": calls,
            }
        ),
        flush=True,
    )


# The MCP session manager can start only once, so the app starts once per instance and Mangum's own
# lifespan handling stays off.
loop = asyncio.new_event_loop()
asyncio.set_event_loop(loop)
_lifespan = mcp_app.router.lifespan_context(mcp_app)
loop.run_until_complete(_lifespan.__aenter__())
handler = Mangum(app, lifespan="off")
print(json.dumps({"proto": "init", "instance": INSTANCE, "ms": round((time.perf_counter() - T0) * 1000, 1)}), flush=True)
