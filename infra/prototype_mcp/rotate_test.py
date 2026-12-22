"""PROTOTYPE, throwaway. Replace a token, then poll with the old and the new one until the old one is refused.

Run with: uv run --no-project --with httpx --with boto3 python rotate_test.py claude
"""

import subprocess
import sys
import time
from pathlib import Path

import httpx

here = Path(__file__).parent
name = sys.argv[1]
env = dict(line.split("=", 1) for line in (here / ".env.local").read_text().split())
old = (here / ".tokens" / name).read_text()


def status(token):
    headers = {"authorization": f"Bearer {token}", "accept": "application/json, text/event-stream"}
    headers |= {"mcp-protocol-version": "2025-11-25", "user-agent": "prototype-rotate"}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    return httpx.post(f"https://{env['PROTO_MCP_HOST']}/mcp", json=body, headers=headers, timeout=40).status_code


print("before: old", status(old), flush=True)
subprocess.run([sys.executable, "tokens.py", "new", name], cwd=here, check=True)
new = (here / ".tokens" / name).read_text()
started, last = time.time(), None
while time.time() - started < 420:
    now = (status(old), status(new))
    if now != last:
        print(f"{time.time() - started:.0f}s: old {now[0]}, new {now[1]}", flush=True)
        last = now
    if now == (401, 200):
        break
    time.sleep(5)
