# Technical Specification: OAuth 2.1 for the Remote MCP Server

**Document Version:** 1.0
**Date:** 2026-12-29
**Status:** Approved
**Related:** `docs/specs/2026-12-23-workout-mcp-server-design.md` (BAR-147)

Terms are the ones in `CONTEXT.md`. All domains, IDs and examples here are made up.

---

## 1. Intent

The remote MCP server (`omni-pilot-server`) currently authenticates clients with static Bearer tokens whose SHA-256 fingerprints live in AWS SSM (`make mcp-token`). Gemini Web refuses static tokens and requires standard OAuth 2.1; Claude Code, Antigravity and Codex also support OAuth 2.1 natively.

This change replaces static tokens with **OAuth 2.1** (following the MCP Authorization Specification, RFC 9728 Protected Resource Metadata, and RFC 8707 Resource Indicators), using **Auth0 (Free tier)** as the Authorization Server while the Lambda stays a stateless, read-only OAuth Resource Server. Static tokens and `make mcp-token` / `make mcp-token-remove` are removed.

**Goals**

- Gemini Web connects using a pre-registered Auth0 client (`Client ID`, `Client secret`, fixed redirect URI).
- Claude Code, Antigravity and Codex connect by server URL alone via Protected Resource Metadata discovery, Dynamic Client Registration (RFC 7591) or Client ID Metadata Documents (CIMD), PKCE (`S256`), and loopback redirects.
- Only JWT access tokens signed by the configured Auth0 tenant (`RS256`), bound to this server's exact resource URL (`aud`), belonging to the single configured owner (`sub`), and carrying the `mcp:read` scope reach `/mcp`.
- The server Lambda remains stateless and read-only, with no new AWS storage and no SSM permission at all.
- Existing privacy rules stay intact: no Auth0 domain, user ID, token, claim value or raw error text ever enters git, CloudFormation outputs or logs.

**Non-goals**

- Dual authentication or keeping static SSM tokens alongside OAuth.
- Multi-user access, per-tool scopes, or RFC 7662 token introspection.
- Provisioning Auth0 via IaC (Auth0 setup is a one-time manual step documented in Section 9).
- Any change to MCP tools, answers, the ingest function, S3 layout or the Health Index.

**What would make this a failure**

- A token for another Auth0 user, another audience, an unsupported algorithm (`none`, `HS256`), a missing scope, or an expired token reaches `/mcp`.
- A transient Auth0 JWKS outage answers `401` instead of `503` (forcing connected clients to re-authenticate).
- A trailing-slash mismatch or missing RFC 9728 path breaks discovery in Gemini Web, Claude Code, Antigravity or Codex.
- Any real Auth0 domain, user `sub`, hostname or JWT appears in the public repo, stack outputs or logs.

---

## 2. Approaches

1. **Auth0 Free tier as Authorization Server, Lambda as Resource Server (picked).** Auth0 natively supports pre-registered confidential apps (Gemini Web), DCR/CIMD with ephemeral localhost callbacks (Claude Code, Antigravity, Codex), RFC 8707 `resource` → `aud` mapping, and RFC 9207 `iss` responses, all on the \$0 Free tier (up to 25,000 MAU). The Lambda stays stateless, read-only and small. Trade-off: adds one free external service outside AWS.
2. **Self-hosted OAuth 2.1 Authorization Server in AWS (Lambda + DynamoDB).** Fully self-contained in AWS, but requires ~400–600 lines of security-sensitive auth endpoints (`/register`, `/authorize`, `/token`), a login/consent UI, and write state in DynamoDB.
3. **AWS Cognito.** Stays in AWS without custom auth endpoints, but lacks native RFC 7591 Dynamic Client Registration and port-agnostic localhost redirect URIs, making local CLI/IDE clients fragile or unusable.

---

## 3. Request Flow

```
Discovery (public, no auth):
Client → API Gateway (GET/OPTIONS /.well-known/oauth-protected-resource[/mcp])
       → server function → 200 JSON metadata (or 204 CORS preflight)

MCP call (protected):
Client → API Gateway (ANY /mcp) → server function
  1. extract Authorization: Bearer <jwt>
  2. verify header (RS256 + kid), signature (cached Auth0 JWKS), iss, aud, exp, iat, sub, scope
       → 401 + WWW-Authenticate (missing / invalid / expired)
       → 403 (wrong user, or insufficient_scope)
       → 503 (JWKS unavailable and key not cached)
  3. MCP library → tool → answer
```

