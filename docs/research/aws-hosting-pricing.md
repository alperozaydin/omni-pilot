# AWS Hosting, Storage, and Secrets Pricing Research (`eu-central-1`)

- **Ticket:** Linear BAR-129 — *What do AWS hosting, storage, and secrets actually cost under the current free tier?*
- **Region:** `eu-central-1` — Europe (Frankfurt) (matching the existing `omni-pilot-data` S3 bucket)
- **Target budget:** `$0/month` goal (soft ceiling `~$5/month`)
- **Verification date:** December 2026
- **Primary sources:** Live AWS Price List API (`pricing:GetProducts` filtered to `regionCode=eu-central-1`), official `aws.amazon.com/*/pricing/` pages, AWS Billing & Free Tier documentation, AWS Developer Guides, and `aws___get_regional_availability`.

---

## Executive Summary

A serverless personal deployment of **Omni Pilot** (remote MCP server + S3 export ingestion for **Watch Workouts**, **Strength Sessions**, and **Daily Nutrition Logs** + cloud **Health Index**) in **`eu-central-1` (Frankfurt)** costs **`~$0.01/month`** on an existing paid AWS account whose introductory free tier has expired:

- **Recommended lowest-cost stack:** AWS Lambda (`arm64` / Graviton2) + Lambda Function URL + Amazon S3 Standard (raw exports + SQLite/DuckDB **Health Index**) + direct S3-to-Lambda Event Notifications + SSM Parameter Store Standard (`SecureString` with default `aws/ssm`, cached in Lambda memory) + CloudWatch Logs (30-day retention) + AWS Budgets/SNS.
  - **Expected workload** (300–1,000 MCP tool calls/month, 30–90 S3 uploads/month, 50–500 MB S3, 1–3 secrets): **`$0.002–$0.014/month`**. Every compute, secrets, logging, data-egress, and alerting line item is **`$0.00`** under permanent **Always Free** allowances; only S3 Standard storage and requests have no Always Free tier (`$0.012/month` for 500 MB).
  - **Runaway spike** (50,000 MCP calls + 10,000 ingest retry invocations = 60,000 invocations): **`$0.14/month`** (cached secrets) to **`$0.62/month`** (uncached secrets), still well inside Lambda's 1M requests / 400,000 GB-seconds Always Free tier and well under the `$5/month` ceiling.
