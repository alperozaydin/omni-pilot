"""PROTOTYPE, throwaway. Time calls to the deployed stub.

Run with: uv run --no-project --with httpx python measure.py <client> first|warm|parallel [n]
"""

import asyncio
import json
import os
import statistics
import sys
import time
from pathlib import Path

import httpx

client_name, mode, *rest = sys.argv[1:]
n = int(rest[0]) if rest else 10
env = dict(line.split("=", 1) for line in (Path(__file__).parent / ".env.local").read_text().split())
URL = f"https://{env['PROTO_MCP_HOST']}/mcp"
token = os.environ.get("TOKEN") or (Path(__file__).parent / ".tokens" / client_name).read_text()
HEADERS = {
    "authorization": f"Bearer {token}",
    "accept": "application/json, text/event-stream",
    "mcp-protocol-version": "2025-11-25",
    "user-agent": "prototype-measure",
}


async def call(http, label, delay=0.0):
    arguments = {"label": str(label), "delay_seconds": delay}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "server_status", "arguments": arguments}}
    started = time.perf_counter()
    response = await http.post(URL, json=body, headers=HEADERS)
    ms = (time.perf_counter() - started) * 1000
    answer = {}
    if response.status_code == 200:
        answer = json.loads(response.json()["result"]["content"][0]["text"])
    return round(ms), response.status_code, answer.get("instance"), answer.get("calls_on_this_instance")


async def main():
    async with httpx.AsyncClient(timeout=40, limits=httpx.Limits(max_connections=50)) as http:
        if mode == "first":
            print("first call (with TLS setup):", await call(http, "first"))
            print("second call:", await call(http, "second"))
        elif mode == "warm":
            await call(http, "warm-up")
            results = []
            for i in range(n):
                results.append(await call(http, i))
                await asyncio.sleep(0.6)  # stays under 2 requests a second
            times = sorted(r[0] for r in results)
            print(f"{n} warm calls: median {statistics.median(times)} ms, max {times[-1]} ms", results)
        elif mode == "parallel":
            for result in await asyncio.gather(*(call(http, i, 1.0) for i in range(n))):
                print(result)


asyncio.run(main())
