# PROTOTYPE: remote MCP server on AWS (throwaway)

A stub MCP server with made-up data, to see how API Gateway + Lambda + fixed Bearer tokens behave with real clients.
Never merge this branch. Remove everything with `make destroy`, then delete the `/omni-pilot-mcp-prototype/` SSM parameters.

Put `PROTO_MCP_HOST`, `PROTO_MCP_ZONE_NAME` and `PROTO_MCP_ZONE_ID` in `.env.local` (gitignored), then:
`make diff`, `make deploy`, and the `Run with:` line at the top of `tokens.py`, `measure.py` and `rotate_test.py`.

## Findings (22 Dec 2026)

- **Cold start:** 2.1 s median Lambda init without bytecode, 1.35 s with it (`compileall --invalidation-mode
  unchecked-hash`). The first answer takes 1.3-1.8 s instead of 3.2 s. 1024 or 2048 MB is no faster than 512 MB.
- **Warm:** 38 ms median from a Mac to eu-central-1, TLS connection reused.
- **`subscriptions=False` is required.** By default each Claude Code and Antigravity session holds a
  `subscriptions/listen` request open until Lambda times out after 30 s.
- **Limits:** 30 calls at once gave 10 x 200, 18 x 503 (cap of 10 parallel runs) and 2 x 429 (request limit). The cap is
  hit before the burst limit of 20. Normal client use peaked at 4 requests in one second.
- **Token replacement:** with a plain 5-minute cache the new token was refused for up to 200 s. Looking again when a
  token is unknown (at most every 10 s) made it work at once; the old one stopped after 5 s.
- **Errors:** the SDK passes on the text of a `ToolError` only. Any other exception becomes "Error executing tool X" and
  its traceback goes to the log.
- **Claude Code:** runs calls in parallel, needs an allow rule, and names the 401 when the token is wrong.
- **Antigravity:** runs calls one after another; `agy -p` asks for no approval, with or without `readOnlyHint`; a wrong
  token shows as "Unauthorized".
- **Replacing the function behind the domain:** no client change; 2 of 60 calls got a 500 during the swap.
- **claude.ai (web, iPhone, Watch):** all work with the fixed token. First answer after a pause: 1.7 s at the gateway;
  other requests under 0.1 s. The Watch speaks MCP 2025-11-25, web and iPhone 2026-07-28, so the server needs both.
  With "Always allow" set in the connector's settings, no device asked. A connector added on the web also appears in
  Claude Code by itself.

The stack, its tokens and the certificate's DNS record were deleted on 22 Dec 2026.