- **Cheap optional add-ons that stay near `$0`:**
  - **Amazon Cognito (OAuth 2.0 Authorization Code + PKCE on Lite/Essentials):** **`$0.00/month`** (1 user vs. 10,000 MAU Always Free). **Avoid Cognito M2M (`client_credentials`)**, which has **no free tier** (`$0.00225/token` = `$2.25` per 1,000 tokens; `$112.50` on an uncached 50k spike).
  - **API Gateway HTTP API (`$1.20/M` in `eu-central-1`, no Always Free):** adds **`$0.001/month`** expected (`$0.06/month` on a 50k spike). Only add if you need built-in JWT authorizers, custom domains, or throttling beyond Lambda Reserved Concurrency.
  - **DynamoDB Health Index:** **`$0.00/month`** in Provisioned mode (`<=25` WCU/RCU, `<=25 GB` Always Free), or **`~$0.005/month`** expected (`$0.46/month` spike) in On-Demand mode (`25 GB` storage is Always Free, throughput is billed from request #1 at `$0.7625/M` WRU and `$0.1525/M` RRU in `eu-central-1`).
- **Cost traps to avoid:**
  1. **VPC + NAT Gateway (`eu-central-1`):** **`$41.61/month`** fixed idle floor for a single-AZ NAT Gateway (`$37.96` NAT GW hourly + `$3.65` attached Elastic Public IPv4), or **`$83.22/month`** for 2 AZs. Keep Lambda and any AgentCore Runtime **out of a VPC** unless strictly required.
  2. **AWS Secrets Manager:** **`$0.40/secret/month`** fixed floor (**`$1.20/month`** for 3 secrets) with no Always Free tier — unnecessary when SSM Parameter Store Standard (`SecureString`) is `$0.00`.
  3. **Amazon Bedrock AgentCore Runtime V2:** Available in `eu-central-1`, consumption-priced with **no Always Free tier** (`$0.1276/vCPU-hr` + `$0.0169/GB-hr` on ARM64). While CPU scales to zero during I/O wait, **memory (`>=128 MB`) is billed for the entire idle session timeout** (default **15 minutes / 900 s**), causing costs to jump to **`$8–$41/month`** under spiky single-call sessions.
  4. **Region markup in `eu-central-1`:** Frankfurt rates are **6%–26% higher than `us-east-1`** on S3, API Gateway, DynamoDB, CloudWatch Logs, NAT Gateway, PrivateLink, EventBridge Scheduler/Pipes, and Lambda ephemeral storage.

---

## 1. AWS Free Tier Structure (Post-July-2025 Changes, Verified Late 2026)

On **July 15, 2025**, AWS overhauled its Free Tier program for new customers, replacing the legacy 12-month service-by-service free tier with a credit-based model while keeping **30+ Always Free** service offers active for all accounts.

- Primary sources:
  - [AWS Free Tier Terms (Updated July 9, 2025)](https://aws.amazon.com/free/terms/)
  - [AWS News Blog: AWS Free Tier update — up to $200 in credits](https://aws.amazon.com/blogs/aws/aws-free-tier-update-new-customers-can-get-started-and-explore-aws-with-up-to-200-in-credits/)
  - [AWS Free Tier FAQs](https://aws.amazon.com/free/free-tier-faqs/)
  - [AWS Billing User Guide: Choosing a plan](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-plans.html)
  - [AWS re:Post: When does the AWS Free Tier start and expire?](https://repost.aws/knowledge-center/aws-free-tier-account-start-expire)
  - [AWS Billing User Guide: Trackable AWS Free Tier services](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/tracking-free-tier-usage.html)

### 1.1 Existing Pre-July-15-2025 Account vs. New Post-July-15-2025 Account

Because the user already operates an AWS account containing `omni-pilot-data` in `eu-central-1`, the account-age distinction directly determines which introductory benefits apply:

| Dimension | Existing Account (Created **Before July 15, 2025**) — *Legacy Free Tier* | New Account (Created **On/After July 15, 2025**) — *Free Plan / Paid Plan* |
|---|---|---|
| **Introductory model** | Legacy 12-month free usage offers from account activation date (e.g., S3 5 GB, API Gateway 1M calls, EC2 750 hrs). | **Free Plan** or **Paid Plan** with **$100** sign-up credit + up to **$100** in activity credits ($20 × 5 tasks: EC2, RDS, Lambda Function URL, Bedrock, Budgets). |
| **Eligibility for $200 credits / Free Plan** | **Ineligible.** Existing or prior AWS customers cannot enroll in the Free Plan or receive Free Tier credits ([FAQs General Q7](https://aws.amazon.com/free/free-tier-faqs/)). | New customers only (ineligible if enrolling in AWS Organizations or Control Tower). |
| **Status as of late 2026** | **All 12-month legacy offers have expired** (even an account opened July 14, 2025 expired July 14, 2026). Standard pay-as-you-go rates apply beyond **Always Free** limits. | **Free Plan** caps spend at $0 but **automatically suspends the account** at **6 months** or credit exhaustion (whichever comes first) and **permanently deletes all data after 90 days** unless upgraded to a Paid Plan. Credits expire at 6–12 months (note: AWS updated its sign-up flow in Oct 2026; check Settings Portal / Billing Credits page for exact credit expiry). |
| **Always Free offers (30+ services)** | **Active indefinitely** (monthly, non-accumulating, aggregated across commercial Regions). | **Active indefinitely** on both Free Plan and Paid Plan. Usage above Always Free consumes credits first, then bills pay-as-you-go on Paid Plan. |
| **Short-term trials** | Active on Paid Plan for services not previously trialed. | Active on **Paid Plan** only (Free Plan has Always Free + credits, not short-term trials; see [Explore AWS Free Tier](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier.html)). |

> **Practical implication for Omni Pilot:** Do **not** budget around 12-month offers or one-time credits. Design strictly around **Always Free** allowances and pay-as-you-go rates on a **Paid Plan / legacy paid account** so the `$0–$5/month` budget holds permanently.

### 1.2 Which Always Free Tiers Remain Active for Existing Paid Accounts?

Verified against [Trackable AWS Free Tier services](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/tracking-free-tier-usage.html) and individual service pricing pages:

| Service | Permanent **Always Free** Monthly Allowance | Applies to Existing Paid Accounts? | Exclusions / Catch |
|---|---|---|---|
| **AWS Lambda** | **1,000,000 requests** + **400,000 GB-seconds** compute (both `x86_64` & `arm64`) + **100 GB** HTTP response streaming | **Yes** | Shared across all commercial Regions; INIT phase is now billed (since Aug 1, 2025) and counts toward the 400k GB-s. |
| **AWS Data Transfer (Internet Out)** | **100 GB/month** outbound to the internet | **Yes** | Aggregated across EC2, S3, Lambda, API Gateway, DynamoDB, CloudWatch, etc. across commercial Regions (excludes CloudFront, which has its own 1 TB Always Free tier). |
| **Amazon DynamoDB** | **25 GB** Standard storage + **25 WCU** + **25 RCU** + **2.5M** Streams reads | **Yes** | **25 WCU/RCU applies ONLY to Provisioned mode**; On-Demand throughput has **no** free tier. **25 GB Standard storage** applies to both capacity modes. |
| **Amazon SQS** | **1,000,000 requests/month** | **Yes** | Covers Standard & FIFO (64 KB chunks). Idle Lambda SQS pollers consume ~259k–648k `ReceiveMessage` reqs/mo per queue. |
| **Amazon EventBridge** | All default AWS management events (`$0`) + **EventBridge Scheduler: 14,000,000 invocations/month** | **Yes** | Custom events, partner events, and **S3 opt-in data events** (`$1.00/M`) have **no** Always Free tier. |
| **Amazon CloudWatch** | **5 GB** log ingestion + **5 GB** archive storage + **5 GB** Logs Insights scanned + **1,800 min** Live Tail + **10** custom metrics + **10** standard alarms + **3** dashboards (≤50 metrics) + **1M** API requests | **Yes** | `GetMetricData`, `GetInsightRuleReport`, and `GetMetricWidgetImage` are **always billed** (excluded from 1M API free tier). |
| **SSM Parameter Store** | Up to **10,000 Standard parameters** (`<=4 KB`), Standard throughput API calls | **Yes** (always `$0`) | `SecureString` triggers AWS KMS `Decrypt` calls (covered by KMS's 20k/mo Always Free tier). Higher throughput or Advanced tier is paid. |
| **AWS KMS** | **20,000 symmetric requests/month**; `$0/mo` storage for AWS-managed keys (e.g., `aws/ssm`) | **Yes** | Asymmetric keys & `GenerateDataKeyPair*` excluded. Customer-managed keys cost `$1.00/key/month` regardless of request count. |
| **Amazon Cognito** | **10,000 MAUs/month** (Lite & Essentials, direct/social sign-in); **50 MAUs/month** (SAML/OIDC federation) | **Yes** | **0 free MAUs** on Plus tier. **0 free tokens** on M2M (`client_credentials`) flow. (Accounts with ≥1 MAU before Nov 22, 2024 retain 50,000 grandfathered Lite MAUs.) |
| **AWS Budgets** | **Unlimited** action-free cost/usage budgets + **2 action-enabled budgets/month** | **Yes** | Additional action-enabled budgets beyond 2 cost `$0.10/day`. |
| **Amazon SNS** | **1,000,000 publishes** + **1,000 email/email-JSON deliveries** + **100,000 HTTP/HTTPS deliveries** | **Yes** | SMS is billed per message (no free tier). |
| **Amazon S3** | **None** (legacy 5 GB / 20k GET / 2k PUT was **12-month only**) | **No** | Every GB and request is billed from byte/request #1 (but tiny volumes cost pennies). |
| **Amazon API Gateway** | **None** (legacy 1M HTTP + 1M REST was **12-month only**) | **No** | Billed from request #1 (`$1.20/M` HTTP API, `$3.70/M` REST API in `eu-central-1`). |
| **AWS Secrets Manager** | **None** | **No** | `$0.40/secret/month` + `$0.05/10,000` API calls from day 1 (post-July-2025 credits only for new accounts). |
| **Amazon Bedrock AgentCore Runtime** | **None** for Runtime microVMs/Instances | **No** | Billed per active vCPU-second and session memory GB-second from second #1 (Web Search 5k queries/mo and Agent Registry 5k records/mo have separate free allowances). |

---

## 2. Service-by-Service Pricing Breakdown (`eu-central-1` — Frankfurt)

All `eu-central-1` rates below were verified directly against the live AWS Price List API (`pricing:GetProducts`, `regionCode=eu-central-1`) and cross-checked with official `aws.amazon.com` pricing pages and Developer Guides.

### 2.1 Compute & HTTP Exposure

#### AWS Lambda + Function URL
- **Primary sources:** [AWS Lambda Pricing](https://aws.amazon.com/lambda/pricing/), [AWS Lambda on Free Tier](https://aws.amazon.com/pm/lambda/), [Function URL vs. API Gateway Cost](https://docs.aws.amazon.com/lambda/latest/dg/furls-http-invoke-decision.html), [AWS Compute Blog: Standardizing INIT Phase Billing (Aug 1, 2025)](https://aws.amazon.com/blogs/compute/aws-lambda-standardizes-billing-for-init-phase/), [Graviton2 & Free Tier](https://aws.amazon.com/blogs/compute/icymi-serverless-q3-2021/), [Throttling Function URLs](https://docs.aws.amazon.com/lambda/latest/dg/urls-configuration.html).
- **`eu-central-1` Pricing (Event Functions — Tier 1):**
  - **Requests (`EUC1-Request`):** `$0.20` per 1,000,000 requests (`$0.0000002/request`).
  - **Duration — `arm64` / Graviton2 (`EUC1-Lambda-GB-Second-ARM`):** **`$0.0000133334` per GB-second** (first 7.5B GB-s/mo; **20% cheaper** than `x86_64`).
  - **Duration — `x86_64` (`EUC1-Lambda-GB-Second`):** **`$0.0000166667` per GB-second** (first 6.0B GB-s/mo).
  - **Ephemeral `/tmp` storage (`EUC1-Lambda-Storage-GB-Second`):** First **512 MB** free; above 512 MB billed at **`$0.0000000367` per GB-second** in `eu-central-1` (vs. `$0.0000000309` in `us-east-1`).
  - **HTTP Response Streaming (`EUC1-Lambda-Streaming-Response-Processed-Bytes`):** First **6 MB per request** free + **100 GB/month** Always Free; **`$0.008` per GiB** thereafter.
  - **Function URLs:** **`$0.00` extra charge** for the HTTPS endpoint itself — you pay only standard Lambda request, duration, and outbound internet data transfer charges (covered by the 100 GB Always Free egress pool).
- **Always Free tier:** **1,000,000 requests/month + 400,000 GB-seconds/month**, covering **both `x86_64` and `arm64`** architectures.
- **August 1, 2025 INIT Phase Billing Change:**
  - Effective **August 1, 2025**, AWS standardized billing so the **INIT (cold-start) phase is included in `Billed Duration`** for on-demand ZIP-packaged functions on managed runtimes (e.g., Python, Node.js), matching container images and custom runtimes where INIT was already billed.
  - **Impact on Omni Pilot:** A solo-user MCP server has a much higher cold-start rate (30%–100%) than a busy API because containers freeze/reclaim between sporadic chats. Even assuming **100% cold starts** with a heavy 1.0 s INIT + 2.0 s execution at 512 MB (`arm64`) for 1,000 calls/month, total compute is `1,000 × 3.0 s × 0.5 GB = 1,500 GB-s` — just **0.375%** of the 400,000 GB-s Always Free tier (**`$0.00`**). Still, minimize package size and avoid heavyweight imports to keep cold-start latency snappy.

#### Amazon API Gateway (HTTP API vs. REST API)
- **Primary sources:** [Amazon API Gateway Pricing](https://aws.amazon.com/api-gateway/pricing/).
- **Free Tier:** **12-month legacy only** (1M HTTP API + 1M REST API calls/month for new accounts in the legacy program) — **NOT Always Free**. Existing pre-July-2025 accounts pay from request #1.
- **`eu-central-1` Pricing:**
  - **HTTP API (`EUC1-ApiGatewayHttpRequest`):** **`$1.20` per 1,000,000 requests** (first 300M/month; `$1.08/M` thereafter) — **20% higher than `us-east-1` (`$1.00/M`)**. Metered in **512 KB** payload increments.
  - **REST API (`EUC1-ApiGatewayRequest`):** **`$3.70` per 1,000,000 requests** (first 333M/month; `$3.19/M` next 667M) — vs. `$3.50/M` in `us-east-1`. Optional response streaming is metered in 10 MB increments with no extra streaming surcharge.
  - **Cost traps:** Enabling REST API caching starts at `~$0.02+/hr` (`$14.60+/mo`); Private REST APIs require AWS PrivateLink VPC endpoints (`$8.76/mo` per AZ in `eu-central-1`). Data transfer out bills at EC2 rates (`$0.09/GB` after the 100 GB Always Free pool).
- **Verdict for Omni Pilot:** At 1,000 calls/month, HTTP API costs **`$0.0012/month`** (`$0.06/month` at 50k calls). Function URL is strictly `$0.00`, supports native streaming (`ResponseStream`) and 15-minute timeouts (vs. API Gateway HTTP API's 30 s max timeout), and has zero extra config — use Function URL unless you explicitly want API Gateway's built-in Cognito JWT authorizer, rate-limiting throttling rules, or custom domain mapping.

#### Amazon Bedrock AgentCore Runtime
- **Primary sources:** [Amazon Bedrock AgentCore Pricing](https://aws.amazon.com/bedrock/agentcore/pricing/), [Supported AWS Regions](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-regions.html), [What's New (Nov 12, 2026): Next-Gen AgentCore Runtime V2 Default](https://aws.amazon.com/about-aws/whats-new/2026/11/new-agentcore-runtime-default/), [Runtime microVMs Billing](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-how-it-works.html), [Runtime Lifecycle Settings](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-lifecycle-settings.html), [Configure VPC for AgentCore Runtime](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-vpc.html), [Amazon VPC Pricing](https://aws.amazon.com/vpc/pricing/), [EC2 Public IPv4 Charge](https://aws.amazon.com/blogs/aws/new-aws-public-ipv4-address-charge-public-ip-insights/).
- **Regional availability in `eu-central-1`:** **Available** (confirmed via `aws___get_regional_availability` for both `Amazon Bedrock AgentCore` and `Amazon Bedrock AgentCore Runtime`, and the official Supported Regions matrix). Supports **microVMs V1**, **microVMs V2 (ARM64 and x86_64)**, and **Runtime Instances**. **V2 (ARM64)** became the default for new runtimes in `eu-central-1` on **November 12, 2026**.
- **`eu-central-1` Pricing (microVMs, live Pricing API):**

| Runtime Generation / Arch | Consumption vCPU Rate | Consumption Memory Rate | Committed Baseline vCPU / Memory |
|---|---|---|---|
| **V2 — ARM64 (default)** | **`$0.1276` / vCPU-hour** (`$0.0000354444/vCPU-s`) | **`$0.0169` / GB-hour** (`$0.0000046944/GB-s`) | `$0.0997` / vCPU-hr · `$0.0132` / GB-hr |
| **V2 — x86_64** | **`$0.1505` / vCPU-hour** (`$0.0000418056/vCPU-s`) | **`$0.0199` / GB-hour** (`$0.0000055278/GB-s`) | `$0.1176` / vCPU-hr · `$0.0156` / GB-hr |
| **V1 — Legacy microVM** | **`$0.0895` / vCPU-hour** (`$0.0000248611/vCPU-s`) | **`$0.00945` / GB-hour** (`$0.000002625/GB-s`) | N/A |

- **Active vs. Idle Billing Mechanics (Critical Cost Nuance):**
  - Billed per second (1-second minimum) with **128 MB minimum memory billing** (including system overhead).
  - **CPU** scales to zero during I/O wait (waiting on LLM/API/DB responses = `$0` CPU).
  - **Memory is billed continuously across the entire microVM session lifetime** — from ready/init, through active processing and idle periods, until session termination. In Runtime V2, unused idle memory is reclaimed automatically after **120 seconds** (down to the `>=128 MB` minimum), but the microVM stays alive until **`idleRuntimeSessionTimeout`** expires (**default: 900 seconds / 15 minutes**, adjustable down to **60 seconds**; `maxLifetime` defaults to 8 hours).
  - Code storage: Direct code deployment bills at S3 Standard rates (`$0.0245/GB-mo`); container deployment requires Amazon ECR storage (`$0.10/GB-mo` beyond free tier).
- **Free Tier:** **None (no Always Free tier)** for AgentCore Runtime compute. (Note: AgentCore Identity is `$0` when used via Runtime/Gateway; standalone Identity is `$0.01/1,000` token/key requests; AgentCore Gateway is `$0.005/1,000` API invocations.)
- **The VPC / NAT Gateway Cost Trap in `eu-central-1`:**
  - **Default network mode is Public** (no VPC or NAT Gateway required if the runtime only calls public AWS endpoints like S3/SSM over HTTPS).
  - **If you attach AgentCore Runtime (or Lambda!) to a VPC** and need outbound internet access, AWS requires placing ENIs in private subnets routed through a **NAT Gateway** in a public subnet (connecting to a public subnet does *not* grant internet access).
  - **`eu-central-1` NAT Gateway fixed floor (live Pricing API + EC2 IPv4 docs):**
    - `EUC1-NatGateway-Hours`: **`$0.052/hour`** × 730 hrs = **`$37.96/month`** (vs. `$0.045/hr` / `$32.85/mo` in `us-east-1`).
    - `EUC1-PublicIPv4:InUseAddress` (NAT Gateway's required Elastic IP): **`$0.005/hour`** × 730 hrs = **`$3.65/month`** ([EC2 IP Addressing](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/using-instance-addressing.html)).
    - `EUC1-NatGateway-Bytes`: **`$0.052/GB`** data processed.
    - **Single-AZ idle total = `$41.61/month`** (`$83.22/month` for 2-AZ HA) before a single request runs — **8× the `$5/month` budget ceiling**.
  - **VPC Interface Endpoints (PrivateLink) alternative:** `EUC1-VpcEndpoint-Hours` = **`$0.012/hour/AZ`** = **`$8.76/month` per endpoint per AZ** (`$17.52/month` for 2 AZs) + `$0.01/GB` processed (`EUC1-VpcEndpoint-Bytes`). Only S3 and DynamoDB *Gateway* endpoints are free (`$0`).

---

### 2.2 Storage, Indexing & Ingestion Glue

#### Amazon S3
- **Primary sources:** [Amazon S3 Pricing](https://aws.amazon.com/s3/pricing/), [Amazon S3 FAQs (Event Notifications)](https://aws.amazon.com/s3/faqs/), [EC2 On-Demand Pricing (100 GB Data Transfer Out)](https://aws.amazon.com/ec2/pricing/on-demand/).
- **Free Tier:** **NO Always Free storage or request tier** (legacy 5 GB / 20k GET / 2k PUT expired after 12 months).
- **`eu-central-1` S3 Standard Pricing (live Pricing API):**
  - **Storage (`EUC1-TimedStorage-ByteHrs`, first 50 TB, binary GiB):** **`$0.0245` / GB-month** (vs. `$0.023` in `us-east-1`).
  - **PUT / COPY / POST / LIST (`EUC1-Requests-Tier1`):** **`$0.0054` per 1,000 requests** (vs. `$0.005` in `us-east-1`).
  - **GET / SELECT / all other (`EUC1-Requests-Tier2`):** **`$0.00043` per 1,000 requests** (`$0.0043` per 10,000; vs. `$0.0004` in `us-east-1`).
  - **DELETE / CANCEL:** **`$0.00`**.
- **S3 Event Notifications:**
  - Direct delivery to **AWS Lambda, Amazon SQS, or Amazon SNS**: **`$0.00`** S3 notification charge (you pay only downstream service usage).
  - Delivery to **Amazon EventBridge** (opt-in bucket setting): billed by EventBridge at **`$1.00` per 1,000,000 matched events** ([AWS News Blog: S3 Event Notifications with EventBridge](https://aws.amazon.com/blogs/aws/new-use-amazon-s3-event-notifications-with-amazon-eventbridge/)).
- **Data Transfer:**
  - Inbound to S3: **`$0.00`**.
  - S3 ↔ Lambda (or DynamoDB/SQS/SNS) in the **same Region (`eu-central-1`)**: **`$0.00`**.
  - Outbound to internet (`EUC1-DataTransfer-Out-Bytes`): **First 100 GB/month Always Free** (aggregated across commercial Regions and AWS services); **`$0.090/GB`** thereafter (first 10 TB).

#### Amazon DynamoDB (On-Demand vs. Provisioned)
- **Primary sources:** [Amazon DynamoDB Pricing](https://aws.amazon.com/dynamodb/pricing/), [DynamoDB Developer Guide: Introduction](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Introduction.html), [Configurable Max Throughput for On-Demand](https://aws.amazon.com/blogs/database/introducing-configurable-maximum-throughput-for-amazon-dynamodb-on-demand/).
- **Always Free Tier — Crucial Provisioned vs. On-Demand Distinction:**
  - **Storage (`EUC1-TimedStorage-ByteHrs`):** First **25 GB-months of Standard table-class storage** are **`$0.00` Always Free** across **both On-Demand and Provisioned** tables (confirmed directly in the `eu-central-1` Pricing API tier `[0..25] = $0.00`). Beyond 25 GB: **`$0.306 / GB-month`** in `eu-central-1` (vs. `$0.25` in `us-east-1`).
  - **Throughput — Provisioned ONLY:** **25 WCUs + 25 RCUs** (`18,600` unit-hours/month each, enough for ~200M requests/month) + **2.5M Streams reads** are **Always Free ONLY in Provisioned capacity mode** (Standard table class). Beyond 25 units in `eu-central-1`: `$0.000793/WCU-hr` and `$0.0001586/RCU-hr`.
  - **Throughput — On-Demand (`eu-central-1`, NO Always Free):** Billed from request #1 at:
    - **Write Request Units (`EUC1-WriteRequestUnits`, 1 KB increments):** **`$0.7625` per 1,000,000 WRUs** (vs. `$0.625/M` in `us-east-1`, reflecting the Nov 2024 50% on-demand price cut + Frankfurt regional multiplier).
    - **Read Request Units (`EUC1-ReadRequestUnits`, 4 KB increments; eventually consistent = 0.5 RRU):** **`$0.1525` per 1,000,000 RRUs** (vs. `$0.125/M` in `us-east-1`).
  - **Runaway protection:** On-Demand tables support free **`OnDemandThroughput`** caps (`MaxReadRequestUnits`, `MaxWriteRequestUnits`, minimum `1`). Point-in-Time Recovery (PITR) is optional and billed separately per GB-month if enabled.

#### Amazon SQS
- **Primary sources:** [Amazon SQS Pricing](https://aws.amazon.com/sqs/pricing/), [Amazon SQS FAQs](https://aws.amazon.com/sqs/faqs/), [Lambda SQS Event Source Mapping Scaling](https://docs.aws.amazon.com/lambda/latest/dg/services-sqs-scaling.html), [AWS re:Post: High SQS Charges](https://repost.aws/knowledge-center/sqs-high-charges).
- **Always Free Tier:** **1,000,000 requests/month** across commercial Regions (covers Standard and FIFO queues; payloads metered in **64 KB chunks**, up to 1 MiB max).
- **`eu-central-1` Pricing beyond 1M requests (Tier 1, first 100B):**
  - **Standard (`EUC1-Requests-Tier1`):** **`$0.40` per 1,000,000 requests**.
  - **FIFO (`EUC1-Requests-FIFO-Tier1`):** **`$0.50` per 1,000,000 requests**.
  - **Fair queues (`EUC1-Requests-Fair-Tier1`):** `+$0.10` per 1M requests on top of standard rates.
- **Hidden Cost Trap — Idle Lambda SQS Event Source Mapping (ESM) Polling:**
  - When an SQS queue triggers Lambda, Lambda continuously long-polls (20-second `ReceiveMessage`) even when the queue is completely empty. At idle, Lambda scales down to 2–5 pollers:
    - `2 pollers × 3 req/min × 60 × 24 × 30` = **`259,200` empty `ReceiveMessage` requests/month per queue**.
    - `5 pollers` (note: AWS docs warn that configuring `MaximumConcurrency` on an SQS ESM **disables the 2-poller low-traffic optimization**) = **`648,000` empty requests/month per queue**.
  - A single idle SQS→Lambda queue stays within the 1M Always Free tier, but **two idle queues with `MaximumConcurrency` enabled consume `1.296M` empty requests/month** (~`$0.12/mo` Standard, `$0.15/mo` FIFO) before a single message arrives! For 30–90 uploads/month, **direct S3 → Lambda Event Notification** avoids SQS polling altogether (and uses Lambda's built-in async retry + optional SQS Dead-Letter Queue with no active ESM poller).

#### Amazon EventBridge
- **Primary sources:** [Amazon EventBridge Pricing](https://aws.amazon.com/eventbridge/pricing/), [Amazon EventBridge on Free Tier](https://aws.amazon.com/pm/eventbridge/), [EventBridge Scheduler](https://aws.amazon.com/eventbridge/scheduler/).
- **Default / Classic Event Bus (`eu-central-1`):**
  - Default AWS management (control-plane) events delivered within the same account: **`$0.00`** (Always Free).
  - Custom events (`PutEvents`), partner events, and opt-in S3 data events (`EUC1-Event-64K-Chunks`, 64 KB chunks): **`$1.00` per 1,000,000 events** (no Always Free).
  - Cross-account delivery: `$0.05/M` (custom/partner) or `$1.00/M` (AWS management events).
  - **EventBridge Pipes (`EUC1-Request-64K-Chunks`):** **`$0.46` per 1,000,000 requests** in `eu-central-1` (vs. `$0.40/M` in `us-east-1`).
  - **API Destinations (`EUC1-Invocation-64K-Chunks`):** **`$0.24` per 1,000,000 invocations** in `eu-central-1`.
  - *(Note: The enhanced Custom Event Bus launched in Sept 2026 bills by GB ingress `$0.235/GB` + egress `$0.071/GB` in `eu-central-1` — overkill for personal workloads.)*
- **EventBridge Scheduler (`EUC1-ScheduledInvocation`):**
  - **Always Free:** **14,000,000 scheduled invocations/month** across commercial Regions.
  - Beyond 14M in `eu-central-1`: **`$1.15` per 1,000,000 invocations** (vs. `$1.00/M` in `us-east-1`).
  - Great `$0.00` option if Omni Pilot ever needs scheduled batch runs (e.g., daily review / digest cron).

#### Amazon CloudWatch Logs & Observability
- **Primary sources:** [Amazon CloudWatch Pricing](https://aws.amazon.com/cloudwatch/pricing/), [Amazon CloudWatch on Free Tier](https://aws.amazon.com/pm/cloudwatch/).
- **Always Free Tier (perpetual):**
  - **Logs:** **5 GB** data ingestion + **5 GB** archive storage + **5 GB** Logs Insights data scanned + **1,800 minutes/month** Live Tail.
  - **Metrics & Alarms:** Basic AWS service metrics (`$0`) + **10** custom/detailed metrics + **10** standard-resolution alarm metrics + **3** custom dashboards (up to 50 metrics each) + **1,000,000** API requests (**excluding** `GetMetricData`, `GetInsightRuleReport`, and `GetMetricWidgetImage`, which are always billed).
- **`eu-central-1` Pricing beyond Always Free (live Pricing API):**
  - **Custom log ingestion — Standard (`EUC1-DataProcessing-Bytes`):** **`$0.63` / GB** (vs. `$0.50/GB` in `us-east-1` — +26%).
  - **Custom log ingestion — Infrequent Access / Essentials (`EUC1-DataProcessingIA-Bytes`):** **`$0.315` / GB** (vs. `$0.25/GB` in `us-east-1`).
  - **Vended log ingestion (`EUC1-VendedLog-Bytes`):** **`$0.63` / GB** Standard (`$0.285/GB` Essentials) for first 10 TB.
  - **Archive storage (`EUC1-TimedStorage-ByteHrs`):** **`$0.0324` / GB-month** (vs. `$0.03/GB-mo` in `us-east-1`).
  - **Logs Insights queries (`EUC1-DataScanned-Bytes`):** **`$0.0063` / GB scanned** (vs. `$0.005/GB` in `us-east-1`).
  - **Live Tail (`EUC1-Logs-LiveTail`):** **`$0.01` / minute**.
  - **Custom metrics (`EUC1-CW:MetricMonitorUsage`):** **`$0.30` / metric-month** (first 10,000).
  - **Alarms:** **`$0.10` / standard alarm-month**; `$0.30` high-res; `$0.50` composite.
- **Hidden Cost Traps to Avoid:**
  1. **Default retention is `Never Expire`:** Explicitly set **14–30 day retention** on every Lambda log group so archive storage stays near `~10 MB` instead of growing forever.
  2. **Verbose debug logging in a spike:** Logging full JSON exports (~100 KB/invocation × 60,000 runaway invocations = 6 GB) would cross the 5 GB Always Free limit (`+$0.63` in `eu-central-1`). Log concise structured summaries only.
  3. **Custom metrics / Lambda Insights / EMF:** Each unique metric-name + dimension combination counts as a distinct custom metric (`$0.30/mo` each beyond 10 free). Leave Lambda Insights and X-Ray Active Tracing off unless debugging.
  4. **Vended logs:** API Gateway execution/access logs and AgentCore Observability telemetry count as CloudWatch log ingestion.
  5. **Logs Insights / Live Tail / `GetMetricData`:** Don't run automated polling scripts against `GetMetricData` (never free) or leave Live Tail browser tabs open.

---

### 2.3 Secrets, Auth & Cost Guardrails

#### AWS Systems Manager (SSM) Parameter Store + AWS KMS
- **Primary sources:** [AWS Systems Manager Pricing](https://aws.amazon.com/systems-manager/pricing/), [Parameter Store Reference](https://docs.aws.amazon.com/systems-manager/latest/userguide/what-is-a-parameter.html), [KMS Encryption for SecureString](https://docs.aws.amazon.com/systems-manager/latest/userguide/secure-string-parameter-kms-encryption.html), [AWS KMS Pricing](https://aws.amazon.com/kms/pricing/), [AWS KMS FAQs](https://aws.amazon.com/kms/faqs/).
- **SSM Parameter Store (`eu-central-1`):**
  - **Standard parameters** (up to 10,000 per account/Region, max value size **4 KB**, Standard throughput): **`$0.00` storage + `$0.00` API calls**.
  - **Advanced parameters** (up to 8 KB, parameter policies): **`$0.05` / parameter / month** (prorated hourly) + **`$0.05` per 10,000 API interactions** (`EUC1-PS-Advanced-Param-Tier1`, `EUC1-PS-Param-Processed-Tier1`).
  - **Higher Throughput setting trap:** Enabling Higher Throughput charges **`$0.05` per 10,000 API interactions** on **Standard** parameters too (`EUC1-PS-Param-Processed-Tier2`). Leave Higher Throughput **disabled**.
- **`SecureString` + Default AWS-Managed KMS Key (`alias/aws/ssm`) Billing:**
  - Storage of `alias/aws/ssm`: **`$0.00/month`** (AWS-managed keys carry no monthly key fee; customer-managed KMS keys cost **`$1.00/key/month`**).
  - **KMS API calls:** Every `GetParameter(WithDecryption=True)` calls KMS `Decrypt` on `aws/ssm`. While Parameter Store charges `$0`, AWS docs state explicitly: *"There is no charge from Parameter Store to create a `SecureString` parameter, **but charges for using AWS KMS can apply**"* ([Parameter Store Reference](https://docs.aws.amazon.com/systems-manager/latest/userguide/what-is-a-parameter.html); [KMS Pricing Note 1](https://aws.amazon.com/kms/pricing/)).
  - **AWS KMS Always Free tier:** **20,000 symmetric requests/month** across all Regions (confirmed Always Free in [Trackable Free Tier services](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/tracking-free-tier-usage.html)); **`$0.03` per 10,000 requests** beyond 20,000 (`eu-central-1-KMS-Requests`).
  - **Best practice:** Fetch and cache `SecureString` parameters once in Lambda module/INIT scope (or via the AWS Parameters and Secrets Lambda Extension). Even 100 cold starts/month × 3 secrets = **300 KMS Decrypt calls/month** (`1.5%` of the 20k Always Free tier = **`$0.00/month`**). Even completely uncached at 1,000 MCP calls × 3 secrets = 3,000 calls = **`$0.00/month`**.

#### AWS Secrets Manager
- **Primary sources:** [AWS Secrets Manager Pricing](https://aws.amazon.com/secrets-manager/pricing/), [Secrets Manager FAQs](https://aws.amazon.com/secrets-manager/faqs/), [What is AWS Secrets Manager?](https://docs.aws.amazon.com/secretsmanager/latest/userguide/intro.html).
- **`eu-central-1` Pricing (live Pricing API):**
  - **Storage (`EUC1-AWSSecretsManager-Secrets`):** **`$0.40` / secret / month** (prorated hourly; secrets scheduled for deletion are not billed).
  - **API calls (`EUC1-AWSSecretsManagerAPIRequest`):** **`$0.05` per 10,000 API calls**.
  - **KMS:** Encryption with the default AWS-managed key `aws/secretsmanager` is included at no extra KMS charge.
- **Free Tier:** **NO Always Free tier** (new post-July-2025 accounts can apply $200 credits; existing paid accounts pay from day 1).
- **Verdict:** Storing 1–3 secrets adds a fixed **`$0.40–$1.20/month`** floor (`$4.80–$14.40/year`), immediately breaking the `$0/month` goal for zero benefit unless you require Secrets Manager's automated rotation or >4 KB secret payloads. (If you ever use it, pack multiple key-values into a single JSON secret to pay `$0.40/mo` instead of `$1.20/mo`.)

#### Amazon Cognito
- **Primary sources:** [Amazon Cognito Pricing](https://aws.amazon.com/cognito/pricing/), [Amazon Cognito on Free Tier](https://aws.amazon.com/pm/cognito/).
- **Post-November-22-2024 Tier Structure & `eu-central-1` Pricing (live Pricing API):**

| Cognito Tier / Add-On | Permanent **Always Free** Allowance | Paid Rate Above Free Tier (`eu-central-1`) |
|---|---|---|
| **Lite** (password / social / SAML/OIDC) | **10,000 MAUs/month** *(50,000 grandfathered if account had ≥1 MAU on/before Nov 22, 2024)* | `$0.0055/MAU` (next 90k), `$0.0046/MAU` (next 900k) |
| **Essentials** *(default for new user pools; adds Managed Login, passkeys, access-token customization)* | **10,000 MAUs/month** | **`$0.015/MAU`** |
| **Plus** (threat protection / adaptive auth) | **0 free MAUs** | **`$0.020/MAU`** from user #1 |
| **SAML 2.0 / OIDC Federation** (any tier) | **50 MAUs/month** | **`$0.015/MAU`** |
| **M2M (`client_credentials` OAuth 2.0 flow)** | **0 free tokens (NO free tier)** | `$0.00`/app client + **`$0.00225` per token request** (first 250k; `$0.0015` next 4.75M) |

- **CRITICAL MCP Auth Gotcha:**
  - **Human OAuth 2.0 Authorization Code + PKCE** (standard remote MCP OAuth flow with 1 personal user on Lite or Essentials): counts as **1 MAU** → **`$0.00/month`** permanently (both normal traffic and 50k runaway spikes, because MAU counts unique active users per calendar month, not token refreshes or API calls!).
  - **M2M `client_credentials` flow**: billed **per token issued** at **`$2.25 per 1,000 tokens`** with zero free tier! Caching 1-hour tokens costs `$0.23/mo` (100 tokens) to `$1.62/mo` (720 tokens/mo continuous), while a buggy client requesting a fresh M2M token per tool call costs **`$2.25/mo`** at 1,000 calls and **`$112.50/mo`** on a 50,000-call runaway loop!
  - **Avoid SMS MFA** (billed per SMS via Amazon SNS / AWS End User Messaging); use TOTP authenticator app or passkeys instead.

#### AWS Budgets & Amazon SNS
- **Primary sources:** [AWS Budgets Pricing](https://aws.amazon.com/aws-cost-management/aws-budgets/pricing/), [AWS Budgets FAQs](https://aws.amazon.com/aws-cost-management/aws-budgets/faqs/), [Amazon SNS Pricing](https://aws.amazon.com/sns/pricing/), [Amazon SNS on Free Tier](https://aws.amazon.com/pm/sns/).
- **AWS Budgets:**
  - **Action-free budgets** (monitoring + email/SNS threshold alerts, including actual & forecasted spend): **Completely FREE** (no 2-budget cap — AWS eliminated per-budget monitoring fees).
  - **Action-enabled budgets** (automatically attach a deny-all IAM policy or stop resources when a threshold trips): **First 2 action-enabled budgets/month are Always Free** (regardless of number of actions per budget); **`$0.10/day`** (`~$3.00/mo`) per additional action-enabled budget.
  - **AWS Free Tier usage alerts** (85% email warning): **Free**, enabled by default on standalone accounts.
- **Amazon SNS (`eu-central-1`):**
  - **Always Free:** **1,000,000 API publishes/month** + **1,000 email / email-JSON notifications/month** + **100,000 HTTP/HTTPS notifications/month**.
  - Beyond Always Free: `$0.50` / 1M publishes, `$2.00` / 100,000 email notifications.
  - Budget alert delivery to email / SNS email topic = **`$0.00/month`**.

---

## 3. Concrete Monthly Cost Estimates (`eu-central-1`, Existing Paid Account)

All estimates assume an **existing pre-July-2025 AWS account** where **12-month legacy offers have expired** and **only Always Free allowances apply** (so S3, API Gateway, Secrets Manager, DynamoDB On-Demand throughput, Cognito M2M, and AgentCore Runtime are billed from unit #1).

### 3.1 Workload Assumptions

| Parameter | **Expected Workload** (Solo User) | **Worst-Case / Runaway Spike** |
|---|---|---|
| **MCP tool calls / month** | `300–1,000` (table uses `1,000` upper bound) @ `2.0 s` avg + `0.8 s` INIT on 50% cold starts (`2.4 s` eff.) @ `512 MB arm64` → `1,200 GB-s` | `50,000` calls @ `2.0 s` + `1.0 s` INIT on 10% cold starts (`2.1 s` eff.) @ `512 MB arm64` → `52,500 GB-s` |
| **S3 uploads & ingest / month** | `30–90` daily **Watch Workout** / **Strength Session** / **Daily Nutrition Log** exports (table uses `90`) @ `5.0 s` + `1.0 s` INIT (100% cold) @ `512 MB arm64` → `270 GB-s` | `10,000` ingest retry-loop invocations @ `5.0 s` + `1.0 s` INIT on 20% cold starts (`5.2 s` eff.) @ `512 MB arm64` → `26,000 GB-s` |
| **S3 storage & requests** | `50 MB` (`0.05 GB`, 90 PUTs, 500 GETs) to `500 MB` (`0.50 GB`, 180 PUTs incl. **Health Index** rewrites, 1,000 GETs) | `0.50 GB`, `20,000` PUTs (uploads + index rewrites), `50,000` uncached GETs |
| **Secrets** | `3` secrets (`SecureString` or Secrets Manager) | `3` secrets; cached (`300` fetches) vs. uncached (`60k × 3 = 180,000` fetches) |
| **CloudWatch Logs** | `30-day` retention; `~5–15 MB/mo` (`<0.3%` of 5 GB Always Free) | `30-day` retention; `~300 MB/mo` (`6%` of 5 GB Always Free; if verbose 100 KB/call = `6 GB` → `+$0.63`) |
| **Internet Data Transfer Out** | `~50 MB/mo` (`0.05%` of 100 GB Always Free) | `~2.5 GB/mo` (`2.5%` of 100 GB Always Free) |
| **AWS Budgets + SNS email** | `2` budgets + `<10` emails/mo | `2` budgets + `<50` emails/mo |

### 3.2 Candidate Architecture Comparison Table (`eu-central-1`)

| Candidate Stack | Expected Monthly Cost (`50–500 MB` S3) | Runaway Spike (`50k` MCP + `10k` Ingest) | Meets `$0` Goal? | Meets `$5` Ceiling on Spike? | Key Cost Driver / Gotcha |
|---|---|---|---|---|---|
| **A. Recommended Baseline:** Lambda (`arm64`) + Function URL + S3 Standard (raw + SQLite/DuckDB **Health Index**) + Direct S3→Lambda + SSM Standard (`SecureString`, cached) + CW Logs (30d) + Budgets | **`$0.002–$0.014`** (`~$0.01`) | **`$0.14`** (cached SSM) / **`$0.62`** (uncached SSM) | **Yes** (`~$0.01`) | **Yes** (by 8–35×) | Only S3 is non-zero. Lambda uses `0.37%` (expected) / `19.6%` (spike) of 400k GB-s Always Free! |
| **B. Stack A + API Gateway HTTP API** (`$1.20/M`) | **`$0.015`** | **`$0.20`** (cached) / **`$0.68`** (uncached) | **Yes** (`~$0.02`) | **Yes** | Adds `$0.0012` expected / `$0.06` spike. *(REST API adds `$0.0037` / `$0.185`.)* |
| **C1. Stack A + Cognito (OAuth 2.0 PKCE, Lite/Essentials)** | **`$0.014`** | **`$0.14`** (cached) | **Yes** (`~$0.01`) | **Yes** | **1 MAU** vs. 10,000 MAU Always Free = `$0.00` even during spikes. |
| **C2. Stack A + Cognito M2M (`client_credentials`)** ⚠️ | **`$0.24`** (100 cached tokens) – **`$2.26`** (1k uncached) | **`$1.76`** (hourly cache) – **`$112.64`** (50k uncached!) | **No** | **NO if uncached** | **No free tier** on M2M tokens (`$0.00225/token`). Never use uncached M2M. |
| **D1. Stack A + DynamoDB Provisioned** (`<=25 WCU/RCU`) | **`$0.014`** | **`$0.14`** *(throttles at 25 WCU/RCU)* | **Yes** (`~$0.01`) | **Yes** | `$0.00` DynamoDB under Always Free (do not enable auto-scaling >25 units). |
| **D2. Stack A + DynamoDB On-Demand** (`5k`→`500k` WRU & RRU) | **`$0.018`** | **`$0.60`** (cached) / **`$1.08`** (uncached) | **Yes** (`~$0.02`) | **Yes** | 25 GB storage Always Free; throughput `$0.0046` expected / `$0.46` spike. Set `OnDemandThroughput` cap. |
| **E. Stack A + AWS Secrets Manager** (3 secrets) | **`$1.23`** *(1 secret: `$0.42`)* | **`$1.34`** (cached) / **`$2.24`** (uncached) | **No** (`>$1/mo` fixed) | **Yes** | Fixed `$0.40/secret/mo` floor with no Always Free tier. |
| **F. Bedrock AgentCore Runtime V2 (ARM64, Public — no VPC)** + S3 + SSM | **`$0.11–$0.17`** (100 multi-call sess.) / **`$0.84`** (1k isolated sess., 900 s idle) | **`$8.14`** (5k sess.) – **`$41.44`** (50k single-call sess., 900 s idle!) | **No** | **NO** | No Always Free tier; idle memory (`>=128 MB`) billed for entire `idleRuntimeSessionTimeout` (default **15 min**). Lowering timeout to 60 s cuts 100-sess. cost to `$0.11`, while a 50k single-call spike still costs `$5.55–$10.96`. |
| **G. Bedrock AgentCore Runtime V2 (or Lambda) inside VPC + 1-AZ NAT Gateway** ⚠️ | **`$41.78+`** | **`$49.75–$83+`** | **No** | **NO (8× over!)** | Single-AZ NAT GW (`$37.96`) + Public IPv4 (`$3.65`) = **`$41.61/mo`** fixed idle floor (`$83.22/mo` for 2 AZs). |

### 3.3 Detailed Line-Item Breakdown — Recommended Baseline (Stack A)

| Line Item (`eu-central-1`) | Expected (500 MB S3, 1k MCP + 90 Ingest) | Runaway Spike (50k MCP + 10k Ingest, Cached) | Runaway Extreme (60k @ 15 s Timeout, Uncached SSM, 6 GB Verbose Logs) |
|---|---|---|---|
| **AWS Lambda (`arm64`, 512 MB)** | `$0.00` (1,090 reqs; 1,470 GB-s vs. 400k free) | `$0.00` (60k reqs; 78,500 GB-s vs. 400k free) | `$0.67` (450,000 GB-s → 50k billable × `$0.0000133334`) |
| **Lambda Function URL** | `$0.00` | `$0.00` | `$0.00` |
| **Amazon S3 Standard** | `$0.0137` (`0.5 GB` × `$0.0245` + 180 PUT + 1k GET) | `$0.1418` (`0.5 GB` + 20k PUT + 50k GET) | `$0.1418` |
| **S3 → Lambda Event Notification** | `$0.00` | `$0.00` | `$0.00` |
| **SSM Parameter Store Standard + `aws/ssm` KMS** | `$0.00` (≤300 cached KMS Decrypts vs. 20k free) | `$0.00` (≤300 cached KMS Decrypts) | `$0.48` (180k uncached KMS Decrypts → 160k billable × `$0.03/10k`) |
| **CloudWatch Logs (30d retention)** | `$0.00` (~15 MB vs. 5 GB free) | `$0.00` (~300 MB vs. 5 GB free) | `$0.63` (6 GB ingested → 1 GB billable × `$0.63/GB`) |
| **Data Transfer Out (Internet)** | `$0.00` (~50 MB vs. 100 GB free) | `$0.00` (~2.5 GB vs. 100 GB free) | `$0.00` (~2.5 GB vs. 100 GB free) |
| **AWS Budgets (2) + SNS Email** | `$0.00` | `$0.00` | `$0.00` |
| **Total Monthly Cost** | **`$0.014` (`~$0.01/month`)** | **`$0.14/month`** | **`$1.92/month`** |

---

## 4. Runaway-Cost Guardrails Playbook (`$0` Extra Cost)

Because AWS accounts do not have a hard global spend-halt switch on legacy Paid accounts, combine **preventative rate caps** (instant) with **reactive billing alerts** (hours-delayed):

1. **Lambda Reserved Concurrency (`$0`):**
   - Set **MCP Lambda `ReservedConcurrency = 2`** (at `512 MB arm64`). Per [Function URL throttling docs](https://docs.aws.amazon.com/lambda/latest/dg/urls-configuration.html), this simultaneously caps Function URL traffic at **`20 RPS`** (`10 × ReservedConcurrency`, returning HTTP `429` above that) and places a **mathematical worst-case 24/7 compute ceiling of `$29.23/month`** (or **`$3.31/month`** at `RC=1, 256 MB`, **`$11.95/month`** at `RC=1, 512 MB`) even under a non-stop month-long DDoS!
   - Set **Ingest Lambda `ReservedConcurrency = 1`** and tight **function timeout** (`15–30 s`), plus `MaximumRetryAttempts = 1` on the async S3 trigger.
2. **S3 Recursion Prevention (`$0`):**
   - Scope S3 Event Notifications strictly to the raw upload prefix (e.g., `raw/`), and write the compiled **Health Index** to a separate prefix (e.g., `index/`) so an ingest invocation can never re-trigger itself.
   - Keep **Lambda Recursive Loop Detection** at its default enabled state — it automatically drops S3/SQS/SNS/EventBridge loops after 16 recursive invocations ([Lambda Recursive Loop Detection](https://docs.aws.amazon.com/lambda/latest/dg/invocation-recursion.html)).
3. **Cache SSM `SecureString` Secrets in Lambda Execution Memory (`$0`):**
   - Load secrets once at module init (or with a 5–15 min TTL) so a 50k-request spike makes ~10–100 KMS Decrypt calls instead of 150,000.
4. **CloudWatch Logs Retention (`$0`):**
   - Configure **30-day (or 14-day) retention** in IaC on every Lambda log group; never leave the default `Never Expire`. Avoid Lambda Insights, X-Ray Active Tracing, and high-cardinality custom metrics.
5. **DynamoDB `OnDemandThroughput` Cap (`$0`, if DynamoDB is chosen):**
   - Set `MaxReadRequestUnits` / `MaxWriteRequestUnits` (e.g., `25`–`50`) on any On-Demand table, or use Provisioned mode at `5–25` WCU/RCU with auto-scaling capped at `<=25` to remain strictly inside the Always Free tier.
6. **AWS Budgets + SNS Email + Action-Enabled Kill Switch (`$0`):**
   - **Action-free Budget #1 (`$0.01` Zero-Spend / `$1.00` monthly cost budget):** Email alerts at 80% & 100% actual/forecasted spend (`$0`).
   - **Action-free Budget #2 (`$5.00` monthly soft-ceiling budget):** Email + SNS alerts at 50% (`$2.50`) and 100% (`$5.00`) (`$0`).
   - **Action-enabled Budget #1 (of 2 Always Free):** At `$5.00` actual spend, optionally trigger an automated IAM policy action (or EventBridge/SNS→Lambda kill switch that sets MCP & Ingest Lambda `ReservedConcurrency = 0`, which acts as an immediate off-switch per [Lambda Concurrency docs](https://aws.amazon.com/blogs/compute/understanding-aws-lambda-scaling-and-throughput/)).
   - Confirm **AWS Free Tier usage alerts** (85% email) are enabled under *Billing Preferences* (`$0`).
7. **Zero-VPC Rule:**
   - Do **not** place Lambda or AgentCore Runtime inside a VPC unless a future component strictly requires private subnet connectivity. Never provision a NAT Gateway or PrivateLink Interface Endpoint on a `$5/month` personal budget.

---

## 5. Primary Source Index

1. **AWS Free Tier & Billing:**
   - [AWS Free Tier Terms (Updated July 9, 2025)](https://aws.amazon.com/free/terms/)
   - [AWS Free Tier FAQs](https://aws.amazon.com/free/free-tier-faqs/)
   - [AWS News Blog: AWS Free Tier Update ($200 Credits, July 2025)](https://aws.amazon.com/blogs/aws/aws-free-tier-update-new-customers-can-get-started-and-explore-aws-with-up-to-200-in-credits/)
   - [AWS Billing User Guide: Choosing a plan](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-plans.html)
   - [AWS Billing User Guide: Explore AWS Free Tier](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier.html)
   - [AWS Billing User Guide: Trackable AWS Free Tier services](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/tracking-free-tier-usage.html)
   - [AWS re:Post: Legacy vs. New AWS Free Tier Transition](https://repost.aws/knowledge-center/aws-free-tier-account-start-expire)
2. **Compute & Networking:**
   - [AWS Lambda Pricing](https://aws.amazon.com/lambda/pricing/) & [AWS Lambda on Free Tier](https://aws.amazon.com/pm/lambda/)
   - [AWS Compute Blog: AWS Lambda Standardizes Billing for INIT Phase (Aug 1, 2025)](https://aws.amazon.com/blogs/compute/aws-lambda-standardizes-billing-for-init-phase/)
   - [AWS Lambda Developer Guide: Function URL vs. API Gateway Cost](https://docs.aws.amazon.com/lambda/latest/dg/furls-http-invoke-decision.html)
   - [AWS Lambda Developer Guide: Throttling Function URLs](https://docs.aws.amazon.com/lambda/latest/dg/urls-configuration.html)
   - [AWS Lambda Developer Guide: Recursive Loop Detection](https://docs.aws.amazon.com/lambda/latest/dg/invocation-recursion.html)
   - [Amazon API Gateway Pricing](https://aws.amazon.com/api-gateway/pricing/)
   - [Amazon Bedrock AgentCore Pricing](https://aws.amazon.com/bedrock/agentcore/pricing/)
   - [Amazon Bedrock AgentCore Supported AWS Regions](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-regions.html)
   - [AWS What's New (Nov 12, 2026): Next-Gen AgentCore Runtime V2 Default](https://aws.amazon.com/about-aws/whats-new/2026/11/new-agentcore-runtime-default/)
   - [AgentCore Developer Guide: Runtime microVMs Billing](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-how-it-works.html) & [Lifecycle Settings](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-lifecycle-settings.html)
   - [AgentCore Developer Guide: Configure VPC](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-vpc.html)
   - [Amazon VPC Pricing](https://aws.amazon.com/vpc/pricing/) & [EC2 Public IPv4 Address Charge](https://aws.amazon.com/blogs/aws/new-aws-public-ipv4-address-charge-public-ip-insights/) & [EC2 Instance IP Addressing](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/using-instance-addressing.html)
3. **Storage, Indexing, Messaging & Logs:**
   - [Amazon S3 Pricing](https://aws.amazon.com/s3/pricing/) & [Amazon S3 FAQs (Event Notifications)](https://aws.amazon.com/s3/faqs/)
   - [Amazon EC2 On-Demand Pricing (100 GB Always Free Data Transfer Out)](https://aws.amazon.com/ec2/pricing/on-demand/)
   - [Amazon DynamoDB Pricing](https://aws.amazon.com/dynamodb/pricing/) & [DynamoDB Developer Guide: Introduction](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Introduction.html)
   - [AWS Database Blog: Configurable Maximum Throughput for DynamoDB On-Demand](https://aws.amazon.com/blogs/database/introducing-configurable-maximum-throughput-for-amazon-dynamodb-on-demand/)
   - [Amazon SQS Pricing](https://aws.amazon.com/sqs/pricing/), [SQS FAQs](https://aws.amazon.com/sqs/faqs/), & [Lambda SQS ESM Scaling](https://docs.aws.amazon.com/lambda/latest/dg/services-sqs-scaling.html)
   - [Amazon EventBridge Pricing](https://aws.amazon.com/eventbridge/pricing/), [EventBridge Scheduler](https://aws.amazon.com/eventbridge/scheduler/), & [AWS News Blog: S3 Event Notifications with EventBridge](https://aws.amazon.com/blogs/aws/new-use-amazon-s3-event-notifications-with-amazon-eventbridge/)
   - [Amazon CloudWatch Pricing](https://aws.amazon.com/cloudwatch/pricing/) & [CloudWatch on Free Tier](https://aws.amazon.com/pm/cloudwatch/)
4. **Secrets, Auth & Cost Guardrails:**
   - [AWS Systems Manager Pricing](https://aws.amazon.com/systems-manager/pricing/), [Parameter Store Reference](https://docs.aws.amazon.com/systems-manager/latest/userguide/what-is-a-parameter.html), & [SecureString KMS Encryption](https://docs.aws.amazon.com/systems-manager/latest/userguide/secure-string-parameter-kms-encryption.html)
   - [AWS KMS Pricing](https://aws.amazon.com/kms/pricing/) & [AWS KMS FAQs](https://aws.amazon.com/kms/faqs/)
   - [AWS Secrets Manager Pricing](https://aws.amazon.com/secrets-manager/pricing/) & [Secrets Manager User Guide](https://docs.aws.amazon.com/secretsmanager/latest/userguide/intro.html)
   - [Amazon Cognito Pricing](https://aws.amazon.com/cognito/pricing/)
   - [AWS Budgets Pricing](https://aws.amazon.com/aws-cost-management/aws-budgets/pricing/) & [AWS Budgets FAQs](https://aws.amazon.com/aws-cost-management/aws-budgets/faqs/)
   - [Amazon SNS Pricing](https://aws.amazon.com/sns/pricing/) & [SNS on Free Tier](https://aws.amazon.com/pm/sns/)
5. **Live Regional Price Verification:**
   - AWS Price List Service API (`pricing:GetProducts`, `regionCode=eu-central-1`, queried December 2026 across `AWSLambda`, `AmazonApiGateway`, `AmazonBedrockAgentCore`, `AmazonS3`, `AmazonDynamoDB`, `AWSQueueService`, `AWSEvents`, `AmazonCloudWatch`, `AWSSystemsManager`, `AWSSecretsManager`, `AmazonCognito`, `awskms`, `AmazonSNS`, `AmazonVPC`, `AmazonEC2`, and `AWSDataTransfer`).
