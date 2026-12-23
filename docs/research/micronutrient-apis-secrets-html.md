# Micronutrient APIs, AWS Secret Isolation, and Private Mobile HTML Delivery

*Verified against primary documentation and live specs on December 23, 2026.*  
*Scope: Research for [Map: Cloud Micronutrients, MCP v2 & Retiring a-Shell](https://linear.app/knaak/issue/BAR-152/map-cloud-micronutrients-mcp-v2-and-retiring-a-shell), consistent with the `$0/month` cost goal (`$5/month` soft ceiling) and `eu-central-1` paid-account Always Free rules established in [What do AWS hosting, storage, and secrets actually cost under the current free tier?](https://linear.app/knaak/issue/BAR-129/what-do-aws-hosting-storage-and-secrets-actually-cost-under-the) and the Map 1 baseline in [Spec: Remote Personal Health MCP v1](https://linear.app/knaak/issue/BAR-144/spec-remote-personal-health-mcp-v1).*

---

## Executive Summary

1. **USDA FoodData Central & Gemini APIs (Area A):**
   - **USDA FDC** is free (CC0) and enforces a **1,000 requests/hour rolling window per API key** via `api.data.gov` (returning `X-RateLimit-Limit` and `X-RateLimit-Remaining`, and `HTTP 429` with up to a 1-hour rolling block when exceeded). Because `enricher.py` makes up to **2 search calls per uncached food** (`/v1/foods/search` has no batch-query endpoint), the hard ceiling is **500 new foods/hour** — meaning **USDA's hourly quota, not Lambda's 15-minute (900 s) timeout, is the binding bottleneck** for a cold backfill over ~500 uncached foods. Ongoing daily runs (0–10 new foods = 0–20 calls) take seconds. For fetching custom-recipe ingredients or retinol backfills by ID, `POST /v1/foods` accepts up to **20 FDC IDs per request** (20× fewer calls than `GET /v1/food/{id}`).
   - **Google Gemini API:** `gemini-flash-latest` is a rolling alias (last switched to `gemini-3-flash-preview` in Jan 2026); Google recommends pinning a stable model ID in production (e.g., `gemini-3.5-flash-lite` at `$0.30/$2.50` per 1M tokens or `gemini-3.1-flash-lite` at `$0.25/$1.50`, vs `gemini-3.8-flash` / `gemini-helium` at `$1.50/$7.50` starting Jan 1, 2027). Crucially, Google's Terms of Service forbid using Unpaid/Free services for API clients serving users in the **EEA, Switzerland, or UK**, and Free Tier inputs globally may be used for model training and human review. Moving to **Paid Tier 1** (active billing or `$5` prepay) guarantees contractual **no-training** privacy, satisfies EEA terms, unlocks higher project rate limits, and costs **<$0.10/month** ongoing (`~$0.05–$0.15` one-time for a 500-food backfill). For backfills, chunk `translate_new_foods` into **25–50 foods per call** so a single large prompt does not hit the 30-second read timeout or discard all translations on an array-length mismatch.
2. **Isolating USDA & Gemini API Keys on AWS from the `claude` IAM User (Area B):**
   - AWS's `ReadOnlyAccess` managed policy includes `ssm:Get*`, `lambda:Get*`, and `cloudformation:Get*`, but **excludes** `kms:Decrypt` and `secretsmanager:GetSecretValue`. However, the AWS-managed keys `aws/ssm` and `aws/lambda` grant decrypt access to all principals in the account, so **both SSM `SecureString` with `aws/ssm` and Lambda environment variables with `aws/lambda` return plaintext to `ReadOnlyAccess` by default**.
   - **Best `$0.00/month` option:** SSM Parameter Store Standard (`SecureString`, `aws/ssm`) under `/omni-pilot/secrets/*` with an **explicit IAM `Deny`** attached to the `claude` IAM user covering `ssm:GetParameter*` on `/omni-pilot/secrets/*` **and** `ssm:GetParametersByPath` on **every ancestor path** (`/omni-pilot/secrets`, `/omni-pilot`, `/`), because `GetParametersByPath` authorizes only against the requested path, not child parameters. Limitation: identity-side only (SSM Standard has no resource-based policy; requires maintaining `claude`'s IAM policy out-of-band).
   - **Best resource-side / CDK-managed defense-in-depth option (`$0.40/month`):** Store both API keys in **one bundled JSON secret in AWS Secrets Manager** (`$0.40/month` — cheaper than a `$1.00/month` KMS CMK!) with an explicit `Deny` on `secretsmanager:GetSecretValue` for `claude` in the secret's **resource-based policy**. Works even if `claude` is granted `*`, is immune to SSM path-hierarchy quirks, requires zero edits to the `claude` IAM user, and incurs no KMS key-rotation storage surcharge (`$1→$3/mo`).
   - **Avoid Lambda environment variables** for secrets: default `aws/lambda` exposes plaintext via `lambda:GetFunctionConfiguration`, and passing secrets via CDK leaks them into CloudFormation templates (`cloudformation:GetTemplate`).
3. **Private Mobile HTML Report Delivery on AWS (Area C):**
   - `reporter.py` produces a **~12–25 KB** self-contained HTML file (inline CSS, zero external assets) — well under Lambda's 6 MB sync payload limit and API Gateway HTTP API's 10 MB payload limit.
   - **Strongest zero-infra alternative (`$0.00/month`):** Retire AWS HTML hosting entirely and serve micronutrients via **MCP v2** into **`claude.ai` (iOS, web, Desktop, Watch)**, where Claude renders rich Markdown tables and native **Claude Artifacts** (full-screen viewable & editable in the Claude iOS app's Artifacts tab) with interactive drill-down.
   - **Strongest option if deterministic 1-tap iPhone HTML reports are kept (`~$0.00/month`):** Add a single authenticated `GET /report` route to the **existing Map 1 API Gateway HTTP API + Lambda**, reusing Map 1's `Authorization: Bearer` token (SHA-256 fingerprint in SSM), paired with a 2-action Apple Shortcut (**Get Contents of URL** with `Authorization: Bearer` header → **Quick Look**, which renders HTML natively on iPhone). Avoid **S3 presigned URLs** (bearer URLs that expire unpredictably when Lambda's temporary STS credentials rotate) and **CloudFront signed URLs/cookies** (unnecessary CDN, OAC, `us-east-1` ACM cert, and RSA/ECDSA signing-key overhead for one 20 KB file).

---

## Area A: USDA FoodData Central & Google Gemini API Limits & Pricing

### Current Codebase Call Patterns

Verified against [src/omni_pilot/enricher.py](../../src/omni_pilot/enricher.py) and [src/omni_pilot/translator.py](../../src/omni_pilot/translator.py):

| Pipeline Step | Current Endpoint & Parameters | Calls per Unit | Timeout & Retry Behavior |
|---|---|---|---|
| **Gemini translation** (`translator.py`) | `POST https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent` (`model="gemini-flash-latest"`, `temperature=0.0`, `thinkingLevel="low"`, JSON `ARRAY` of `STRING`, `x-goog-api-key` header) | **1 call for all `new_foods`** (no chunking) | `timeout=(5, 30)` s; 3 `tenacity` attempts (2–5 s backoff), skipping `ConnectionError`. Whole response discarded if `len(translations) != len(new_foods)`. |
| **USDA food search** (`enricher.py`) | `GET https://api.nal.usda.gov/fdc/v1/foods/search` (`dataType="SR Legacy,Foundation"`, `pageSize=25`, `X-Api-Key` header) | **Up to 2 calls per uncached food**: (1) full cleaned query; (2) head-words query if call 1 returned hits and `head_query != clean_query(query).lower()`. | `timeout=(5, 30)` s; single `requests.Session`; on HTTP `429`, sleeps **5 s** and retries once. |
| **USDA FDC ID fetch** (`enricher.py`) | `GET https://api.nal.usda.gov/fdc/v1/food/{fdc_id}?format=abridged` | **1 call per uncached recipe ingredient** (memoized per run) or per legacy entry missing `retinol_mcg`. | Same `_usda_get` (`timeout=(5, 30)`, one 5 s retry on `429`). |

### A1. USDA FoodData Central (`api.nal.usda.gov` / `api.data.gov`)

Verified against the [USDA FDC OpenAPI 3.0 YAML specification](https://api.nal.usda.gov/fdc/v1/yaml-spec?api_key=DEMO_KEY), the [USDA FDC API Guide](https://fdc.nal.usda.gov/api-guide), the [`api.data.gov` Developer Manual](https://api.data.gov/docs/developer-manual/), and a live header check on `GET /fdc/v1/food/171477?format=abridged`:

* **Pricing & Licensing:** Free (`CC0 1.0 Universal` license in the OpenAPI spec).
* **Rate Limits:**
  * **Registered API key (default):** **1,000 requests per hour**, enforced by `api.data.gov` (API Umbrella) across all `api.data.gov` APIs tied to that API key on a **rolling 1-hour window**. *(Note: FDC's API Guide informally describes the default as "1,000 requests per hour per IP address", whereas the underlying `api.data.gov` Developer Manual documents enforcement per API key on a rolling hourly basis. Do not assume separate Lambda egress IPs multiply quota on one API key.)*
  * **`DEMO_KEY`:** Documented as 30 requests/IP/hour and 50/IP/day in `api.data.gov` (a live FDC request on Dec 23, 2026 returned `X-Ratelimit-Limit: 10`). Never use in production.
* **Rate-Limit Headers (confirmed live):** Every API Umbrella response includes `X-RateLimit-Limit` and `X-RateLimit-Remaining` (returned as `X-Ratelimit-Limit` / `X-Ratelimit-Remaining`).
* **Burst & `HTTP 429` Behavior:** Exceeding 1,000 requests within the rolling 60-minute window returns `HTTP 429 Too Many Requests` (`API_KEY_RATE_LIMIT_EXCEEDED`), blocking the key until older requests age out of the rolling 1-hour window. For example, 500 requests at 10:15 + 500 at 10:25 blocks the key until 11:15 (when 500 slots reopen).
  * **Codebase gap:** `_usda_get`'s `time.sleep(5)` retry cannot recover from an hourly rolling-window lockout. Cloud enrichment should monitor `X-RateLimit-Remaining` and stop cleanly (e.g., at `<= 10` remaining) so partial progress is saved and remaining uncached foods are deferred to the next run or daily Ingest Check without triggering a 1-hour block.
* **Higher Limits:** Requestable directly from the USDA National Agricultural Library via the [FoodData Central Contact Form](https://nal.altarama.com/reft100.aspx?key=FoodData).
* **Batching & Endpoint Limits (from official OpenAPI spec):**
  * **`POST /v1/foods` (and `GET /v1/foods`):** Fetches multiple foods by ID in a single request, capped at **`maxItems: 20` FDC IDs per call** (`FoodsCriteria.fdcIds`, `minItems: 1`, `maxItems: 20`) — a **20× quota reduction** for fetching multiple custom-recipe ingredients or running ID backfills. Invalid or missing FDC IDs are silently omitted from the JSON array (unlike `GET /v1/food/{id}`, which returns `404`). The optional `nutrients` filter is capped at `maxItems: 25`, so `omni_pilot` (which extracts 39 micronutrients in `USDA_NUTRIENT_MAP` plus 4 macros = 43 nutrient numbers) must omit `nutrients` and pass `"format": "abridged"`.
  * **`GET` / `POST /v1/foods/search`:** Accepts a single `query` string per request (`pageSize` 1–200, default 50). There is **no multi-query batch search endpoint**.

#### Throughput vs. Lambda 15-Minute (900 s) Limit

| Scenario | Uncached Foods | USDA Requests (≤2/food) | Est. Serial Wall Time (~0.4–0.8 s/req) | Bottleneck |
|---|---|---|---|---|
| **Daily ongoing export** | 0–10 | 0–20 (0–2% of hourly quota) | ~1–16 s | None — finishes easily in one Lambda run |
| **Moderate catch-up** | 50–100 | 100–200 (10–20% of hourly quota) | ~40–160 s (~1–3 min) | None — fits comfortably in Lambda |
| **Cold historical backfill (450 foods)** | 450 | ≤900 (90% of hourly quota) | ~6–12 min | Fits in 1 hour & 1 Lambda run (with margin) |
| **Cold historical backfill (800 foods)** | 800 | ≤1,600 (**exceeds 1,000/hr**) | ~11–21 min | **USDA 1,000 req/hr quota** (hits `429` after ~500 foods in ~7–13 min) |

**Key takeaway:** For cold backfills above ~450 uncached foods, **USDA's 1,000 req/hr limit (500 foods/hr), not Lambda's 15-minute execution timeout**, is the primary constraint. In practice, because `food_db.json` in S3 already caches previously analyzed foods, only genuinely uncached historical foods need USDA calls; persisting `food_db.json` periodically (or capping per-invocation USDA calls at e.g. 400–800 and letting the next scheduled run finish) avoids both Lambda timeouts and 1-hour lockouts.

---

### A2. Google Gemini API (`generativelanguage.googleapis.com`)

Verified directly against official Google AI docs (`*.md.txt` endpoints on `ai.google.dev` and `aistudio.google.com`) and the [Gemini API Additional Terms of Service](https://ai.google.dev/gemini-api/terms) on December 23, 2026:

#### Model Alias (`gemini-flash-latest`) & Current December 2026 Lineup

* **`gemini-flash-latest` behavior:** Per [Gemini Models](https://ai.google.dev/gemini-api/docs/models#model-versions), `-latest` aliases hot-swap automatically to new releases (stable, preview, or experimental) with 2 weeks' email notice. Google recommends **pinning a specific stable model ID** in production so latency, thinking defaults, and token prices do not shift silently.
* **Current alias target:** Per the [Gemini API Release Notes](https://ai.google.dev/gemini-api/docs/changelog), `gemini-flash-latest` was last switched to `gemini-3-flash-preview` (Jan 21, 2026). Separately, `gemini-2.5-flash` was deprecated and automatically routes to `gemini-3.5-flash-lite` as of Dec 1, 2026 ([Deprecations](https://ai.google.dev/gemini-api/docs/deprecations)).
* **Pricing & capabilities of current Flash / Flash-Lite / Helium models** (per 1M tokens, USD; verified from [Pricing](https://ai.google.dev/gemini-api/docs/pricing) & [Thinking](https://ai.google.dev/gemini-api/docs/thinking)):

| Model ID | Status (Dec 2026) | Context / Max Output | `thinkingLevel` Options (Default) | Free Tier | Paid Standard (In / Out incl. thinking) | Paid Batch (50% off) |
|---|---|---|---|---|---|---|
| `gemini-3.1-flash-lite` | Stable (translation-optimized) | 1M / 64K | `minimal` *(def.)*, `low`, `medium`, `high` | Yes | `$0.25` / `$1.50` | `$0.125` / `$0.75` |
| `gemini-3.5-flash-lite` | Stable (recommended low-cost) | 1M / 64K | `minimal` *(def.)*, `low`, `medium`, `high` | Yes | `$0.30` / `$2.50` | `$0.15` / `$1.25` |
| `gemini-3-flash-preview` | Preview (`gemini-flash-latest`) | 1M / 64K | `minimal`, `low`, `medium`, `high` *(def.)* | Yes | `$0.50` / `$3.00` | `$0.25` / `$1.50` |
| `gemini-3.6-flash` | Stable (prev. Flash) | 1M / 64K | `minimal`, `low`, `medium` *(def.)*, `high` | Yes | `$0.75` / `$3.75` (`$1.50` / `$7.50` Jan 1, 2027) | 50% off |
| `gemini-3.8-flash` | Stable (top Flash) | 1M / 64K | `low`, `medium` *(def.)*, `high` | Yes | `$0.75` / `$3.75` (`$1.50` / `$7.50` Jan 1, 2027) | 50% off |
| `gemini-helium` | GA (Dec 18, 2026; default general-purpose) | 1M unified / 64K *(def.)* | `minimal`, `low`, `medium`, `high` *(def.)*, `xhigh` | Yes | `$1.50` / `$7.50` | `$0.75` / `$3.75` |

*Note: All tokens processed — including internal thinking tokens — are billed at the output token rate. Every model above supports `responseMimeType: "application/json"`, `responseSchema`, and `thinkingConfig.thinkingLevel: "low"` (which `translator.py` currently sends); `gemini-3.5-flash-lite` and `gemini-3.1-flash-lite` also default to `minimal` thinking for lowest latency.*

#### Rate Limits & Usage Tiers

Verified from [Gemini API Rate Limits](https://ai.google.dev/gemini-api/docs/rate-limits):

* **Dimensions:** Enforced **per Google Cloud project** (not per API key) across **RPM** (requests/minute), **TPM** (input tokens/minute; cached tokens count 1:1), and **RPD** (requests/day, resetting at midnight Pacific Time). Exceeding any limit returns `HTTP 429 RESOURCE_EXHAUSTED`.
* **No static global text-model RPM/TPM/RPD table:** Google no longer publishes fixed static per-model RPM/TPM/RPD tables for text models in docs; exact active quotas are dynamic by project and tier and must be inspected in the [Google AI Studio Rate Limit Dashboard](https://aistudio.google.com/rate-limit).
* **Usage tiers & spend caps:**
  * **Free:** Active project (no billing); lower restricted quotas, no guaranteed capacity.
  * **Tier 1 (Paid):** Active Cloud Billing account (Postpay) or minimum Prepay purchase (usually **`$5`**). Rolling **10-minute spend rate limit: `$10`**; billing tier cap: `$250`. Batch API enqueued token cap: **3M** (`3.8-flash`/`3.6-flash`/`helium`) to **10M** (`3.5-flash-lite`/`3.1-flash-lite`).
  * **Tier 2:** `$100` Prepay (immediate) or `$100` cumulative Postpay + 3 days (`$200` / 10-min spend limit, `$2,000` cap).
  * **Tier 3:** `$1,000` Prepay or `$1,000` Postpay + 30 days (`$200` / 10-min spend limit, `$20k–$100k+` cap).

#### Data Privacy & EEA / Germany Legal Requirement (Critical for Personal Food Logs)

Verified verbatim from the [Gemini API Additional Terms of Service](https://ai.google.dev/gemini-api/terms):

* **Unpaid Services (Free Tier):** Google uses submitted inputs and generated responses to provide, improve, and develop Google products and machine learning technologies, and **human reviewers may read, annotate, and process** inputs and outputs. Google explicitly warns: *"Do not submit sensitive, confidential, or personal information to the Unpaid Services."*
* **Paid Services (Cloud Project with active billing account):** Google **does not** use prompts, system instructions, or responses to improve its products; data is retained only temporarily for abuse/Prohibited Use Policy enforcement and legal compliance.
* **EEA, Switzerland, and UK clauses:** While the Terms apply Paid Services data-handling rules to users in the EEA/Switzerland/UK even on unpaid quota, the Use Restrictions section simultaneously mandates: **"You may use only Paid Services when making API Clients available to users in the European Economic Area, Switzerland, or the United Kingdom."**
* **Cost of Paid Tier 1 for Omni Pilot:**
  * `GEMINI_PROMPT_TEMPLATE` is ~2,950 characters (~750–800 input tokens).
  * **Ongoing daily run (1–10 new foods):** ~850 input + ~500–1,000 output/thinking tokens → **`~$0.001–$0.003` per run** on `gemini-3.5-flash-lite` / `gemini-3.1-flash-lite` (**`$0.03–$0.09/month`** even if run daily), or **`~$0.002–$0.004` per run** on `gemini-3-flash-preview` (**`$0.06–$0.12/month`**). Even on `gemini-helium` / `gemini-3.8-flash` (`$1.50/$7.50`), daily use is **`~$0.15–$0.27/month`**.
  * **Cold backfill (500 uncached foods, chunked into 10–20 batches):** ~15k–25k input + ~20k–40k output/thinking tokens → **`~$0.05–$0.12` one-time** on `gemini-3.5-flash-lite` / `gemini-3-flash-preview`.
  * **Verdict:** Use **Paid Tier 1** (link billing or `$5` prepay) and pin a stable Flash-Lite/Flash model (e.g., `gemini-3.5-flash-lite` or `gemini-3.1-flash-lite`, testing translation quality against `gemini-3-flash-preview`). Paying pennies per year eliminates all Free-Tier training/human-review risk, complies cleanly with EEA terms, and unlocks production rate limits.

#### Batching & Latency Constraint in `translator.py`

* `translator.py` sends the entire `new_foods` list in one request with `timeout=(5, 30)` s and rejects the entire response if `len(translations) != len(new_foods)`.
* Although `65,536` output tokens easily fits thousands of food strings, sending 200–500 foods in one synchronous call risks exceeding the **30 s read timeout** (especially with thinking enabled) and amplifies array-length mismatch retries (one skipped or merged item discards all 500 translations).
* **Recommendation:** Chunk translation requests into batches of **25–50 foods per call** (each ~5–15 s, well inside the 30 s read timeout and easy to retry independently; 500 foods = 10–20 sequential calls ≈ 1.5–4 min total).

---

## Area B: Isolating Plaintext USDA & Gemini API Keys on AWS (`eu-central-1`)

### Threat Model & `ReadOnlyAccess` Baseline

From [How should remote MCP authentication, IAM boundaries, and secrets work?](https://linear.app/knaak/issue/BAR-132/how-should-remote-mcp-authentication-iam-boundaries-and-secrets-work), Map 1 avoided storing plaintext MCP Bearer tokens in SSM because the `claude` IAM user powering the AWS connector can read SSM parameters. Map 2 must store **plaintext** USDA and Gemini API keys so the enrichment Lambda can send outbound API requests, without `claude` being able to read them from any chat session.

Verified directly against AWS's [ReadOnlyAccess Managed Policy Reference](https://docs.aws.amazon.com/aws-managed-policy/latest/reference/ReadOnlyAccess.html) and [IAM Policy Evaluation Logic](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_policies_evaluation-logic.html):

| Service | Actions Granted by AWS `ReadOnlyAccess` | Can `ReadOnlyAccess` Read Plaintext by Default? |
|---|---|---|
| **SSM Parameter Store** | `ssm:Describe*`, `ssm:Get*`, `ssm:List*` | **YES** for `String` and for `SecureString` encrypted with default **`aws/ssm`** (AWS managed key grants `kms:Decrypt` to all account principals). **NO** for `SecureString` encrypted with a **CMK** (lacks `kms:Decrypt`). |
| **AWS Lambda** | `lambda:Get*`, `lambda:List*` | **YES** for env vars encrypted with default **`aws/lambda`** (`GetFunction` / `GetFunctionConfiguration` return plaintext `Environment.Variables`). **NO** if encrypted with a **CMK** (lacks `kms:Decrypt`). |
| **AWS CloudFormation** | `cloudformation:Describe*`, `Get*`, `List*` | **YES** if secrets are passed directly into CDK/CloudFormation properties (`GetTemplate` returns template plaintext). |
| **AWS Secrets Manager** | `secretsmanager:Describe*`, `GetResourcePolicy`, `List*` | **NO** — `secretsmanager:GetSecretValue` and `BatchGetSecretValue` are intentionally **omitted** from `ReadOnlyAccess`. |
| **AWS KMS** | `kms:Describe*`, `kms:Get*`, `kms:List*` | **NO** — `kms:Decrypt` is **omitted** from `ReadOnlyAccess`. |

Per [IAM Policy Evaluation Logic](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_policies_evaluation-logic.html), an **explicit `Deny`** in *any* applicable policy (identity-based policy, resource-based policy, KMS key policy, permissions boundary, or SCP) **always overrides** any `Allow` statement.

### Option-by-Option Analysis

#### Option 1: SSM Parameter Store Standard (`SecureString`, default `aws/ssm`) + Explicit IAM `Deny` on `claude` — **`$0.00/month`**

* **Pricing (`eu-central-1`):** Standard parameters are `$0.00` ([SSM Pricing](https://aws.amazon.com/systems-manager/pricing/)); `aws/ssm` has `$0.00` key fee; `GetParameter(WithDecryption=True)` uses 1 KMS `Decrypt` call per read against the **20,000 requests/month Always Free** tier (then `$0.03/10,000`). Caching in Lambda module/INIT scope keeps monthly KMS calls near zero (`$0.00/mo`).
* **Critical AWS Gotcha #1 — `aws/ssm` key policy cannot be edited:** Per [Restricting Decryption of `SecureString` Parameter Values](https://docs.aws.amazon.com/systems-manager/latest/userguide/ps-restrict-decryption.html), `aws/ssm` grants `Decrypt` to all IAM principals in the account and does not allow custom key policies.
* **Critical AWS Gotcha #2 — SSM Standard has no resource-based policy:** Per [`PutResourcePolicy` API Reference](https://docs.aws.amazon.com/systems-manager/latest/APIReference/API_PutResourcePolicy.html), SSM resource policies for parameters require the **Advanced** tier (`$0.05/parameter/mo` + API charges) and a **CMK**, and exist solely for cross-account sharing via AWS RAM — not intra-account `Deny`.
* **Critical AWS Gotcha #3 — `GetParametersByPath` ancestor-path bypass:** Per [How Parameter Store Authorizes Parameter Retrieval](https://docs.aws.amazon.com/systems-manager/latest/userguide/ps-retrieval-authorization.html), `GetParametersByPath` authorizes **only against the path requested**, *not* the child parameters returned. Denying `ssm:GetParameter*` on `/omni-pilot/secrets/*` does **not** stop `aws ssm get-parameters-by-path --path /omni-pilot --recursive` or `--path / --recursive` from returning `/omni-pilot/secrets/usda_api_key`!
* **Required IAM `Deny` policy on the `claude` IAM user** (per [Restricting Access to Specific Parameters and Paths](https://docs.aws.amazon.com/systems-manager/latest/userguide/ps-restrict-parameter-access.html)):
  1. Deny `ssm:GetParameter*` (`GetParameter`, `GetParameters`, `GetParameterHistory`, `GetParametersByPath`) on `arn:aws:ssm:eu-central-1:111122223333:parameter/omni-pilot/secrets/*` and `.../parameter/omni-pilot/secrets`.
  2. Deny `ssm:GetParametersByPath` on **every ancestor path**: `.../parameter/omni-pilot/secrets`, `.../parameter/omni-pilot`, and `.../parameter/` (or `Resource: "*"` for `ssm:GetParametersByPath`).
  3. *(Optional belt-and-suspenders)* Deny `kms:Decrypt` on the account's `aws/ssm` key ARN in `claude`'s IAM policy (blocks `claude` from decrypting *any* `aws/ssm` `SecureString` parameter).
* **Trade-off:** Truly `$0.00/month`, but **identity-side only** — enforcement depends on keeping the out-of-band `Deny` policy attached to `claude` (not self-defending inside CDK if another read-only user is ever created or `claude`'s policies are modified).

#### Option 2: SSM Parameter Store Standard (`SecureString`) + Customer-Managed KMS Key (CMK) — **`$1.00/month`**

* **Pricing (`eu-central-1`):** **`$1.00/month`** per symmetric CMK (prorated hourly; [KMS Pricing](https://aws.amazon.com/kms/pricing/)). API calls use the **20,000/month Always Free** symmetric quota (`$0.00` with Lambda caching).
  * **Rotation cost trap:** Enabling automatic or on-demand rotation on a CMK adds `+$1.00/month` on the 1st rotation and another `+$1.00/month` on the 2nd rotation (capped at `$3.00/month` per rotated key). Keep automatic rotation **disabled** for static third-party API keys to hold the cost at `$1.00/month`.
* **Security (Resource-Side Enforcement):** Per [Restricting Decryption](https://docs.aws.amazon.com/systems-manager/latest/userguide/ps-restrict-decryption.html), *every* Parameter Store retrieval path (`GetParameter`, `GetParameters`, `GetParametersByPath` even from `/`, `GetParameterHistory`) requires `kms:Decrypt` on the encrypting CMK when `WithDecryption=true`.
  * Under `ReadOnlyAccess` (no `kms:Decrypt`), `claude` is **implicitly denied** automatically.
  * Even if `claude` were granted `ssm:*` and `kms:*` (`AdministratorAccess` IAM policy), adding an **explicit `Deny`** statement in the **CMK's key policy** (`Principal: { AWS: "arn:aws:iam::111122223333:user/claude" }`, `Action: "kms:Decrypt"`, `Resource: "*"`) — or omitting `kms:Decrypt` from the `:root` delegation statement and granting it only to the Lambda execution role — blocks decryption unconditionally ([KMS Key Policy Overview](https://docs.aws.amazon.com/kms/latest/developerguide/key-policy-overview.html)).
  * *Note:* `claude` can still list parameter names/metadata (not encrypted) and fetch ciphertext bytes (`WithDecryption=false`), never plaintext.
* **Trade-off:** 100% CDK-managed with zero edits to the `claude` IAM user and immune to `GetParametersByPath` bypasses, but costs `$1.00/month` — **more expensive than AWS Secrets Manager** when bundling both keys into one JSON secret (Option 3).

#### Option 3: AWS Secrets Manager (`$0.40/month` bundled or `$0.80/month` for 2 secrets)

* **Pricing (`eu-central-1`):** **`$0.40/secret/month`** + `$0.05` per 10,000 API calls ([Secrets Manager Pricing](https://aws.amazon.com/secrets-manager/pricing/); no Always Free tier on existing paid accounts). Uses the free default `aws/secretsmanager` key (`$0.00` key fee).
  * **1 bundled JSON secret** (`{"usda_api_key": "...", "gemini_api_key": "..."}`, max 64 KB) = **`$0.40/month`** + `<$0.001` API calls (with Lambda module-scope caching).
  * **2 separate secrets** = **`$0.80/month`** + `<$0.001` API calls.
* **Security (Two Independent Layers of Protection):**
  1. **Built-in `ReadOnlyAccess` isolation:** `secretsmanager:GetSecretValue` is **not** in `ReadOnlyAccess` — `claude` is implicitly denied without any IAM changes.
  2. **Native resource-based policy explicit `Deny`:** Per [Determine Who Has Permissions to Secrets](https://docs.aws.amazon.com/secretsmanager/latest/userguide/determine-acccess_examine-iam-policies.html) and [Resource-Based Policies](https://docs.aws.amazon.com/secretsmanager/latest/userguide/auth-and-access_resource-policies.html), Secrets Manager attaches resource policies directly to each secret (supported natively in CDK via `secret.add_to_resource_policy(...)`). An explicit `Deny` on `secretsmanager:GetSecretValue` for `arn:aws:iam::111122223333:user/claude` (or `Principal: "*"` with `ArnNotEquals` allowlisting only the Lambda execution role and human admin) overrides even `*` IAM policies!
* **Trade-off:** Cheaper than a KMS CMK (`$0.40/mo` bundled or `$0.80/mo` split vs `$1.00/mo`), fully CDK-managed on the resource itself (zero edits to `claude`), immune to SSM path-hierarchy pitfalls, and updating API keys never triggers KMS key-rotation storage charges (`$1→$3/mo`). Only downside vs Option 1: `$0.40/mo` fixed monthly charge vs `$0.00/mo` (well inside the `$5/mo` budget ceiling).

#### Option 4: Lambda Environment Variables (Default `aws/lambda` `$0` vs. CMK `$1.00/month`) — **Not Recommended**

* **Default `aws/lambda` key (`$0.00/mo`):** Per [Securing Lambda Environment Variables](https://docs.aws.amazon.com/lambda/latest/dg/configuration-envvars-encryption.html), *"No AWS KMS permissions are required for your user or the function's execution role to use the default encryption key."* Because `ReadOnlyAccess` includes `lambda:Get*` (`lambda:GetFunction`, `lambda:GetFunctionConfiguration`), **`claude` receives plaintext environment variables immediately** unless you add an explicit IAM `Deny` on `kms:Decrypt` for `aws/lambda` (or deny `lambda:GetFunction*`, which breaks inspecting Lambda configuration during debugging).
* **Customer-Managed KMS Key (`$1.00/mo`):** Prevents callers without `kms:Decrypt` from viewing plaintext via `GetFunctionConfiguration` (Lambda returns an `Environment.Error` with `KMSAccessDeniedException` instead of plaintext values).
* **Fatal IaC & Best-Practice Drawbacks:**
  1. **CloudFormation template leak:** If API keys are passed into `lambda_.Function(environment={...})` in CDK, they are written in plaintext to the CloudFormation template — readable by `ReadOnlyAccess` via `cloudformation:GetTemplate`! Avoiding this requires either CloudFormation dynamic references (`{{resolve:ssm-secure:...}}` / `{{resolve:secretsmanager:...}}`, which still store the secret in SSM/Secrets Manager anyway) or manual out-of-band CLI edits (`update-function-configuration`) that CDK overwrites on the next deploy.
  2. AWS's own [Lambda Environment Variables docs](https://docs.aws.amazon.com/lambda/latest/dg/configuration-envvars.html) explicitly warn against storing API keys in environment variables (and total env-var size is capped at 4 KB).

### Secret-Isolation Comparison Table (`eu-central-1`, Existing Paid Account)

| Option | Monthly Cost | Blocks `ReadOnlyAccess` by Default? | Blocks Even If `claude` Has `*` IAM? | Resource-Side (CDK-Managed)? | Key Gotchas |
|---|---|---|---|---|---|
| **1. SSM Standard (`SecureString`, `aws/ssm`) + IAM `Deny` on `claude`** | **`$0.00`** *(20k KMS free)* | **No** (`aws/ssm` allows all account principals) | **Yes** *(if identity `Deny` stays attached)* | **No** (must edit `claude` IAM user out-of-band) | **Must deny `ssm:GetParametersByPath` on every ancestor path** (`/omni-pilot/secrets`, `/omni-pilot`, `/`); SSM Standard has no resource policy. |
| **2. SSM Standard (`SecureString`) + KMS CMK** | **`$1.00`** *(off rotation; up to `$3.00` if rotated)* | **Yes** (`ReadOnlyAccess` lacks `kms:Decrypt`) | **Yes** (explicit `Deny` in CMK key policy) | **Yes** | More expensive than Secrets Manager; remember to disable CMK auto-rotation; parameter metadata stays visible. |
| **3. Secrets Manager (1 JSON secret / 2 secrets) + resource policy `Deny`** | **`$0.40`** *(1 JSON)* / **`$0.80`** *(2)* | **Yes** (`ReadOnlyAccess` omits `GetSecretValue`) | **Yes** (explicit `Deny` in secret resource policy) | **Yes** | Fixed `$0.40/mo` floor (no Always Free); best security-per-dollar if `$0.40/mo` is acceptable. |
| **4a. Lambda Env Vars (default `aws/lambda`)** | `$0.00` | **No** (`lambda:GetFunction*` returns plaintext!) | **No** (unless `kms:Decrypt` on `aws/lambda` denied on `claude`) | **No** | AWS advises against secrets in env vars; **leaks in CloudFormation template** (`cloudformation:GetTemplate`) if set in CDK. |
| **4b. Lambda Env Vars + KMS CMK** | `$1.00` | **Yes** (`KMSAccessDeniedException` on env vars) | **Yes** (CMK key policy `Deny`) | Partial (still leaks in CFN unless set out-of-band) | Same `$1.00/mo` cost as Option 2 with worse CDK/CFN ergonomics and 4 KB limit. |

**Recommendation for Map 2 grilling:**
* Choose **Option 3 (1 bundled JSON secret in AWS Secrets Manager at `$0.40/month` with explicit `Deny` resource policy)** if spending `$0.40/month` is acceptable — it is cheaper than a KMS CMK, enforces isolation at the resource level in CDK without touching the external `claude` IAM user, and avoids SSM `GetParametersByPath` misconfiguration risk.
* Choose **Option 1 (SSM Standard `SecureString` + explicit IAM `Deny` on `claude` covering `/omni-pilot/secrets/*` and all ancestor paths for `GetParametersByPath`, plus optional `kms:Decrypt` deny on `aws/ssm`)** if strict `$0.00/month` is preferred — and verify with live `aws ssm get-parameter` and `get-parameters-by-path --path / --recursive` tests as `claude`.

---

## Area C: Private Mobile HTML Report Delivery on AWS

### Context & Payload Sizing

* From [src/omni_pilot/reporter.py](../../src/omni_pilot/reporter.py): `HTML_TEMPLATE` renders a **single self-contained HTML document** with inline CSS and zero external scripts, stylesheets, or images. Typical output size is **~12–25 KB** (~5 KB boilerplate/CSS + ~35 nutrient rows + footnotes + warnings + custom foods).
* From [Spec: Remote Personal Health MCP v1](https://linear.app/knaak/issue/BAR-144/spec-remote-personal-health-mcp-v1): Map 1 already runs **Custom Domain → API Gateway HTTP API → `server` Lambda** with `Authorization: Bearer` tokens whose SHA-256 fingerprints live in SSM Parameter Store (`eu-central-1`).
* Verified AWS limits:
  * **API Gateway HTTP API:** **10 MB** max payload size, **30 seconds** max integration timeout ([HTTP API Quotas](https://docs.aws.amazon.com/apigateway/latest/developerguide/http-api-quotas.html)); `$1.20 / 1M` requests in `eu-central-1` (effectively `$0.00/mo` for personal use).
  * **Lambda synchronous invocation:** **6 MB** max response payload (`BUFFERED`), 1M requests + 400k GB-s Always Free.
  * A ~20 KB HTML file uses **<0.4%** of both limits.

### Option-by-Option Analysis

#### Option 1: Authenticated Route on Existing API Gateway HTTP API + Lambda (`GET /report`) — **`~$0.00/month`**

* **How it works:** Add `GET /report` (optionally with `?days=7` or `?start=...&end=...`) to the existing Map 1 HTTP API and `server` Lambda (either serving a pre-rendered HTML object from private S3 or rendering on demand in <100 ms from the cached SQLite Health Index in `/tmp`). Reuse Map 1's `Authorization: Bearer` SHA-256 fingerprint check (`401` on missing/invalid token) and return `Content-Type: text/html; charset=utf-8` with `Cache-Control: no-store`.
* **iPhone UX & Safari constraint:** Mobile Safari does **not** let a user bookmark attach a custom `Authorization: Bearer` HTTP header natively (and putting a long-lived Bearer token in a `?token=` URL leaks it into Safari history, iCloud sync, and API Gateway access logs). Two clean private patterns avoid URL-token leaks:
  1. **Pattern 1A — 2-Action Apple Shortcut (recommended if keeping HTML reports):**
     - Action 1: **Get Contents of URL** (`GET https://<domain>/report`, custom header `Authorization: Bearer <token>`, natively supported per [Apple Shortcuts: Request Your First API](https://support.apple.com/guide/shortcuts/request-your-first-api-apd58d46713f/ios)).
     - Action 2: **Quick Look** (natively previews the returned HTML document full-screen inside iOS with Share/Save-to-Files/print support; [Apple Shortcuts User Guide](https://support.apple.com/guide/shortcuts/about-actions-in-complicated-shortcuts-apd081d9d61f/ios)). *(Note: Apple's `Show Web Page` / `Show Web View` takes a URL and opens an `SFSafariViewController`, so it cannot pass custom `Authorization` headers; `Get Contents of URL` → `Quick Look` is the direct zero-URL-leak flow.)*
     - Uses a dedicated client token (e.g., `make mcp-token NAME=ios-report`) pinned to your iPhone Home Screen as a 1-tap icon — **zero new AWS resources, zero public URLs, ~1–2 s load time**.
  2. **Pattern 1B — Full Safari via Short-Lived Session Cookie:**
     - If native Safari features (find-in-page, zoom persistence, Safari tabs) are desired over Quick Look, an authenticated Shortcut hits `POST /report/session` (Bearer header) to mint a short-lived (e.g. 60-second, single-use) opaque login code, opens `https://<domain>/report/open?code=...` in Safari, which validates the code, sets an `HttpOnly; Secure; SameSite=Strict` cookie (or redirects to clean `/report`), and invalidates the code. More code than Pattern 1A, still `$0.00/month`.
* **Privacy & Cost:** Strictly private (no unauthenticated public URL, no health data in emails/logs), zero new AWS services, `<$0.001/month` incremental API Gateway/Lambda cost.

#### Option 2: Amazon S3 Presigned URLs — **`~$0.00/month` (Not Recommended)**

* **Critical AWS Gotcha — Lambda STS Expiration Cap:** Verified from [Amazon S3 Presigned URLs](https://docs.aws.amazon.com/AmazonS3/latest/userguide/using-presigned-url.html) and [AWS re:Post: Why Does My S3 Presigned URL Expire Early?](https://repost.aws/knowledge-center/presigned-url-s3-bucket-expiration):
  * SigV4 presigned URLs support up to **7 days** *only* when signed by long-term **IAM user** credentials.
  * When signed with **temporary STS credentials** (such as a **Lambda execution role**), the presigned URL **expires when the underlying temporary credentials expire — whichever occurs first**, even if `ExpiresIn` is set longer!
  * AWS explicitly warns that services assuming an IAM role (including the AWS Lambda execution role) do not guarantee the role's configured max session duration, and warm Lambda containers reuse cached temporary credentials whose remaining lifetime at signing time is unpredictable (typically **minutes to a few hours**; and if STS role chaining is used, hard-capped at **1 hour**).
* **Privacy & UX drawbacks:**
  * A presigned URL is a **bearer URL**: anyone who obtains it can read the health report until expiry, and the query string carries `X-Amz-Security-Token` and `X-Amz-Signature` (which enter browser history, iCloud sync, and S3 access logs).
  * Because the URL expires in minutes/hours, you *still* need an authenticated endpoint (API Gateway + Lambda, or an MCP tool) to mint a fresh presigned URL on demand — at which point returning the 20 KB HTML body directly from Lambda (Option 1) is strictly simpler and never exposes an S3 bearer URL.

#### Option 3: CloudFront Signed URLs / Signed Cookies + OAC with Private S3 — **`$0.00/month` (Over-Engineered)**

* **Pricing:** Covered at `$0.00/month` under either **CloudFront Pay-As-You-Go Always Free** (`1 TB` data transfer out + `10,000,000` HTTP/HTTPS requests + `2,000,000` CloudFront Functions invocations per month, free ACM SSL certificates; [CloudFront PAYG Pricing](https://aws.amazon.com/cloudfront/pricing/pay-as-you-go/)) or the **CloudFront Flat-Rate `$0/month` Free plan** (`100 GB` transfer + `1M` requests + WAF + OAC + 5 GB S3 credit, up to 3 Free plans/account, requires an attached WAF Web ACL and disallows legacy OAI/shared functions; [CloudFront Flat-Rate Pricing Plans](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/flat-rate-pricing-plan.html)).
* **Complexity & Security Trade-offs** ([CloudFront Private Content Overview](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-overview.html), [Choosing Signed URLs vs. Cookies](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-choosing-signed-urls-cookies.html)):
  * Requires a CloudFront distribution, S3 Origin Access Control (OAC) + S3 bucket policy, an RSA-2048 or ECDSA-256 signing key pair, a CloudFront Trusted Key Group, an ACM TLS certificate in **`us-east-1`** (if using a custom domain), **another secret** (the signing private key) stored securely for the signer, and still requires an authenticated backend endpoint to mint signed URLs or `Set-Cookie` signed cookies.
  * While CloudFront signed URLs avoid Lambda's STS expiry limit (arbitrary expiry up to Jan 2038), **signed cookies** only pay off for multi-asset sites (HLS video, JS/CSS/image bundles) — overkill for a single 20 KB inline-CSS HTML file viewed by one user.

#### Option 4: No AWS HTML Hosting — MCP v2 + `claude.ai` (iOS, Web, Desktop, Watch) Tables & Artifacts — **`$0.00/month`**

* **Verified Claude iOS Artifacts support:** Per Anthropic's official Help Center ([What are Artifacts and how do I use them?](https://support.claude.com/en/articles/17153992-what-are-artifacts-and-how-do-i-use-them) and [Share Artifacts](https://support.claude.com/en/articles/9547008-share-artifacts)), **Claude for iOS natively supports viewing and editing Artifacts** generated in chat, with full-screen display and a dedicated **Artifacts tab** on iOS (only changing public sharing/publishing permissions requires web or Desktop, which is irrelevant for private health reports).
* **How it works for Omni Pilot:** Ask Claude on iPhone (or Apple Watch for a spoken/glanceable summary) *"Show my micronutrients for the last 7 days"* → Claude calls the read-only Map 2 MCP tool(s) (which return structured nutrient averages, targets, status, `*` partial-data floors, `†` high-UL sources, warnings, and custom-food checks) → Claude renders a clean Markdown table or an interactive HTML/React dashboard **Artifact** directly in the app.
* **Pros:** `$0.00/month`, **zero additional AWS endpoints, Shortcuts, or tokens**, works identically across iPhone, Watch, web, Desktop, Claude Code, and Antigravity, and enables immediate follow-up questions (*"Which foods pushed sodium over the UL?"*, *"Compare this week's iron to last month"*).
* **Cons:** Non-deterministic layout + ~5–15 s LLM response latency (and chat context/rate usage) compared to a 1-second deterministic Shortcut tap; no built-in offline HTML file.

### Private Mobile HTML Delivery Comparison Table

| Option | Monthly Cost | Private (No Public URL / No Email)? | iPhone UX | New AWS Infra & Complexity | Verdict |
|---|---|---|---|---|---|
| **1. Existing API GW HTTP API + Lambda (`GET /report`) + Apple Shortcut** | **`~$0.00`** | **Yes** (`Authorization: Bearer` → `401` otherwise; `no-store`) | **1-tap Home Screen icon** → Quick Look renders HTML in ~1–2 s (or Pattern 1B for full Safari) | **Minimal** — 1 route on existing HTTP API, reuses existing Bearer token & SSM fingerprints | **Best if Map 2 keeps deterministic mobile HTML reports** |
| **2. S3 Presigned URLs** | `~$0.00` | **Weak** (public bearer URL with STS token in query string) | Still needs a Shortcut/endpoint to mint fresh URL; breaks silently when Lambda STS creds expire | Low–Medium (still needs authenticated minter + S3 report object) | **Avoid** — Lambda STS expiry cap + bearer URL leak for no benefit over Option 1 |
| **3. CloudFront Signed URLs / Cookies + OAC** | `$0.00` *(Always Free / Flat-Rate Free)* | **Yes** (cookies) / **Weak** (signed URL bearer link) | Safari cookie or Shortcut minter | **High** — CloudFront dist, OAC, `us-east-1` ACM cert, RSA/ECDSA signing key secret, Key Group, minter | **Over-engineered** for a single 20 KB self-contained HTML file |
| **4. No AWS HTML Hosting (MCP v2 + `claude.ai` iOS Tables & Artifacts)** | **`$0.00`** | **Yes** (existing Map 1 MCP Bearer auth) | Conversational on iPhone/Watch/web; full-screen Artifacts tab on iOS; interactive follow-ups (~5–15 s) | **Zero** — reuses Map 1 MCP server + new micronutrient tools | **Best default** unless a deterministic 1-tap full-table visual view on iPhone is required (in which case pair with Option 1) |

---

## Primary Sources

* **USDA FoodData Central & `api.data.gov`:**
  * [USDA FoodData Central API Guide](https://fdc.nal.usda.gov/api-guide)
  * [USDA FoodData Central OpenAPI 3.0 YAML Specification (`v1`)](https://api.nal.usda.gov/fdc/v1/yaml-spec?api_key=DEMO_KEY)
  * [`api.data.gov` Developer Manual — API Key Usage & Rate Limits](https://api.data.gov/docs/developer-manual/)
  * [FoodData Central Contact Form (Higher Rate Limits)](https://nal.altarama.com/reft100.aspx?key=FoodData)
* **Google Gemini API:**
  * [Gemini API Models & Version Name Patterns](https://ai.google.dev/gemini-api/docs/models)
  * [Latest Gemini Models](https://aistudio.google.com/docs/latest-model)
  * [Gemini Developer API Pricing](https://ai.google.dev/gemini-api/docs/pricing)
  * [Gemini API Rate Limits & Usage Tiers](https://ai.google.dev/gemini-api/docs/rate-limits) · [AI Studio Rate Limit Dashboard](https://aistudio.google.com/rate-limit)
  * [Gemini Thinking (`thinkingLevel`)](https://ai.google.dev/gemini-api/docs/thinking)
  * [Gemini API Deprecations](https://ai.google.dev/gemini-api/docs/deprecations) · [Release Notes / Changelog](https://ai.google.dev/gemini-api/docs/changelog)
  * [Gemini API Additional Terms of Service (Unpaid vs. Paid Services & EEA Clause)](https://ai.google.dev/gemini-api/terms)
* **AWS Secret Isolation, IAM & Pricing:**
  * [IAM Policy Evaluation Logic](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_policies_evaluation-logic.html)
  * [AWS Managed Policy: `ReadOnlyAccess`](https://docs.aws.amazon.com/aws-managed-policy/latest/reference/ReadOnlyAccess.html)
  * [SSM Parameter Store: How Parameter Store Authorizes Parameter Retrieval](https://docs.aws.amazon.com/systems-manager/latest/userguide/ps-retrieval-authorization.html)
  * [SSM Parameter Store: Restricting Access to Specific Parameters and Paths](https://docs.aws.amazon.com/systems-manager/latest/userguide/ps-restrict-parameter-access.html)
  * [SSM Parameter Store: Restricting Decryption of `SecureString` Parameter Values](https://docs.aws.amazon.com/systems-manager/latest/userguide/ps-restrict-decryption.html)
  * [SSM Parameter Store: AWS KMS Encryption for `SecureString`](https://docs.aws.amazon.com/systems-manager/latest/userguide/secure-string-parameter-kms-encryption.html)
  * [SSM `PutResourcePolicy` API Reference](https://docs.aws.amazon.com/systems-manager/latest/APIReference/API_PutResourcePolicy.html) · [AWS Systems Manager Pricing](https://aws.amazon.com/systems-manager/pricing/)
  * [AWS KMS Key Policies](https://docs.aws.amazon.com/kms/latest/developerguide/key-policy-overview.html) · [AWS KMS Concepts](https://docs.aws.amazon.com/kms/latest/developerguide/concepts.html) · [AWS KMS Pricing](https://aws.amazon.com/kms/pricing/)
  * [AWS Secrets Manager: Determining Permissions](https://docs.aws.amazon.com/secretsmanager/latest/userguide/determine-acccess_examine-iam-policies.html) · [Resource-Based Policies](https://docs.aws.amazon.com/secretsmanager/latest/userguide/auth-and-access_resource-policies.html) · [Secrets Manager Pricing](https://aws.amazon.com/secrets-manager/pricing/)
  * [AWS Lambda: Working with Environment Variables](https://docs.aws.amazon.com/lambda/latest/dg/configuration-envvars.html) · [Securing Lambda Environment Variables](https://docs.aws.amazon.com/lambda/latest/dg/configuration-envvars-encryption.html)
* **Private Mobile HTML Delivery, Apple Shortcuts & Claude Artifacts:**
  * [Amazon API Gateway HTTP API Quotas](https://docs.aws.amazon.com/apigateway/latest/developerguide/http-api-quotas.html) · [API Gateway Pricing](https://aws.amazon.com/api-gateway/pricing/)
  * [Amazon S3: Download and Upload Objects with Presigned URLs](https://docs.aws.amazon.com/AmazonS3/latest/userguide/using-presigned-url.html) · [AWS re:Post: Why Does My S3 Presigned URL Expire Early?](https://repost.aws/knowledge-center/presigned-url-s3-bucket-expiration)
  * [Amazon CloudFront: Private Content Overview](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-overview.html) · [Choosing Signed URLs or Signed Cookies](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-choosing-signed-urls-cookies.html) · [Flat-Rate Pricing Plans](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/flat-rate-pricing-plan.html) · [CloudFront Pricing](https://aws.amazon.com/cloudfront/pricing/) · [CloudFront Pay-As-You-Go Pricing](https://aws.amazon.com/cloudfront/pricing/pay-as-you-go/)
  * [Apple Shortcuts User Guide: Request Your First API](https://support.apple.com/guide/shortcuts/request-your-first-api-apd58d46713f/ios) · [About Actions in Complicated Shortcuts (Quick Look)](https://support.apple.com/guide/shortcuts/about-actions-in-complicated-shortcuts-apd081d9d61f/ios)
  * [Claude Help Center: What Are Artifacts and How Do I Use Them?](https://support.claude.com/en/articles/17153992-what-are-artifacts-and-how-do-i-use-them) · [Share Artifacts](https://support.claude.com/en/articles/9547008-share-artifacts)