All metadata and challenge URLs are built from the configured `MCP_HOSTNAME` environment variable, never from the incoming `Host` header.

---

## 4. Protected Resource Metadata (RFC 9728)

The server serves identical Protected Resource Metadata at two paths:

- `/.well-known/oauth-protected-resource/mcp` (primary, RFC 9728 §3.1 path-scoped URL for `/mcp`)
- `/.well-known/oauth-protected-resource` (fallback for clients that query the origin root)

Both paths bypass token verification.

**Response to `GET`** — `200 OK`, `Content-Type: application/json`:

```json
{
  "resource": "https://mcp.example.com/mcp",
  "authorization_servers": ["https://tenant.eu.auth0.com/"],
  "scopes_supported": ["mcp:read"],
  "bearer_methods_supported": ["header"]
}
```

- `resource` is `https://<MCP_HOSTNAME>/mcp` (exact match for the Auth0 API Identifier and JWT `aud`).
- `authorization_servers` contains `[OAUTH_ISSUER]` with its trailing slash, matching Auth0's `iss` claim and OIDC/OAuth metadata character-for-character.
- Response headers include `Cache-Control: public, max-age=3600` and CORS headers (`Access-Control-Allow-Origin: *`, `Access-Control-Allow-Methods: GET, OPTIONS`, `Access-Control-Allow-Headers: MCP-Protocol-Version`) so browser-based tools such as MCP Inspector can read discovery metadata.

**Response to `OPTIONS`** — `204 No Content`, empty body, same CORS headers.

**Any other HTTP method** reaching either metadata path returns `405 Method Not Allowed` with `Allow: GET, OPTIONS`.

---

## 5. Token Verification (`src/omni_pilot_cloud/server/login.py`)

`login.py` replaces `Tokens` and `fingerprint` with `OAuthVerifier` (keeping `LoginUnavailable`). It imports nothing from the rest of `server/` and uses only the standard library plus `jwt` (`PyJWT[crypto]`).

### 5.1 Configuration

`OAuthVerifier(issuer, audience, allowed_subject, *, required_scope="mcp:read", fetch=..., now=...)`:

- `issuer`: normalized HTTPS issuer URL ending with `/` (e.g. `https://tenant.eu.auth0.com/`).
- `audience`: `https://<MCP_HOSTNAME>/mcp`.
- `allowed_subject`: the single allowed Auth0 `sub` value.
- `required_scope`: `"mcp:read"`.
- JWKS URL: `f"{issuer}.well-known/jwks.json"`.

### 5.2 JWKS Fetch & Wall-Clock Cache

- Default fetcher uses `urllib.request.urlopen` with a 5-second timeout and `Accept: application/json` (standard library; adds no third-party HTTP loggers).
- Keys are parsed via `jwt.PyJWKSet.from_dict(...)` and indexed by `kid` for signing keys (`use` is `"sig"` or absent, and `kid` is a non-empty string).
- Cache age uses the wall clock (`time.time`), never `time.monotonic`, because Lambda freezes the process between requests:
  - `KEYS_VALID_SECONDS = 3600`: a cached JWKS is valid for 1 hour.
  - `LOOK_AGAIN_SECONDS = 10`: an unknown `kid` triggers a refresh at most once every 10 seconds per Lambda instance, allowing fast key rotation without letting an attacker flood Auth0 using random `kid` values.
  - A clock that jumped backward counts as expired/long ago (matching the existing `0 <= now - timestamp < limit` guard).

### 5.3 Verification Steps

Given a bearer `token` string, `verify(token)` returns a `VerifiedClient(name=...)` or raises `AuthError(kind=...)` or `LoginUnavailable`:

1. **Unverified header pre-check (before any network call):** parse the JWT header with `jwt.get_unverified_header`. If the token is malformed, `alg != "RS256"`, or `kid` is missing/not a non-empty string, reject immediately as `invalid` (`401`) without contacting Auth0.
2. **Key lookup:**
   - If the JWKS cache is valid (`< 3600s`) and holds `kid`, use that key offline (zero network calls).
   - Otherwise, if the cache is invalid/empty or at least `10s` have passed since the last fetch attempt, fetch JWKS.
   - If the fetch fails (network/SSL error, timeout, non-200 status, invalid JSON, or unusable JWKS structure) and no valid cached key exists for `kid`, raise `LoginUnavailable` (`503`), chaining the underlying error as `__cause__` so `logs.describe` can log its kind without leaking URLs or payloads.
   - If the cache is fresh (or a successful fetch ran `< 10s` ago) and `kid` is still not found, reject as `invalid` (`401`).
