# Remote MCP Transport, Auth, and Tool UX Across `claude.ai`, Claude Code, and Antigravity

- **Ticket:** Linear `BAR-128` (Wayfinder research for `omni-pilot`)
- **Date verified:** 2026-12-21
- **Scope:** Latest MCP specification (`2026-07-28` and `2025-11-25`), Python MCP SDK (`mcp` v2.4.0), `claude.ai` custom connectors (web, Desktop, iPhone/iOS, Apple Watch), Claude Code, Google Antigravity (App, CLI, IDE, Remote Agents), Amazon Cognito MCP OAuth support, and zero-cost OAuth 2.1 / auth alternatives for a single-user personal MCP server.
- **Verification standard:** Every claim below is verified against first-party specifications, official vendor documentation, and live-fetched OAuth Client ID Metadata Documents (CIMDs) as of December 2026.

---

## 1. Executive Summary & Key Findings

Two widely held assumptions from 2025 are **no longer true** as of December 2026 and directly simplify `omni-pilot`'s remote MCP design:

1. **`claude.ai` custom connectors now natively support static `Authorization: Bearer <token>` / API key headers across all plans** (Free, Pro, Max, Ultra, Team, and Enterprise) — in addition to OAuth 2.1 (CIMD, DCR, and pre-registered clients) and authless endpoints. Every one of the three target clients (`claude.ai` web/iOS/Apple Watch, Claude Code, and Antigravity) now supports **Streamable HTTP + static `Authorization: Bearer <token>`** natively over HTTPS port 443.
   - Sources: [Claude Docs — Authentication for connectors](https://claude.com/docs/connectors/building/authentication.md), [Claude Docs — Add a connector that isn't in the directory](https://claude.com/docs/connectors/custom/add-unlisted.md), [Claude Help Center — Get started with custom connectors using remote MCP](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp).
2. **Amazon Cognito launched native OAuth Dynamic Client Registration (RFC 7591) AND native Client ID Metadata Documents (CIMD) on November 19, 2026**, joining RFC 8707 Resource Indicators (launched October 27, 2025) and Refresh Token Rotation (April 2025) on the **Essentials** tier — which includes an indefinite **10,000 MAU/month free tier** (USD 0/month for a single personal user). However, one critical discovery caveat remains to test live on a real user pool before relying on Cognito without a proxy: Cognito historically omitted `code_challenge_methods_supported` from `/.well-known/openid-configuration`, and `claude.ai` only auto-selects CIMD when AS metadata advertises **both** `"client_id_metadata_document_supported": true` and `"none"` in `token_endpoint_auth_methods_supported`.
   - Sources: [AWS What's New — Cognito DCR (Nov 19, 2026)](https://aws.amazon.com/about-aws/whats-new/2026/11/cognito-dynamic-client-registration/), [AWS What's New — Cognito CIMD (Nov 19, 2026)](https://aws.amazon.com/about-aws/whats-new/2026/11/cognito-client-id-metadata-documents/), [Amazon Cognito Pricing](https://aws.amazon.com/cognito/pricing/), [Claude Docs — DCR and CIMD details](https://claude.com/docs/connectors/building/authentication.md#dcr-and-cimd-details).
3. **MCP `2026-07-28` made Streamable HTTP natively stateless** (removing `Mcp-Session-Id`, the `initialize` handshake, the standalone HTTP `GET` SSE stream, and `Last-Event-ID` resumability) and **deprecated DCR (RFC 7591) in favor of CIMD**. The official Python MCP SDK (`mcp` v2.4.0, where `FastMCP` is renamed to `MCPServer`) serves **both** `2026-07-28` and `2025-11-25` clients automatically from a single `streamable_http_app()` endpoint; passing `stateless_http=True, json_response=True` makes the `2025-11-25` leg stateless and single-JSON as well, which is ideal for AWS Lambda.
   - Sources: [MCP Specification `2026-07-28` Changelog](https://modelcontextprotocol.io/specification/2026-07-28/changelog.md), [MCP Python SDK — Serving legacy clients](https://py.sdk.modelcontextprotocol.io/run/legacy-clients/index.md), [MCP Python SDK — What's new in v2](https://py.sdk.modelcontextprotocol.io/whats-new/index.md).

---

## 2. Cross-Client Compatibility Matrix

### 2.1 Transport, Protocol, Auth, and UX Comparison

| Capability | `claude.ai` (Web, Desktop, iOS, Apple Watch) | Claude Code (CLI / VS Code / Desktop Code / Cloud) | Antigravity (App, CLI, IDE, Extensions, Remote Agents) |
| :--- | :--- | :--- | :--- |
| **Remote Transport** | **Streamable HTTP** (recommended); legacy HTTP+SSE deprecated (`/sse`) | **Streamable HTTP** (`http` / `streamable-http`); legacy `sse` deprecated (auto-fallback v2.1.265+); `ws` (header-only) | **Streamable HTTP ONLY** (`serverUrl` / `url`). Legacy HTTP+SSE (`httpUrl`/`sseUrl`) **not supported** |
| **Network Origin & Port** | Anthropic cloud IPv4-only egress, **HTTPS port 443 only**, no cross-host 3xx redirects | Direct from user machine (or cloud host in cloud sessions); supports `localhost` and non-443 ports | Direct from user machine (App/CLI/IDE) or cloud (Remote Agents); HTTPS recommended |
| **MCP Protocol Revisions** | `2025-03-26`, `2025-06-18`, `2025-11-25` (auth docs); `2026-07-28` supported (e.g. MRTR elicitation) | v2 runtime (default v2.1.232+/274+) negotiates **`2026-07-28`**, auto-falls back to `<=2025-11-25` | Streamable HTTP (`2025-x` / modern) — verify `2026-07-28` negotiation on live SDK; Python `mcp` v2 serves both automatically |
| **Static Bearer / API Key Header** | **Yes (native)** — `Sign-in method: API key` (`Authorization: Bearer`, `Authorization`, `x-api-key`, `x-auth-token`, up to 4 headers; all plans) | **Yes (native)** — `--header "Authorization: Bearer ..."`, `headers` with `${VAR}` expansion, plus dynamic `headersHelper` script | **Yes (native)** — `headers` in `mcp_config.json`, `agy mcp add -H`, or App UI `+ Add extra header` |
| **OAuth 2.1 + PKCE (`S256`)** | **Yes** — RFC 9728, RFC 8414 / OIDC Discovery, RFC 8707 `resource` | **Yes** — RFC 9728, RFC 8414 / OIDC Discovery, RFC 8707 `resource`, RFC 9207 `iss` (v2 runtime) | **Yes** — RFC 9728, RFC 8414 / OIDC Discovery, RFC 8707 `resource` |
| **OAuth CIMD** | **Yes** — `https://claude.ai/oauth/mcp-oauth-client-metadata` (public, `none`); requires AS metadata to list both `client_id_metadata_document_supported: true` **and** `"none"` in `token_endpoint_auth_methods_supported` | **Yes** — `https://claude.ai/oauth/claude-code-client-metadata` (`application_type: "native"`, `none`) | **Yes (local surfaces: App/CLI/IDE 2.6.0+)** — `https://antigravity.google/oauth/client-metadata.json` (`none`). **Not supported on Remote Agents** |
| **OAuth DCR (RFC 7591)** | **Yes** (registers new client on each fresh connection) | **Yes** (with optional `--callback-port`) | **Yes** (`Google Antigravity` locally, `Google Antigravity Remote` on Remote Agents) |
| **Pre-Registered OAuth Client** | **Yes** ("Your own OAuth client": Client ID + optional secret) | **Yes** (`--client-id`, optional `--client-secret`, `--callback-port`) | **Yes** (`oauth: { clientId, clientSecret? }` in `mcp_config.json` or App UI) |
| **OAuth Redirect URI(s)** | `https://claude.ai/api/mcp/auth_callback` | `http://localhost:<port>/callback` and `http://127.0.0.1:<port>/callback` (port-agnostic match required) | Local: `https://antigravity.google/oauth-callback`<br>Remote Agents: `https://antigravity.google.com/oauth/callback` |
| **No Auth (`none`)** | **Yes** (plus Lazy Auth via HTTP `401` per protected tool) | **Yes** | **Yes** |
| **Tool Timeout** | **240 s** per tool call (10 s OAuth endpoints, 30 s refresh) | Configurable via per-server `timeout` (ms) / `MCP_TOOL_TIMEOUT` | **180 s** per tool call, **300 s** connect (configurable via `timeoutSeconds`; `-1` disables) |
| **Result Size Limits** | **~150,000 characters** | Default **25,000 tokens** (warn at 10k); text >50,000 chars saved to file (override up to 500k via `_meta["anthropic/maxResultSizeChars"]`); **16 MiB** hard HTTP ceiling | No published hard character cap in MCP docs; lazy-loads tool schemas to disk by default |
| **`readOnlyHint` Behavior** | Used to skip per-call confirmation (subject to user/org/chat settings); `destructiveHint: true` triggers confirmation | Enables **parallel execution** with other read-only tools and **automatic retry once** on dropped HTTP connection | **Not documented as bypassing approval** — MCP tools default to **Ask** in both Request Review and Auto presets |
| **Tool Approval UX** | Per-tool **Always allow** / **Needs approval** / **Blocked** (synced across web, Desktop, iOS, Apple Watch; voice `"yes"`/`"no"` on Watch) | Manual mode prompts unless matched by `mcp__<server>__*` / `mcp__<server>__<tool>` allow rule; Auto mode uses classifier; `_meta["anthropic/requiresUserInteraction"]` forces prompt | **Ask** by default; configure `mcp(server/tool)` or `mcp(server/*)` allow rules (`Deny > Ask > Allow`); Turbo auto-allows |

### 2.2 Combinations That Work Seamlessly Across ALL THREE Clients Simultaneously

| Transport + Auth Combo | `claude.ai` (Web/iOS/Watch) | Claude Code | Antigravity (App/CLI/IDE) | Antigravity Remote Agents | Best For `omni-pilot`? |
| :--- | :---: | :---: | :---: | :---: | :--- |
| **1. Streamable HTTP (stateless + JSON) + Static `Authorization: Bearer <token>`** | Works natively | Works natively (and auto-syncs if added in `claude.ai`!) | Works natively | Works natively | **Best for single-user personal MVP** (USD 0, zero IdP, zero refresh expiry on Apple Watch) |
| **2. Streamable HTTP + OAuth 2.1 with CIMD + DCR fallback** | Works natively (auto-selects CIMD if `"none"` advertised, else DCR) | Works natively (CIMD) | Works natively (CIMD) | Works natively (DCR) | **Best if OAuth 2.1 is required** (multi-user, enterprise, or future Directory listing) |
| **3. Streamable HTTP + OAuth 2.1 with Pre-Registered Client(s)** | Works (register `claude.ai` callback) | Works (needs loopback callback + `--callback-port`) | Works (register `antigravity.google` callback) | Works (register `antigravity.google.com` callback) | Viable fallback if IdP lacks CIMD/DCR, but tedious per-client manual setup |
| **4. Streamable HTTP + OAuth 2.1 with CIMD only (no DCR, no pre-reg)** | Works natively | Works natively | Works natively | **Fails** (Remote Agents does not use CIMD) | Works for all local surfaces + `claude.ai`, fails only Antigravity Remote Agents |
| **5. Legacy HTTP+SSE** | Deprecated | Deprecated | **Not supported** | **Not supported** | **Do not use** |

---

## 3. MCP Specification Status (December 2026)

### 3.1 Two Protocol Eras: `2026-07-28` vs. `2025-11-25`

The MCP specification currently spans two interoperable protocol eras ([MCP Python SDK — Protocol versions](https://py.sdk.modelcontextprotocol.io/protocol-versions/index.md), [MCP `2026-07-28` Changelog](https://modelcontextprotocol.io/specification/2026-07-28/changelog.md)):

- **Modern era (`2026-07-28`, latest):**
  - **Stateless Streamable HTTP by construction:** Removes protocol-level sessions (`Mcp-Session-Id`), the `initialize` / `notifications/initialized` handshake, the standalone HTTP `GET` SSE endpoint, `Last-Event-ID` SSE stream resumability, `ping`, and server-initiated JSON-RPC requests over SSE ([SEP-2567](https://github.com/modelcontextprotocol/modelcontextprotocol/pull/2567), [SEP-2575](https://github.com/modelcontextprotocol/modelcontextprotocol/pull/2575), [Streamable HTTP `2026-07-28`](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http.md)).
  - **Single POST endpoint + per-request metadata:** Every client JSON-RPC request is an independent HTTP `POST` carrying `Accept: application/json, text/event-stream`, required routing headers (`MCP-Protocol-Version: 2026-07-28`, `Mcp-Method`, and `Mcp-Name` for `tools/call`, `resources/read`, `prompts/get` per [SEP-2243](https://github.com/modelcontextprotocol/modelcontextprotocol/pull/2243)), and `_meta` fields (`io.modelcontextprotocol/protocolVersion`, `io.modelcontextprotocol/clientCapabilities`, optional `io.modelcontextprotocol/clientInfo`). Servers **MUST** validate header-body consistency and reject mismatches with HTTP `400` and JSON-RPC error `-32020` (`HeaderMismatch`) ([Streamable HTTP `2026-07-28` — Request Metadata](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http.md#request-metadata)).
  - **Single-JSON vs. SSE responses:** For every JSON-RPC request, the server **MUST** return either `Content-Type: application/json` (a single JSON object) or `Content-Type: text/event-stream` (a request-scoped SSE stream for progress notifications ending with the final JSON-RPC response). Clients **MUST** support both ([Streamable HTTP `2026-07-28` — Sending Messages](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http.md#sending-messages)).
  - **Discovery, Subscriptions, MRTR, and Caching:** `server/discover` replaces `initialize` for up-front version/capability probing; `subscriptions/listen` (a POST-response SSE stream) replaces HTTP `GET` for `list_changed` / resource notifications; Multi Round-Trip Requests (`resultType: "input_required"` per [SEP-2322](https://github.com/modelcontextprotocol/modelcontextprotocol/pull/2322)) replace server-initiated requests; and `tools/list` / `server/discover` results carry `ttlMs` and `cacheScope` freshness hints ([SEP-2549](https://github.com/modelcontextprotocol/modelcontextprotocol/pull/2549)).
  - **Security (`Origin` validation):** Servers **MUST** validate the `Origin` header on incoming connections to prevent DNS rebinding and return `403 Forbidden` if present and invalid ([Streamable HTTP `2026-07-28` — Security & Endpoint](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http.md#security--endpoint)).
- **Handshake era (`2025-11-25`, still widely used by existing clients):**
  - Uses `initialize` / `notifications/initialized`, optional `Mcp-Session-Id` header, optional HTTP `GET` standalone SSE stream, and request responses as either `application/json` or `text/event-stream` ([MCP `2025-11-25` Transports](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports.md)).
  - **HTTP+SSE (`2024-11-05`):** Formally classified as **Deprecated** ([Deprecated Features Registry](https://modelcontextprotocol.io/specification/2026-07-28/deprecated.md)).

### 3.2 Python MCP SDK (`mcp` v2.4.0) Serverless / Stateless Implications

The official Python SDK (`mcp` v2.4.0, released 2026-12-18; `FastMCP` renamed to `MCPServer`) handles both eras transparently ([MCP Python SDK — What's new in v2](https://py.sdk.modelcontextprotocol.io/whats-new/index.md), [Deploy & scale](https://py.sdk.modelcontextprotocol.io/run/deploy/index.md), [Serving legacy clients](https://py.sdk.modelcontextprotocol.io/run/legacy-clients/index.md)):

- **Dual-era routing out of the box:** One `mcp.streamable_http_app()` automatically routes `MCP-Protocol-Version: 2026-07-28` requests to the stateless modern handler and `2025-11-25`/older requests to the legacy handler.
- **`stateless_http=True` and `json_response=True` moved to `streamable_http_app()` / `run()`** (no longer constructor kwargs on `MCPServer(...)`).
  - `stateless_http=True` affects **only** the legacy (`<=2025-11-25`) leg (no `Mcp-Session-Id` minted, no sticky sessions needed across Lambda/containers; drops legacy server-initiated back-channel requests and notifications, which returns `405` on `GET`).
  - `json_response=True` returns single `application/json` responses instead of SSE streams, avoiding API Gateway / Lambda streaming complexity and buffering (also benchmarked at 2.2× throughput in v2.4.0: 1,230 vs. 550 calls/s).
- **Deployment gotcha (`421 Misdirected Request`):** By default, `streamable_http_app()` enables DNS-rebinding protection allowing only `localhost`/`127.0.0.1`/`[::1]` in `Host`. Deploying behind a real domain rejects every request with plain-text `421 Invalid Host header` until `TransportSecuritySettings(allowed_hosts=["mcp.example.com", "mcp.example.com:*"], ...)` (or `validate_host=False` when the gateway/proxy validates `Host`) is passed to `streamable_http_app(transport_security=...)` ([Deploy & scale — Host allowlist](https://py.sdk.modelcontextprotocol.io/run/deploy/index.md#before-anything-else-the-host-allowlist)).

### 3.3 MCP Authorization Specification (`2026-07-28` & `2025-11-25`)

Authorization is **optional** in MCP, but when implemented over HTTP it specifies an **OAuth 2.1 profile** ([Authorization `2026-07-28`](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization/index.md), [Authorization Server Discovery](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization/authorization-server-discovery.md), [Client Registration](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization/client-registration.md), [Security Considerations](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization/security-considerations.md)):

1. **Protected Resource Metadata (RFC 9728 — MUST):** Unauthenticated requests return `HTTP 401 Unauthorized` with `WWW-Authenticate: Bearer resource_metadata="<url>"` (and optional `scope="..."`). Servers **MUST** also/or serve metadata at `/.well-known/oauth-protected-resource/<mcp-path>` or `/.well-known/oauth-protected-resource`, containing `resource` (canonical MCP URL) and `authorization_servers` (at least one issuer URL).
2. **Authorization Server Metadata Discovery (RFC 8414 & OIDC Discovery 1.0 — MUST):** Clients **MUST** probe well-known endpoints in priority order:
   - For issuer URLs with a path (e.g., `https://cognito-idp.us-east-1.amazonaws.com/us-east-1_XYZ`):
     1. `https://<host>/.well-known/oauth-authorization-server/<path>`
     2. `https://<host>/.well-known/openid-configuration/<path>`
     3. `https://<host>/<path>/.well-known/openid-configuration`
   - For root issuer URLs: `/.well-known/oauth-authorization-server`, then `/.well-known/openid-configuration`.
   - **Strict issuer validation (RFC 8414 §3.3 / OIDC Discovery §4.3):** The `issuer` field in the returned metadata JSON **MUST** equal the issuer identifier used to construct the well-known URL; otherwise the client **MUST** reject the metadata.
3. **PKCE `S256` & Mandatory Metadata Check (MUST):** Clients **MUST** use PKCE `S256` and **MUST** check for `code_challenge_methods_supported` in the AS metadata (both RFC 8414 and OIDC Discovery 1.0). **If `code_challenge_methods_supported` is absent, spec-compliant MCP clients MUST refuse to proceed.**
4. **Resource Indicators (RFC 8707 — MUST):** Clients **MUST** send `resource=<canonical-mcp-uri>` (lowercase scheme/host, no fragment, ideally no trailing slash) in both `/authorize` and `/token` requests; MCP servers **MUST** verify the token's audience (`aud`) matches their own canonical URI and **MUST NOT** accept or pass through tokens minted for other resources.
5. **Issuer Identification in Auth Responses (RFC 9207 — new in `2026-07-28`, SEP-2468):** AS **SHOULD** return `iss` in authorization callbacks and advertise `authorization_response_iss_parameter_supported: true`; clients **MUST** validate a present `iss` against the recorded issuer via exact string comparison before redeeming the code.
6. **Client Registration Priority (`2026-07-28`):**
   1. **Pre-registered credentials** (if already available to the client).
   2. **Client ID Metadata Documents (CIMD)** ([draft-ietf-oauth-client-id-metadata-document-00](https://datatracker.ietf.org/doc/html/draft-ietf-oauth-client-id-metadata-document-00)) — **SHOULD** be supported by both clients and AS; advertised via `"client_id_metadata_document_supported": true`. The `client_id` is an HTTPS URL with a path hosting JSON metadata (`client_id`, `client_name`, `redirect_uris`, `token_endpoint_auth_method`, etc.).
   3. **Dynamic Client Registration (RFC 7591)** — **DEPRECATED in `2026-07-28`** ([PR #2858](https://github.com/modelcontextprotocol/modelcontextprotocol/pull/2858); earliest removal eligible on or after `2027-07-28`). Retained as **MAY** for backward compatibility; clients using DCR **MUST** now send `application_type` (`"native"` vs `"web"` per [SEP-837](https://github.com/modelcontextprotocol/modelcontextprotocol/pull/837)).
   4. Prompt user for client credentials.
7. **Token Transport & Step-Up Scopes:** Access tokens **MUST** be sent via `Authorization: Bearer <token>` and **MUST NOT** appear in URL query strings. Insufficient runtime scopes return `HTTP 403 Forbidden` with `WWW-Authenticate: Bearer error="insufficient_scope", scope="..."`.

### 3.4 Tool Annotations (`ToolAnnotations`)

Defined in [MCP `2026-07-28` Schema Reference — `ToolAnnotations`](https://modelcontextprotocol.io/specification/2026-07-28/schema.md#toolannotations) and [Tools](https://modelcontextprotocol.io/specification/2026-07-28/server/tools.md#tool):

| Property | Type | Default | Semantics |
| :--- | :--- | :--- | :--- |
| `title` | `string` | *(none)* | Human-readable display title for the tool |
| `readOnlyHint` | `boolean` | `false` | If `true`, the tool does not modify its environment |
| `destructiveHint` | `boolean` | `true` | If `true`, may perform destructive updates; if `false`, additive only. Meaningful only when `readOnlyHint == false` |
| `idempotentHint` | `boolean` | `false` | If `true`, repeated calls with identical args have no additional effect. Meaningful only when `readOnlyHint == false` |
| `openWorldHint` | `boolean` | `true` | If `true`, interacts with external open-world entities; if `false`, domain is closed |

> **Security requirement:** Clients **MUST** treat all tool annotations as **untrusted hints** unless they come from trusted servers ([MCP `2026-07-28` — Tools](https://modelcontextprotocol.io/specification/2026-07-28/server/tools.md#tool)).

---

## 4. `claude.ai` Custom Connectors (Web, Desktop, iPhone/iOS, Apple Watch)

### 4.1 Transport, Network, and Operational Limits

- **Cloud-brokered connections:** Custom connectors connect from **Anthropic's cloud infrastructure** for **every** Claude surface — `claude.ai` web, Claude Desktop, Cowork, Claude for iOS/Android, and Apple Watch — never from the user's local device ([Support — Custom connectors](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp)).
- **Strict network prerequisites:**
  - Publicly reachable on **standard HTTPS port 443** (non-443 ports such as `https://example.com:8443/mcp` are rejected).
  - **IPv4-only (`A` record required):** Hostnames with only `AAAA` records fail; every resolved IP must be globally routable (RFC 1918 `10/8`, `172.16/12`, `192.168/16`, CGNAT `100.64/10`, loopback, and link-local are blocked before any HTTP request leaves Anthropic) ([Claude Docs — Troubleshoot your connector](https://claude.com/docs/connectors/building/troubleshooting.md#hostname-resolves-to-a-private-ip)).
  - **No cross-host `3xx` redirects:** Following a redirect to a different hostname drops the `Authorization` header and breaks auth ([Troubleshoot — Redirects](https://claude.com/docs/connectors/building/troubleshooting.md#your-server-url-redirects-to-a-different-host)).
  - **WAF / Firewall:** Both the MCP server **and** any separate OAuth authorization server host must allow Anthropic's [published outbound IP ranges](https://platform.claude.com/docs/en/api/ip-addresses#outbound-ip-addresses).
- **Transport format:** **Streamable HTTP** is recommended; both single-JSON (`enableJsonResponse: true`, used in Anthropic's own [lazy-auth reference server](https://claude.com/docs/connectors/building/lazy-authentication.md)) and SSE responses work. Legacy HTTP+SSE is still supported (deprecated; URLs ending in `/sse` select SSE, or override under **Advanced > Transport**).
- **Limits & timeouts:**
  - **Tool call timeout:** **240 seconds** per tool call ([Build an MCP server for Claude](https://claude.com/docs/connectors/building.md#design-within-the-size-and-timeout-limits)).
  - **Max tool result size:** **~150,000 characters** ([Build an MCP server for Claude](https://claude.com/docs/connectors/building.md#design-within-the-size-and-timeout-limits)).
  - **OAuth endpoint timeouts:** **10 seconds** for discovery, registration, and token endpoints; **30 seconds** for refresh token requests ([Authentication — Endpoint latency](https://claude.com/docs/connectors/building/authentication.md#endpoint-latency)).
  - **Discovery metadata caching:** Cached globally per server URL for **~5 minutes** ([Lazy authentication — Discovery caching](https://claude.com/docs/connectors/building/lazy-authentication.md#allow-for-discovery-caching)).
  - **Plan limits:** Available on Free, Pro, Max, Ultra, Team, and Enterprise plans; **Free plan is limited to 1 custom connector** ([Support — Custom connectors](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp)).

### 4.2 Supported Authentication Modes & Exact OAuth Details

In **Connectors > + Add > Add custom connector** (for Free/Pro/Max/Ultra) or **Organization settings > Connectors** (Team/Enterprise), `claude.ai` supports **three** authentication modes ([Authentication for connectors](https://claude.com/docs/connectors/building/authentication.md#supported-authentication-types), [Add an unlisted connector](https://claude.com/docs/connectors/custom/add-unlisted.md#choose-authentication-settings)):

1. **Static Credentials / Request Headers (`static_headers`) — Natively Supported on All Plans:**
   - Choose **Sign-in method: `API key`** (or **Request headers** under **No sign-in** in alternate dialog layouts).
   - Under **Send as**, choose **`Authorization: Bearer`** (automatically prepends `Bearer `), **`Authorization (no prefix)`** (e.g., for `Basic ...`), or standard headers **`authorization`**, **`x-api-key`**, **`x-auth-token`**. (In dialogs showing raw **Request headers**, include the scheme explicitly, e.g., `Bearer <token>`.)
   - Up to **4 headers** can be attached (`Add extra header`). Non-standard custom header names require Anthropic approval via Claude Support.
   - Values are stored encrypted and never displayed again. **Caveat:** Auth settings and headers cannot be edited in place — rotating a static token requires **removing and re-adding** the custom connector ([Add an unlisted connector — Remove](https://claude.com/docs/connectors/custom/add-unlisted.md#remove-a-connector)).
   - Request headers can also be sent alongside OAuth (except `Authorization`, which OAuth reserves).
   - **Note:** Static headers are for custom connectors (or single-user/shared-credential setups); publishing to the **Anthropic Connectors Directory** requires OAuth 2.0 for authenticated services ([Review criteria / Submission](https://claude.com/docs/connectors/building/submission.md)).

2. **OAuth 2.1 (`OAuth` / `Sign in now`, or `Sign in when needed` for lazy auth):**
   - **Protocol conformance:** Follows MCP `2025-03-26`, `2025-06-18`, and `2025-11-25` authorization specs; always sends PKCE `S256` and RFC 8707 `resource` (canonical MCP URL); refreshes proactively up to 5 min before expiry and reactively on `401`; requires `/token` to accept `application/x-www-form-urlencoded` and return RFC 6749 `invalid_grant` on expired refresh tokens; does **not** support `client_credentials` M2M grants ([Authentication for connectors](https://claude.com/docs/connectors/building/authentication.md)).
   - **Three OAuth client identity options in the custom connector UI:**
     - **CIMD (`Claude's OAuth client (CIMD)` / `Use Claude's published identity` — recommended):**
       - Live-verified public CIMD URL: `https://claude.ai/oauth/mcp-oauth-client-metadata`
         ```json
         {
           "client_id": "https://claude.ai/oauth/mcp-oauth-client-metadata",
           "client_name": "Claude",
           "client_uri": "https://claude.ai",
           "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"],
           "grant_types": ["authorization_code", "refresh_token", "urn:ietf:params:oauth:grant-type:jwt-bearer"],
           "response_types": ["code"],
           "token_endpoint_auth_method": "none"
         }
         ```
       - Live-verified confidential CIMD URL (used on Enterprise Managed Auth / select servers when `private_key_jwt` is listed): `https://claude.ai/oauth/mcp-oauth-client-metadata/confidential_client` (`token_endpoint_auth_method: "private_key_jwt"`, `ES256`, `jwks_uri: "https://claude.ai/v1/mcp/jwks"`).
       - **Critical selection rule:** Claude normally selects CIMD **only** when AS metadata advertises **both** `"client_id_metadata_document_supported": true` **AND** `"none"` in `token_endpoint_auth_methods_supported`; otherwise it falls back to DCR ([Authentication — DCR and CIMD details](https://claude.com/docs/connectors/building/authentication.md#dcr-and-cimd-details)).
     - **DCR (`Automatic registration (DCR)` / `Register automatically`):** Uses RFC 7591 `registration_endpoint`. Note: Anthropic warns DCR registers a new client on every fresh connection.
     - **Pre-registered (`Your own OAuth client`):** User supplies `Client ID` and optional `Client secret` (public client with PKCE if secret omitted).
   - **Callback URL(s):**
     - **Authoritative redirect URI:** `https://claude.ai/api/mcp/auth_callback` (documented in [Authentication — Callback URLs](https://claude.com/docs/connectors/building/authentication.md#callback-urls) and the sole URI in Claude's live CIMD JSONs fetched on 2026-12-21).
     - **Note on `https://claude.com/api/mcp/auth_callback`:** Neither Anthropic's current connector docs nor Claude's live CIMD metadata documents currently list `https://claude.com/api/mcp/auth_callback`. If configuring a pre-registered OAuth client, `https://claude.ai/api/mcp/auth_callback` is required (adding `https://claude.com/api/mcp/auth_callback` as a secondary allowlisted URI is harmless defensive hygiene, but not required by current docs).
   - **Claude-specific OAuth quirks:**
     - Requires HTTP `401` with `WWW-Authenticate: Bearer resource_metadata="..."` (ignores `WWW-Authenticate` on `200`; returning `200` with `isError: true` will **not** start sign-in) ([Lazy authentication](https://claude.com/docs/connectors/building/lazy-authentication.md#dont-wrap-the-refusal-in-a-200-tool-error)).
     - Uses **only the first entry** in `authorization_servers` (no fallback to later entries).
     - Appends `offline_access` to requested scopes **only** when the AS metadata lists `offline_access` in `scopes_supported`.

3. **No sign-in (`none`):** Authless remote MCP server.

### 4.3 Tool UX, Mobile (iOS), and Apple Watch Behavior

- **Tool Annotations (`readOnlyHint` / `destructiveHint`) & Approvals:**
  - Anthropic states that *"Read-only tools (`readOnlyHint: true`) can run without per-call confirmation, and destructive tools (`destructiveHint: true`) can require it. Whether they do can depend on the user's settings, the organization's settings, and the conversation's permission setting"* ([Connector pre-submission checklist — Tool annotations](https://claude.com/docs/connectors/building/review-criteria.md#provide-tool-annotations)).
  - Users can approve inline (**Allow once** / **Always allow**) or pre-configure per-tool and per-category (read-only vs. write/delete) permissions (**Always allow**, **Needs approval**, **Blocked**) on the connector's page at `claude.ai/customize/connectors/yours` ([Get started with connectors](https://claude.com/docs/connectors/getting-started.md#manage-or-disconnect-a-connector)).
  - **Best practice for `omni-pilot`:** Always split read and write operations into separate tools with explicit `title`, `readOnlyHint: true` on reads, and `readOnlyHint: false` + `destructiveHint: true` (or `false` for purely additive appends) on writes.
- **Tool Count & Context Management (`Tool access`):**
  - No hard numeric tool-count limit is documented for `claude.ai`, but Anthropic recommends keeping responses concise and provides three per-conversation **Tool access** modes across web, Desktop, Cowork, and mobile (iOS & Android): **Auto** (default, best for 10–30 tools), **Always available** (<10 connectors used constantly), and **On demand** (tool search for 10+ connectors or 30+ tools) ([Support — Manage Claude's tool access](https://support.claude.com/en/articles/13730515-manage-claude-s-tool-access)).
  - Tool names should stay <=64 characters (directory checklist rule; Claude API hard limit is 128 chars including any client prefix).
- **iPhone (iOS) & Apple Watch Behavior:**
  - **Automatic cross-device sync:** Connectors configured on `claude.ai` web or Desktop automatically sync to Claude for iOS/Android and Apple Watch via the user's cloud account. Installing connectors directly on mobile is still in beta; web/Desktop remain the primary setup path ([Support — Use connectors](https://support.claude.com/en/articles/11176164-use-connectors-to-extend-claude-s-capabilities)).
  - **Apple Watch** ([Support — Use Claude for Apple Watch](https://support.claude.com/en/articles/18637277-use-claude-for-apple-watch)):
    - Requires **watchOS 26 or later** and a paired iPhone with the latest Claude for iOS (works standalone over Wi-Fi/cellular once signed in; needs iPhone nearby roughly every 14 days to re-authenticate).
    - **Remote MCP connectors work from Apple Watch** in voice conversations.
    - **Wrist approval UX:** When Claude needs permission for a connected tool, the watch shows a card with **Show details**, **Allow once**, **Always allow**, or **Decline**. Choosing **Always allow** on the watch **applies everywhere you use Claude** (account-wide). In English, Claude may also **ask out loud** for connected tools so the user can say `"yes"` or `"no"`. In chats set to **Auto**, some actions run without prompting.
    - *(Caveat: Apple Watch's built-in on-device Location/Calendar/Reminders integrations are read-only and only show Allow once / Decline — that restriction does NOT apply to remote MCP connectors, which support Always allow and writes.)*
- **Custom Connector Caveats:**
  - Custom connectors **cannot** use Anthropic's MCP file transfers (`x-mcp-file` upload/download — directory connectors only) ([Support — Custom connectors](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp), [Test your connector](https://claude.com/docs/connectors/building/testing.md)).
  - Interactive MCP Apps on custom connectors show an **Unverified** badge and lose some device features (e.g., camera) compared to Verified directory listings.

---

## 5. Claude Code Remote MCP

All facts verified from [Claude Code Docs — MCP](https://code.claude.com/docs/en/mcp.md), [Permissions](https://code.claude.com/docs/en/permissions.md), and [Permission modes](https://code.claude.com/docs/en/permission-modes.md).

### 5.1 Transport & Runtime

- **Streamable HTTP (`http` / `streamable-http`):** Recommended transport via `claude mcp add --transport http <name> <url>` or JSON `"type": "http"` (accepts `"type": "streamable-http"` as an alias; omitting `type` with `url` is a config error).
- **v2 Client Runtime (MCP `2026-07-28`):** Built on MCP TypeScript SDK 2.0 (default on Claude Code v2.1.232+ with feature flags, v2.1.274+ without). Automatically negotiates `2026-07-28` and falls back to `<=2025-11-25` for older servers. Enforces HTTPS (or loopback `http://`) for OAuth token endpoints and validates RFC 9207 `iss` in auth responses.
- **Other remote transports:** Legacy SSE (`--transport sse`, deprecated; v2.1.265+ auto-falls back from `http` to `sse`); WebSocket (`"type": "ws"`, header-only, no OAuth).

### 5.2 Authentication Modes & `claude.ai` Sync

1. **Static HTTP Headers:**
   ```bash
   claude mcp add --transport http omni-pilot https://mcp.example.com/mcp \
     --header "Authorization: Bearer ${OMNI_PILOT_MCP_TOKEN}"
   ```
   - Supports `${VAR}` and `${VAR:-default}` expansion in `url` and `headers` in `.mcp.json` / `~/.claude.json`.
   - **Important security gotcha:** Claude Code intentionally expands built-in credential env vars (such as `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `AWS_BEARER_TOKEN_BEDROCK`, `NPM_TOKEN`, `HTTPS_PROXY`) to **empty strings** in remote `url`/`headers` to prevent leaking them; always use a dedicated custom env var name (e.g., `OMNI_PILOT_MCP_TOKEN`).
   - Setting `headers.Authorization` disables OAuth fallback (a `401`/`403` reports connection failed rather than prompting OAuth).
2. **Dynamic Headers (`headersHelper`):** Shell command returning a JSON map of headers (10 s timeout); automatically re-runs once on `401`/`403` and retries the call. Requires workspace trust for project/local scopes.
3. **OAuth 2.1 (CIMD, DCR, Pre-Registered):**
   - **CIMD (automatic):** Live-verified at `https://claude.ai/oauth/claude-code-client-metadata`:
     ```json
     {
       "client_id": "https://claude.ai/oauth/claude-code-client-metadata",
       "client_name": "Claude Code",
       "client_uri": "https://claude.ai",
       "redirect_uris": ["http://localhost/callback", "http://127.0.0.1/callback"],
       "grant_types": ["authorization_code", "refresh_token"],
       "response_types": ["code"],
       "application_type": "native",
       "token_endpoint_auth_method": "none"
     }
     ```
     Uses an ephemeral loopback port (`http://localhost:<port>/callback`); AS must match loopback ports agnostically for both `localhost` and `127.0.0.1`.
   - **DCR & Pre-registered:** Automatic RFC 7591 fallback, or explicit `--client-id`, optional `--client-secret` (stored in macOS keychain / credentials store, or via `MCP_CLIENT_SECRET`), `--callback-port <PORT>`, plus `oauth.authServerMetadataUrl` and `oauth.scopes` overrides in JSON config.
   - **CLI auth UX:** `claude mcp login <name>` (supports `--no-browser` for SSH paste-callback flow), `claude mcp logout <name>`, and interactive `/mcp`.
4. **Automatic `claude.ai` Connector Sync (Zero Extra Config):**
   - When signed into Claude Code with a `claude.ai` subscription (`/login`, not an API key or Bedrock), **every custom connector added on `claude.ai` is automatically available in Claude Code** (lowest precedence below local/project/user/plugin entries; deduplicated by endpoint URL; can even add via `claude mcp add --web <name> <url>` on v2.1.330+).

### 5.3 Tool UX, `readOnlyHint`, Permissions, and Limits

- **`readOnlyHint: true` and `idempotentHint: true`:**
  - `readOnlyHint: true` lets Claude Code execute tool calls **in parallel** with other read-only calls **and** automatically **repeat a call once** if the HTTP connection drops mid-flight (`idempotentHint: true` also enables single auto-retry on dropped connections) ([Claude Code MCP — Mark tools safe to call twice](https://code.claude.com/docs/en/mcp.md#mark-tools-that-are-safe-to-call-twice)).
- **Permissions:**
  - Manual (`default`) mode prompts for MCP tool calls unless pre-approved via allow rules in `settings.json` / `/permissions`: `mcp__<server>__*` (entire server), `mcp__<server>__<tool>` (single tool), or `mcp__<server>__get_*` (prefix glob after literal `mcp__<server>__`). Deny rules also support `"mcp__*"` and `--disallowedTools` parameter matching.
  - In `auto` mode, the background classifier evaluates tool calls.
  - Servers can force human confirmation on every call (even in `auto` and `bypassPermissions`) via `_meta["anthropic/requiresUserInteraction"]: true`.
- **Limits:**
  - Output warning at **10,000 tokens**; default token ceiling **25,000 tokens** (`MAX_MCP_OUTPUT_TOKENS`); text >**50,000 chars** saved to `~/.claude/projects/.../tool-results` (raisable up to **500,000 chars** per tool via `_meta["anthropic/maxResultSizeChars"]`); hard HTTP/SSE response limit **16 MiB** post-decompression; full tool name (`mcp__<server>__<tool>`) max **128 characters** (longer tools are silently omitted); per-server `timeout` in ms (`MCP_TOOL_TIMEOUT` fallback).

---

## 6. Antigravity Remote MCP

All facts verified from [Antigravity Docs — MCP](https://antigravity.google/docs/mcp.md), [Build MCP servers](https://antigravity.google/docs/build-mcp-servers.md), and [Agent permissions](https://antigravity.google/docs/permissions.md).

### 6.1 Transport & `mcp_config.json` Format

- **Streamable HTTP ONLY for remote servers:** Legacy HTTP+SSE (`httpUrl`, `sseUrl`) is explicitly **not supported**. Use HTTPS endpoints in `serverUrl` (or `url` alias).
- **Configuration paths:**
  - Global: `~/.gemini/config/mcp_config.json`
  - Workspace: `<workspace>/.agents/mcp_config.json` (blocked in Restricted Mode until workspace is trusted)
  - Plugin: `<plugin-root>/mcp_config.json`
- **App UI & CLI:**
  - App UI: **Plugins > Installed > MCP Servers > Add MCP Server (+) > + Custom** *(note: hidden in Knowledge Work interface layout; switch **Settings > General > Interface Layout** to **Software Engineering** to manage custom MCP servers, or use CLI `/mcp`)*.
  - CLI: `agy mcp add --type http -H "Authorization: Bearer <token>" <name> <url>`, `agy mcp list|enable|disable|remove`, and interactive `/mcp`.
- **Example `mcp_config.json` (static Bearer vs. OAuth):**
  ```json
  {
    "mcpServers": {
      "omni-pilot-bearer": {
        "serverUrl": "https://mcp.example.com/mcp",
        "headers": {
          "Authorization": "Bearer YOUR_API_TOKEN"
        },
        "timeoutSeconds": 600
      },
      "omni-pilot-oauth": {
        "serverUrl": "https://mcp.example.com/mcp"
      }
    }
  }
  ```
  Optional properties: `oauth` (`{ "clientId", "clientSecret"? }`), `authProviderType` (`"google_credentials"` for trusted Google domains/`localhost`/`unix://`), `disabled`, `enabledTools`, `disabledTools`, `tools.<name>.eager` / `background`, `timeoutSeconds` (default **300 s** connect, **180 s** per tool call; `-1` disables).

### 6.2 Authentication Modes

1. **Custom Static Headers (`headers`):** Supports `Authorization: Bearer ...` and arbitrary API-key headers in `mcp_config.json`, `agy mcp add -H`, and App UI **+ Add extra header**.
2. **OAuth 2.0 + PKCE (`S256`):**
   - Discovers RFC 9728 Protected Resource Metadata (`/.well-known/oauth-protected-resource`, where `resource` **must match** the MCP server URL), then reads the **first entry** in `authorization_servers` (`/.well-known/oauth-authorization-server` or `/.well-known/openid-configuration`), and sends PKCE `S256` + RFC 8707 `resource`.
   - **Client credential resolution order:**
     1. Manual `oauth.clientId` (+ optional `oauth.clientSecret`) in `mcp_config.json` ("Your own OAuth client").
     2. **CIMD (local surfaces only: App, CLI, IDE 2.6.0+):** Live-verified at `https://antigravity.google/oauth/client-metadata.json`:
        ```json
        {
          "client_id": "https://antigravity.google/oauth/client-metadata.json",
          "client_name": "Google Antigravity",
          "client_uri": "https://antigravity.google",
          "logo_uri": "https://antigravity.google/assets/image/brand/antigravity-icon__full-color.png",
          "redirect_uris": ["https://antigravity.google/oauth-callback"],
          "grant_types": ["authorization_code", "refresh_token"],
          "response_types": ["code"],
          "token_endpoint_auth_method": "none"
        }
        ```
        Requires AS metadata to advertise `"client_id_metadata_document_supported": true`, `"code_challenge_methods_supported": ["S256"]`, and a non-empty `issuer`.
     3. **DCR (RFC 7591):** Registers dynamically via `registration_endpoint` (`client_name: "Google Antigravity"` locally; `"Google Antigravity Remote"` on Remote Agents).
   - **Redirect URIs (surface-dependent):**
     - Local surfaces (App, CLI, IDE): `https://antigravity.google/oauth-callback` (user completes browser login and copies/pastes the authorization code back into the App or CLI).
     - Remote Agents (`antigravity.google.com`): `https://antigravity.google.com/oauth/callback` (**does not use CIMD** — requires DCR or a pre-registered OAuth client).
   - Tokens are stored in `~/.gemini/antigravity/mcp_oauth_tokens.json` with automatic refresh.

### 6.3 Tool Approval UX & Runtime Behavior

- **Default to Ask (including in Auto preset):** Under both **Request Review** (default) and **Auto** permission presets, unconfigured MCP tool calls default to **Ask** (only **Turbo** auto-allows MCP tools by default) ([Agent permissions — Permission presets](https://antigravity.google/docs/permissions.md#permission-presets)).
- **Fine-grained MCP policy rules:** Configure Allow / Ask / Deny rules with strict precedence **Deny > Ask > Allow**:
  - `mcp(server/tool)` — single tool
  - `mcp(server/*)` — all tools on a server
  - `mcp(*)` — all MCP tools
  Interactive approval cards let you broaden the target (e.g., from `mcp(omni-pilot/get_summary)` to `mcp(omni-pilot/*)`) for the remainder of the turn.
- **`readOnlyHint` caveat:** Antigravity's official MCP and permissions documentation does **not** document auto-approving MCP tools based on `readOnlyHint`; users should configure explicit `mcp(omni-pilot/...)` allow rules for read-only tools if they want prompt-free invocation.
- **Lazy tool loading by default:** Antigravity caches schemas to disk under `<app-data-dir>/mcp/<serverName>/<toolName>.json` and lists only tool names in the system prompt unless `"tools": { "<tool>": { "eager": true } }` is configured. Clear, self-descriptive tool names matter on Antigravity.

---

## 7. Amazon Cognito & Zero-Cost OAuth 2.1 Alternatives (Single Personal User)

### 7.1 Amazon Cognito Status (December 2026)

Amazon Cognito underwent a major MCP-focused overhaul in 2025–2026 on its **Essentials** and **Plus** feature plans (default for new user pools; **Essentials has a permanent free tier of 10,000 MAUs/month** for direct/social sign-in — **USD 0/month** for a personal server):

| Requirement | Amazon Cognito Status (Dec 2026) | Primary AWS Source |
| :--- | :--- | :--- |
| **Dynamic Client Registration (RFC 7591)** | **Native since Nov 19, 2026** (`/oauth2/register`, open or authenticated registration, requires Managed Login, lists `registration_endpoint` in OIDC discovery doc, port-agnostic `http://localhost/callback` supported) | [Cognito DCR Developer Guide](https://docs.aws.amazon.com/cognito/latest/developerguide/cognito-user-pools-dynamic-client-registration.html), [AWS What's New](https://aws.amazon.com/about-aws/whats-new/2026/11/cognito-dynamic-client-registration/) |
| **Client ID Metadata Documents (CIMD)** | **Native since Nov 19, 2026** (up to 10 CIMD policies mapping HTTPS URL patterns like `https://claude.ai/oauth/*` and `https://antigravity.google/oauth/client-metadata.json` to a base app client; sets `client_id_metadata_document_supported: true` in OIDC discovery doc; supports port-agnostic `localhost` / loopback redirect URIs) | [Cognito CIMD Developer Guide](https://docs.aws.amazon.com/cognito/latest/developerguide/cognito-user-pools-client-id-metadata.html), [AWS What's New](https://aws.amazon.com/about-aws/whats-new/2026/11/cognito-client-id-metadata-documents/) |
| **Resource Indicators (RFC 8707)** | **Native since Oct 27, 2025** (Managed Login binds access token `aud` claim to the requested `resource` URL; custom scopes must belong to the matching resource server identifier) | [Cognito Resource Binding](https://docs.aws.amazon.com/cognito/latest/developerguide/cognito-user-pools-define-resource-servers.html), [Cognito What's New](https://docs.aws.amazon.com/cognito/latest/developerguide/cognito-whats-new.html) |
| **Refresh Token Rotation** | **Native since Apr 2025** (Essentials & Plus) | [Essentials plan features](https://docs.aws.amazon.com/cognito/latest/developerguide/feature-plans-features-essentials.html) |
| **PKCE `S256` Runtime Enforcement** | **Supported & required** for public DCR/CIMD clients | [Cognito PKCE Guide](https://docs.aws.amazon.com/cognito/latest/developerguide/using-pkce-in-authorization-code.html), [Cognito DCR Guide](https://docs.aws.amazon.com/cognito/latest/developerguide/cognito-user-pools-dynamic-client-registration.html) |
| **OIDC Discovery Metadata Gotchas (VERIFY LIVE!)** | **Caution:** Cognito serves `/.well-known/openid-configuration` (not `/.well-known/oauth-authorization-server`). Cognito historically omitted `code_challenge_methods_supported: ["S256"]`, and its Token Endpoint docs list only `client_secret_basic` and `client_secret_post` (not `"none"` in `token_endpoint_auth_methods_supported`). AWS's own docs explicitly instruct testing strict clients against your live pool's `/.well-known/openid-configuration`. | [Cognito Federation Endpoints](https://docs.aws.amazon.com/cognito/latest/developerguide/federation-endpoints.html), [Cognito Token Endpoint](https://docs.aws.amazon.com/cognito/latest/developerguide/token-endpoint.html) |
| **Pricing (1 personal user)** | **USD 0/month** indefinitely (Essentials free tier = 10,000 direct/social MAUs; avoid M2M `client_credentials`, which has no free tier) | [Amazon Cognito Pricing](https://aws.amazon.com/cognito/pricing/), [Cognito FAQs](https://aws.amazon.com/cognito/faqs/) |

> **Critical RFC 8414 §3.3 Trap With "Metadata-Only Shims":** If live-testing a Cognito Essentials pool reveals `code_challenge_methods_supported` or `"none"` is still missing from Cognito's `/.well-known/openid-configuration`, you **cannot** trivially wrap just the `.well-known` JSON on your own domain while leaving `"issuer": "https://cognito-idp.<region>.amazonaws.com/<pool-id>"` unchanged — [RFC 8414 §3.3](https://datatracker.ietf.org/doc/html/rfc8414#section-3.3) and [MCP `2026-07-28` Discovery Validation](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization/authorization-server-discovery.md#authorization-server-metadata-discovery) mandate that clients reject metadata whose `issuer` does not match the fetched host/path. A workaround must either be a full OAuth broker/proxy issuing tokens under its own issuer (as in [AWS Solutions — Guidance for Deploying MCP Servers on AWS](https://docs.aws.amazon.com/solutions/deploying-model-context-protocol-servers-on-aws/)) or use a different IdP/auth mode.

### 7.2 Zero-Cost Auth Options Compared for a Single-User Personal MCP Server

| Option | Monthly Cost (1 User) | Auth Standard | All 3 Clients Work? | Pros | Cons / Gotchas |
| :--- | :--- | :--- | :---: | :--- | :--- |
| **A. Static Bearer Token (`Authorization: Bearer <256-bit secret>`)** | **USD 0** | Static header over TLS 1.3 | **Yes** (`claude.ai`, Claude Code, Antigravity) | Zero OAuth code, zero external IdP, zero refresh-token expiry surprises on Apple Watch, instant Lambda cold starts, ~5 lines of constant-time header verification | Single shared secret (not multi-user); rotating token requires removing & re-adding `claude.ai` connector; not eligible for public Anthropic Directory listing |
| **B. Amazon Cognito (Essentials + Managed Login + CIMD/DCR)** | **USD 0** (10,000 MAU permanent free tier) | OAuth 2.1 + CIMD + DCR + RFC 8707 | **Yes** *(verify live `openid-configuration` fields first)* | 100% AWS-native alongside `omni-pilot` Lambda/S3; native CIMD + DCR + RFC 8707 since Nov 2026; passkey/MFA support | Must verify `code_challenge_methods_supported` & `"none"` on live Essentials pool; more AWS IAM/CDK boilerplate than static token |
| **C. Clerk (Hobby Plan)** | **USD 0** (50,000 MRU/app, no credit card) | OAuth 2.1 + CIMD + DCR + PKCE `S256` | **Yes** | First-class MCP OAuth docs, native CIMD + DCR toggles, automatic `offline_access` & consent screens, zero discovery hacks | External non-AWS vendor account + JWT verification against Clerk JWKS |
| **D. Auth0 (Free Plan)** | **USD 0** (25,000 MAU, no credit card) | OAuth 2.1 + CIMD + DCR + RFC 8707 | **Yes** | Mature OAuth 2.1/OIDC discovery, native CIMD + DCR support, custom domain (with card verification) | External non-AWS vendor; 1-day log retention & 2 RPS Management API limit on Free tier |
| **E. Cloudflare Zero Trust Access (Managed OAuth) or Workers (`@cloudflare/workers-oauth-provider`)** | **USD 0** (Zero Trust Free <=50 users; Workers Free 100k req/day) | OAuth 2.1 (RFC 9728/8414 at edge; `Cf-Access-Jwt-Assertion` to origin) | **Yes** | Edge-enforced OAuth/Zero Trust policies (email OTP, GitHub/Google IdP); `workers-oauth-provider` supports CIMD natively | Requires routing MCP domain through Cloudflare DNS/edge (adds hop in front of AWS Lambda) |
| **F. Self-Hosted Single-User OAuth 2.1 Shim on Existing AWS Lambda** | **USD 0** (within AWS Lambda free tier) | Full OAuth 2.1 + CIMD + RFC 9728/8414/8707/9207 | **Yes** | Full control over every discovery field, no external vendor, single AWS stack | You own OAuth security surface (PKCE, `state`, consent CSRF, signing keys, refresh token rotation, token storage) |

Primary sources for alternatives: [Amazon Cognito Pricing](https://aws.amazon.com/cognito/pricing/), [Clerk Pricing](https://clerk.com/pricing), [Clerk — How Clerk implements OAuth](https://clerk.com/docs/guides/configure/auth-strategies/oauth/how-clerk-implements-oauth.md), [Auth0 Pricing](https://auth0.com/pricing), [Auth0 — Dynamic Client Registration](https://auth0.com/docs/get-started/applications/dynamic-client-registration.md), [Auth0 — CIMD Overview](https://auth0.com/docs/get-started/auth0-overview/create-applications/cimd-overview), [Cloudflare Zero Trust Pricing](https://www.cloudflare.com/plans/zero-trust-services/), [Cloudflare — Secure MCP Servers with Access](https://developers.cloudflare.com/cloudflare-one/access-controls/ai-controls/secure-mcp-servers/index.md), [Cloudflare Workers Pricing](https://developers.cloudflare.com/workers/platform/pricing/index.md), [Cloudflare — MCP Authorization](https://developers.cloudflare.com/agents/model-context-protocol/protocol/authorization/index.md).

---

## 8. Concrete Recommendations for `omni-pilot`

1. **Transport:** Implement **Streamable HTTP** on a public **HTTPS port 443** IPv4 endpoint with **no cross-host redirects** (e.g., API Gateway HTTP API or Lambda Function URL behind a custom domain or direct AWS HTTPS endpoint), using Python MCP SDK `mcp>=2.4` (`MCPServer`) with:
   ```python
   app = mcp.streamable_http_app(
       stateless_http=True,
       json_response=True,
       transport_security=TransportSecuritySettings(
           allowed_hosts=["<your-mcp-host>"],
       ),
   )
   ```
   This simultaneously serves `2026-07-28` clients (Claude Code v2, `claude.ai` modern) and `2025-11-25` clients without sticky sessions or SSE streaming issues on Lambda.
2. **Auth (Single Personal User):**
   - **Start with Static `Authorization: Bearer <high-entropy-token>`** (e.g., 32+ random bytes compared in constant time via `hmac.compare_digest`). Because `claude.ai` custom connectors, Claude Code, and Antigravity all natively support static Bearer headers over HTTPS, this gives **100% cross-client coverage** (including iPhone and Apple Watch, and auto-sync into Claude Code via `claude.ai`) at **USD 0 cost and near-zero implementation/operational complexity**.
   - **Upgrade path if OAuth 2.1 is ever wanted (e.g., multi-user or passkey login):** First test a free **Amazon Cognito Essentials** user pool with Managed Login + CIMD policies (`https://claude.ai/oauth/*`, `https://antigravity.google/oauth/client-metadata.json`) + DCR + RFC 8707 resource server, and inspect its live `/.well-known/openid-configuration` for `code_challenge_methods_supported: ["S256"]` and `token_endpoint_auth_methods_supported` containing `"none"`. If Cognito still omits either field, **Clerk Hobby** or **Auth0 Free** (both USD 0) give spec-complete OAuth 2.1 + CIMD + DCR out of the box without maintaining a custom OAuth server.
3. **Tool Design & UX:**
   - Keep tool names short (`<=40` chars so `mcp__omni_pilot__<tool>` stays well below the 64/128-char ceilings) and self-descriptive (Antigravity lazy-loads by tool name).
   - Strictly separate read and write tools, and annotate every tool with `title`, `readOnlyHint`, `destructiveHint`, `idempotentHint`, and `openWorldHint` (`readOnlyHint: true` unlocks prompt-free reads on `claude.ai` / Watch and parallel execution + dropped-connection retry in Claude Code).
   - Keep tool responses concise (well under `claude.ai`'s ~150k-char cap and Claude Code's 25k-token / 50k-char default threshold) and tool latency well under Antigravity's 180 s / `claude.ai`'s 240 s timeouts.
   - Pre-configure `mcp(omni-pilot/<read_tool>)` allow rules in Antigravity and `mcp__omni_pilot__<read_tool>` allow rules in Claude Code for frictionless read operations.

---

## 9. Primary Sources Index

### MCP Specification & Official Python SDK
- MCP `2026-07-28` Changelog: https://modelcontextprotocol.io/specification/2026-07-28/changelog.md
- MCP `2026-07-28` Deprecated Features Registry: https://modelcontextprotocol.io/specification/2026-07-28/deprecated.md
- MCP `2026-07-28` Streamable HTTP Transport: https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http.md
- MCP `2026-07-28` Authorization Overview: https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization/index.md
- MCP `2026-07-28` Authorization Server Discovery: https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization/authorization-server-discovery.md
- MCP `2026-07-28` Client Registration (CIMD / Pre-reg / Deprecated DCR): https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization/client-registration.md
- MCP `2026-07-28` Authorization Security Considerations: https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization/security-considerations.md
- MCP `2026-07-28` Tools & Schema (`ToolAnnotations`): https://modelcontextprotocol.io/specification/2026-07-28/server/tools.md and https://modelcontextprotocol.io/specification/2026-07-28/schema.md
- MCP `2025-11-25` Transports & Authorization: https://modelcontextprotocol.io/specification/2025-11-25/basic/transports.md and https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization.md
- MCP Python SDK v2 (`mcp` v2.4.0): https://py.sdk.modelcontextprotocol.io/whats-new/index.md, https://py.sdk.modelcontextprotocol.io/protocol-versions/index.md, https://py.sdk.modelcontextprotocol.io/run/deploy/index.md, https://py.sdk.modelcontextprotocol.io/run/legacy-clients/index.md

### `claude.ai`, Claude Mobile / Apple Watch, and Claude Code
- Claude Docs — Build an MCP server for Claude: https://claude.com/docs/connectors/building.md
- Claude Docs — Authentication for connectors: https://claude.com/docs/connectors/building/authentication.md
- Claude Docs — Add a connector that isn't in the directory: https://claude.com/docs/connectors/custom/add-unlisted.md
- Claude Docs — Lazy authentication for MCP servers: https://claude.com/docs/connectors/building/lazy-authentication.md
- Claude Docs — Connector pre-submission checklist (Tool annotations): https://claude.com/docs/connectors/building/review-criteria.md
- Claude Docs — Test & Troubleshoot your connector: https://claude.com/docs/connectors/building/testing.md and https://claude.com/docs/connectors/building/troubleshooting.md
- Claude Docs — Get started with connectors: https://claude.com/docs/connectors/getting-started.md
- Live CIMD JSON (`claude.ai` public & confidential): https://claude.ai/oauth/mcp-oauth-client-metadata and https://claude.ai/oauth/mcp-oauth-client-metadata/confidential_client
- Live CIMD JSON (Claude Code): https://claude.ai/oauth/claude-code-client-metadata
- Claude Help Center — Custom connectors using remote MCP: https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp
- Claude Help Center — Use connectors to extend Claude's capabilities: https://support.claude.com/en/articles/11176164-use-connectors-to-extend-claude-s-capabilities
- Claude Help Center — Manage Claude's tool access: https://support.claude.com/en/articles/13730515-manage-claude-s-tool-access
- Claude Help Center — Use Claude for Apple Watch: https://support.claude.com/en/articles/18637277-use-claude-for-apple-watch
- Claude Code Docs — Connect Claude Code to tools via MCP: https://code.claude.com/docs/en/mcp.md
- Claude Code Docs — Configure permissions & Permission modes: https://code.claude.com/docs/en/permissions.md and https://code.claude.com/docs/en/permission-modes.md
- Anthropic Platform — Outbound IP addresses: https://platform.claude.com/docs/en/api/ip-addresses

### Google Antigravity
- Antigravity Docs — Model Context Protocol (MCP): https://antigravity.google/docs/mcp.md
- Antigravity Docs — Build MCP servers (OAuth, CIMD, DCR, Redirect URIs): https://antigravity.google/docs/build-mcp-servers.md
- Antigravity Docs — Agent permissions: https://antigravity.google/docs/permissions.md
- Live CIMD JSON (Antigravity local surfaces): https://antigravity.google/oauth/client-metadata.json

### Amazon Cognito & Zero-Cost OAuth 2.1 Alternatives
- AWS What's New — Cognito DCR (Nov 19, 2026): https://aws.amazon.com/about-aws/whats-new/2026/11/cognito-dynamic-client-registration/
- AWS What's New — Cognito CIMD (Nov 19, 2026): https://aws.amazon.com/about-aws/whats-new/2026/11/cognito-client-id-metadata-documents/
- Amazon Cognito Developer Guide — Dynamic client registration: https://docs.aws.amazon.com/cognito/latest/developerguide/cognito-user-pools-dynamic-client-registration.html
- Amazon Cognito Developer Guide — Client ID metadata documents (CIMD): https://docs.aws.amazon.com/cognito/latest/developerguide/cognito-user-pools-client-id-metadata.html
- Amazon Cognito Developer Guide — Resource binding (RFC 8707): https://docs.aws.amazon.com/cognito/latest/developerguide/cognito-user-pools-define-resource-servers.html
- Amazon Cognito Developer Guide — Federation endpoints & Token endpoint: https://docs.aws.amazon.com/cognito/latest/developerguide/federation-endpoints.html and https://docs.aws.amazon.com/cognito/latest/developerguide/token-endpoint.html
- Amazon Cognito Developer Guide — What's new & Essentials features: https://docs.aws.amazon.com/cognito/latest/developerguide/cognito-whats-new.html and https://docs.aws.amazon.com/cognito/latest/developerguide/feature-plans-features-essentials.html
- Amazon Cognito Pricing & FAQs: https://aws.amazon.com/cognito/pricing/ and https://aws.amazon.com/cognito/faqs/
- AWS Solutions — Guidance for Deploying MCP Servers on AWS: https://docs.aws.amazon.com/solutions/deploying-model-context-protocol-servers-on-aws/
- Clerk OAuth / CIMD / DCR & Pricing: https://clerk.com/docs/guides/configure/auth-strategies/oauth/how-clerk-implements-oauth.md and https://clerk.com/pricing
- Auth0 DCR / CIMD / MCP & Pricing: https://auth0.com/docs/get-started/applications/dynamic-client-registration.md, https://auth0.com/docs/get-started/auth0-overview/create-applications/cimd-overview, and https://auth0.com/pricing
- Cloudflare MCP Authorization, Access Managed OAuth & Pricing: https://developers.cloudflare.com/agents/model-context-protocol/protocol/authorization/index.md, https://developers.cloudflare.com/cloudflare-one/access-controls/ai-controls/secure-mcp-servers/index.md, https://developers.cloudflare.com/workers/platform/pricing/index.md, and https://www.cloudflare.com/plans/zero-trust-services/