3. **Cryptographic & registered claim verification (`jwt.decode`):**
   - `algorithms=["RS256"]` (strict allowlist; rejects `none`, `HS256`, etc.).
   - `issuer=issuer`, `audience=audience`, `leeway=30` (30s clock skew).
   - `options={"require": ["exp", "iat", "iss", "aud", "sub"]}`.
   - `jwt.ExpiredSignatureError` → reject as `expired` (`401`).
   - Any other `jwt.InvalidTokenError` → reject as `invalid` (`401`).
4. **Owner check:** verify `claims["sub"]` is a string and matches `allowed_subject` using `hmac.compare_digest`. Mismatch → reject as `wrong_user` (`403`).
5. **Scope check:** verify `claims.get("scope")` is a string whose whitespace-separated tokens include `required_scope` (`"mcp:read"`). Missing → reject as `missing_scope` (`403`).
6. **Client name for logs:** read `claims.get("azp")` (or `claims.get("client_id")` if `azp` is absent). If it is a string matching `[A-Za-z0-9_-]{1,64}`, use it as `client`; otherwise use `"oauth"`. Neither `sub` nor any other claim is returned or logged.

---

## 6. HTTP Handling & Logging (`src/omni_pilot_cloud/server/app.py`)

`_guarded` wraps the MCP Starlette app and intercepts two kinds of requests before the MCP library sees them:

1. **Metadata requests** (`path` in `{"/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"}`): handled directly per Section 4, setting `line["endpoint"] = "metadata"`.
2. **All other requests (`/mcp`)**: extract the single `Authorization: Bearer <token>` header via `_token(scope)` and verify via `OAuthVerifier`.

### 6.1 Error Responses & Challenges

Let `METADATA_URL = f"https://{hostname}/.well-known/oauth-protected-resource/mcp"`.

| Condition | Status | `WWW-Authenticate` header | JSON body | Log `outcome` / `reason` |
| -- | -- | -- | -- | -- |
| No Bearer token | `401` | `Bearer resource_metadata="<METADATA_URL>", scope="mcp:read"` | `{"error": "Authentication required."}` | `refused` / `missing` |
| Expired JWT | `401` | `Bearer error="invalid_token", resource_metadata="<METADATA_URL>", scope="mcp:read"` | `{"error": "Token expired."}` | `refused` / `expired` |
| Malformed / bad signature / wrong `iss` or `aud` / unknown `kid` | `401` | `Bearer error="invalid_token", resource_metadata="<METADATA_URL>", scope="mcp:read"` | `{"error": "Invalid token."}` | `refused` / `invalid` |
| Valid JWT, wrong `sub` | `403` | *(omitted)* | `{"error": "Forbidden."}` | `refused` / `wrong_user` |
| Valid JWT & `sub`, missing `mcp:read` | `403` | `Bearer error="insufficient_scope", scope="mcp:read", resource_metadata="<METADATA_URL>"` | `{"error": "Missing required scope: mcp:read."}` | `refused` / `missing_scope` |
| JWKS unavailable | `503` | *(omitted)* | `{"error": "The login keys can't be checked right now. Try again."}` | `unavailable` + `describe(cause)` |

### 6.2 Logging Invariants

- Every request still produces exactly one JSON log line with `outcome`, `status`, `bytes`, `duration_ms` (plus `client` and `tool`/`method` on authenticated `/mcp` calls, or `endpoint: "metadata"` on discovery calls).
- Log lines never contain a raw JWT, `Authorization` header, `sub`, `email`, `OAUTH_ISSUER`, JWKS URL, or raw library error text.
- `_judged` keeps `refused` and `unavailable` outcomes unchanged for 401/403/503 responses and marks `200`/`204` metadata responses as `answered` without trying to parse a JSON-RPC `method`.

---

## 7. Infrastructure, Packaging & Removals

### 7.1 Deploy Values (`infra/deploy.env.example`, `infra/omni_pilot_infra/deploy_values.py`)

Add two private values to `infra/deploy.env` (gitignored, validated on every CDK run without ever echoing values in error messages):

- `OMNI_PILOT_OAUTH_ISSUER` — Auth0 issuer URL (example placeholder in `deploy.env.example`: `YOUR_OAUTH_ISSUER`; real value e.g. `https://tenant.eu.auth0.com/`). Validated: must start with `https://`, have a valid host (with at least one dot, lowercase-normalized), have no query string or fragment, and be normalized to end with a single `/`.
- `OMNI_PILOT_OAUTH_SUBJECT` — Single allowed Auth0 user ID (example placeholder: `YOUR_OAUTH_SUBJECT`; real value e.g. `auth0|0123456789abcdef`). Validated: non-empty, no whitespace, does not start with `YOUR_`.

`infra/app.py` passes `oauth_issuer=values.oauth_issuer` and `oauth_subject=values.oauth_subject` to `OmniPilotServerStack`.

### 7.2 Server Stack (`infra/omni_pilot_infra/server_stack.py`)

- **Environment variables** added to `omni-pilot-server`: `OAUTH_ISSUER`, `OAUTH_SUBJECT` (alongside `BUCKET`, `MCP_HOSTNAME`, `MICRONUTRIENTS`).
- **IAM policy:** remove the `ssm:GetParametersByPath` statement completely. The server function's only custom IAM permission is now `s3:GetObject` on `index/*` and `archive/workouts/*`.
- **API Gateway routes** (all pointing to the existing `HttpLambdaIntegration`):
  - `ANY /mcp` (unchanged)
  - `GET /.well-known/oauth-protected-resource`
  - `OPTIONS /.well-known/oauth-protected-resource`
  - `GET /.well-known/oauth-protected-resource/mcp`
  - `OPTIONS /.well-known/oauth-protected-resource/mcp`
- **Stack outputs:** unchanged (`FunctionName`, `LogGroupName`, `AccessLogGroupName`). Neither hostname nor OAuth issuer/subject appears in outputs.

### 7.3 Handler & Dependencies

- `src/omni_pilot_cloud/server/handler.py`: remove the SSM boto3 client and `Tokens`; construct `OAuthVerifier(os.environ["OAUTH_ISSUER"], f"https://{hostname}/mcp", os.environ["OAUTH_SUBJECT"])`.
- `pyproject.toml`: declare `"pyjwt[crypto]>=2.10.0"` explicitly in `[dependency-groups].server` (both `pyjwt` and `cryptography` are already present in `uv.lock` via `mcp`, so Lambda package size does not grow).
- `infra/build.sh`: `omni_pilot_cloud/server` is already copied as a whole directory; no new module entries are needed, and `infra/tests/test_build.py` verifies every imported package is bundled for ARM64 Linux.

### 7.4 Static Token Removals

Because this server is OAuth-only, remove the static-token machinery cleanly:

- Delete `src/omni_pilot_cloud/mcp_tokens.py` and `tests_cloud/test_mcp_tokens.py`.
- Remove `TOKEN_PATH` from `src/omni_pilot_cloud/__init__.py`.
- Remove `mcp-token` and `mcp-token-remove` from `Makefile` and `src/omni_pilot_cloud/commands.py` (and their tests in `tests_cloud/test_commands.py`).
- Update `GEMINI.md` to document OAuth 2.1 login, the new deploy values, and the removed commands.

---

## 8. Checks & Verification

- **Unit tests (`tests_cloud/test_server_login.py`):**
  - Valid `RS256` JWT (both string `aud` and list `aud`), `azp` client extraction, `client_id` fallback, and `"oauth"` fallback when absent/unusual.
  - Rejections: malformed token, `alg=none`, `alg=HS256`, missing `kid`, unknown `kid`, invalid signature, expired token (including 30s leeway boundary), wrong `iss` (including missing trailing slash), wrong `aud`, missing `iat`/`exp`/`sub`, wrong `sub`, missing `mcp:read` scope.
  - Wall-clock JWKS caching: valid for 1 hour without refetching, unknown `kid` refetches at most once every 10 seconds, backward clock jump triggers refresh, default clock is `time.time`, and malformed tokens never trigger a network fetch.
  - Outage handling: network error / timeout / HTTP 500 / invalid JSON raises `LoginUnavailable` when the key isn't cached, while a valid cached key keeps working until its 1-hour TTL expires.
- **HTTP server tests (`tests_cloud/test_server_app.py`):**
  - `GET`, `OPTIONS`, and `POST` (405) on both `/.well-known/oauth-protected-resource` and `/.well-known/oauth-protected-resource/mcp` (exact JSON body, CORS, `Cache-Control`, `Host` header ignored for `resource`, clean log line).
  - `401` (missing, expired, invalid with exact `WWW-Authenticate` challenge), `403` (wrong user vs `insufficient_scope`), and `503` (JWKS outage).
  - Valid JWT reaches tools in both MCP protocol versions (`2025-11-25` and `2026-07-28`), logs `client` from `azp`, and never logs a JWT, `sub` or issuer URL.
- **Infra & packaging tests (`infra/tests/`):**
  - `test_deploy_values.py`: valid and invalid `OMNI_PILOT_OAUTH_ISSUER` and `OMNI_PILOT_OAUTH_SUBJECT`, trailing-slash normalization, and no value echoed in error messages.
  - `test_server_stack.py`: exact routes, Lambda permissions, environment variables, zero SSM IAM statements, exact resource counts, and no hostname/issuer/subject in `CfnOutput`s.
  - `test_build.py`: deterministic ARM64 Linux build with `jwt` and `cryptography` bundled and exact import checks passing.
- **Manual live verification (after `make infra-deploy STACK=OmniPilotServer`):**
  - `curl -i https://<hostname>/.well-known/oauth-protected-resource/mcp` returns `200` with the expected JSON.
  - `curl -i https://<hostname>/mcp` returns `401` with `WWW-Authenticate: Bearer resource_metadata="...", scope="mcp:read"`.
  - Connect Gemini Web (with Client ID & Secret), Claude Code, and Antigravity and run a read-only tool call (`list_workouts`).

---

## 9. One-Time Auth0 & Deployment Runbook

1. **Create an Auth0 Free tenant** (choose the **EU** region to stay close to `eu-central-1`).
2. **Lock down to your single user:**
   - Under **Authentication → Database → Username-Password-Authentication → Settings**:
     - Turn on **Disable Sign Ups**.
     - Under **Advanced**, turn on **Promote Connection to Domain Level** (required so dynamically registered `tpc_...` third-party clients inherit the login connection).
   - Under **User Management → Users**, create your single user account and copy its **user_id** (e.g. `auth0|...`) for `OMNI_PILOT_OAUTH_SUBJECT`.
   - *(Recommended)* Enable MFA or Passkeys under **Security → Multi-factor Auth**.
3. **Create the MCP API (Resource Server):**
   - Under **Applications → APIs → Create API**:
     - **Identifier:** `https://<your-hostname>/mcp`
     - **Signing Algorithm:** `RS256`
   - Under the API's **Permissions** tab, add `mcp:read`.
   - Under the API's **Settings** tab:
     - Enable **Allow Offline Access** (so clients receive refresh tokens).
     - Leave **Enable RBAC** off (so first-party apps such as Gemini Web receive `mcp:read` without extra role assignments).
     - Under **Default Permissions for Third-Party Applications**, set **User-delegated Access** to `mcp:read` and leave **Client Access** unauthorized (required for dynamically registered clients).
4. **Enable MCP / OAuth 2.1 tenant settings:**
   - Under **Settings → Advanced**:
     - Enable **Resource Parameter Compatibility Profile** (maps RFC 8707 `resource` to Auth0 `audience`).
     - Enable **Include Issuer in Authorization Responses** (RFC 9207).
     - Enable **Dynamic Client Registration (DCR)** (for Claude, Antigravity and Codex). *(Optional: after your clients have registered, you may turn DCR off; already-registered clients keep working.)*
5. **Create the Gemini Web application:**
   - Under **Applications → Applications → Create Application**, choose **Regular Web Applications**.
   - Under **Settings → Allowed Callback URLs**, paste the URL from Gemini Web's **Copy redirect URI** button.
   - Under **Settings → Advanced Settings → Grant Types**, ensure **Authorization Code** and **Refresh Token** are enabled.
   - Under the application's **APIs** tab (or the MCP API's **Application Access** tab), authorize **User-delegated Access** with `mcp:read` (leave Client / Machine-to-Machine access off).
   - Copy the **Client ID** and **Client Secret** for Gemini Web.
6. **Deploy the AWS stack:**
   - Add `OMNI_PILOT_OAUTH_ISSUER=https://<your-tenant>.eu.auth0.com/` and `OMNI_PILOT_OAUTH_SUBJECT=<your-user-id>` to `infra/deploy.env`.
   - Run `make infra-diff STACK=OmniPilotServer`, review the diff, then run `make infra-deploy STACK=OmniPilotServer`.
7. **Connect clients & clean up:**
   - Connect Gemini Web (URL + Client ID + Client Secret), Claude Code, and Antigravity.
   - Once all clients work, optionally delete the unused SSM parameters under `/omni-pilot/mcp-tokens/*` in AWS.
